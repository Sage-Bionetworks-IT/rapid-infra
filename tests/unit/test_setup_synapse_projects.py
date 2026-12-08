import importlib.util
import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from synapseclient.core.exceptions import SynapseHTTPError
from synapseclient.models import CurationTask, EntityView, StorageLocation

ROOT = Path(__file__).parents[2]
_spec = importlib.util.spec_from_file_location("setup", ROOT / "tools/setup_synapse_projects.py")
setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup)

SERVICE_ACCOUNT = "1234567"
ADMIN = ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE", "CHANGE_PERMISSIONS", "CHANGE_SETTINGS"]
DEFAULT_SYNAPSE_STORAGE = 1


def _http_error(status):
    return SynapseHTTPError(f"{status} error", response=SimpleNamespace(status_code=status))


class FakeSynapse:
    """
    In-memory Synapse behind fake synapseclient.models classes (patched into the script below).
    Methods are keyword-only, like the real ones.
    """

    def __init__(self):
        self.projects = {}  # name -> id
        self.folders = {}  # (parent id, name) -> id
        self.settings = {}  # project or folder id -> upload locations (absent: none set)
        self.locations = {}  # (bucket, sts) -> id
        self.user = SERVICE_ACCOUNT
        self.invisible_projects = set()  # names taken by projects the user cannot see
        self.acls = {}  # project id -> {principal id (str): access types}
        self.acl_writes = 0
        self.unknown_principals = set()
        self.token_users = {}  # PAT -> the user it logs in as (absent: self.user)
        self.logins = []  # the PATs logged in with
        self.uncertified = set()
        self.teams = {3629180, 3412395}  # Synapse's teams; every other ID in a test is a user
        self.unmessageable = set()  # teams the user may not message
        self.views = {}  # (parent id, name) -> (id, the kwargs it was created with)
        self.tasks = []  # each FakeCurationTask stored
        self._next = 100

    def login(self, *, authToken, silent):
        self.logins.append(authToken)
        self.user = self.token_users.get(authToken, self.user)

    def restGET(self, uri):
        path, _, ids = uri.partition("?ids=")
        if path.endswith("/membershipStatus"):
            team = int(path.split("/")[2])
            return {"canSendEmail": team not in self.unmessageable}
        if path == "/userGroupHeaders/batch":
            headers = [
                {"ownerId": i, "isIndividual": int(i) not in self.teams} for i in ids.split(",")
            ]
            return {"children": headers}
        # The logged-in user's bundle
        assert uri == "/user/bundle?mask=8"
        return {"userId": self.user, "isCertified": self.user not in self.uncertified}

    def restPOST(self, uri, body):
        assert uri == "/teamList"
        # Synapse leaves out the IDs that are not teams
        return {"list": [{"id": str(t)} for t in json.loads(body)["list"] if t in self.teams]}

    def create_project(self, name):
        if name in self.projects or name in self.invisible_projects:
            raise _http_error(409)
        self._next += 1
        self.projects[name] = f"syn{self._next}"
        # Synapse makes the creator an administrator
        self.acls[self.projects[name]] = {self.user: ADMIN}
        return self.projects[name]

    def create_folder(self, name, parent_id):
        if (parent_id, name) in self.folders:
            raise _http_error(409)
        self._next += 1
        self.folders[(parent_id, name)] = f"syn{self._next}"
        return self.folders[(parent_id, name)]

    def children(self, parent_id):
        return {n: i for (p, n), i in self.folders.items() if p == parent_id}

    def is_sts(self, location_id):
        return next(sts for (_, sts), i in self.locations.items() if i == location_id)


# The fakes get the FakeSynapse as synapse_client, as main() passes its Synapse() client (the
# fixture makes that the FakeSynapse too)


def fake_find_entity_id(name, parent=None, *, synapse_client):
    if parent is None:
        return synapse_client.projects.get(name)
    view = synapse_client.views.get((parent, name))
    return view[0] if view else synapse_client.folders.get((parent, name))


class FakeProject:
    def __init__(self, id=None, name=None, create_or_update=True):
        assert create_or_update is False or id is not None, "creates must not update"
        self.id, self.name = id, name

    def store(self, *, synapse_client):
        self.id = synapse_client.create_project(self.name)
        return self

    def get_project_setting(self, *, setting_type, synapse_client):
        locations = synapse_client.settings.get(self.id)
        return None if locations is None else SimpleNamespace(locations=locations)

    def set_storage_location(self, *, storage_location_id, synapse_client):
        if synapse_client.is_sts(storage_location_id):
            raise _http_error(400)  # "Can only enable STS on a folder"
        synapse_client.settings[self.id] = [storage_location_id]

    def list_acl(self, *, synapse_client):
        acl = synapse_client.acls.get(self.id, {})
        return SimpleNamespace(
            entity_acl=[
                SimpleNamespace(principal_id=p, permissions=list(a)) for p, a in acl.items()
            ]
        )

    def set_permissions(self, *, principal_id, access_type, overwrite, synapse_client):
        assert overwrite is True, "the principal gets exactly its level"
        assert isinstance(principal_id, int)
        if principal_id in synapse_client.unknown_principals:
            raise _http_error(404)
        synapse_client.acl_writes += 1
        acl = synapse_client.acls.setdefault(self.id, {})
        if access_type:
            acl[str(principal_id)] = list(access_type)
        else:  # an empty access_type removes the principal
            acl.pop(str(principal_id), None)


class FakeFolder:
    def __init__(self, id=None, name=None, parent_id=None, create_or_update=True):
        assert create_or_update is False or id is not None, "creates must not update"
        self.id, self.name, self.parent_id = id, name, parent_id

    def store(self, *, synapse_client):
        self.id = synapse_client.create_folder(self.name, self.parent_id)
        return self

    def get_project_setting(self, *, setting_type, synapse_client):
        locations = synapse_client.settings.get(self.id)
        return None if locations is None else SimpleNamespace(locations=locations)

    def set_storage_location(self, *, storage_location_id, synapse_client):
        if synapse_client.is_sts(storage_location_id) and synapse_client.children(self.id):
            raise _http_error(400)  # STS only on an empty folder
        synapse_client.settings[self.id] = [storage_location_id]


class FakeStorageLocation:
    def __init__(self, **kwargs):
        # The fakes take only arguments the real models' constructors take
        inspect.signature(StorageLocation).bind(**kwargs)
        self.bucket, self.sts = kwargs["bucket"], bool(kwargs["sts_enabled"])

    def store(self, *, synapse_client):
        # Synapse returns the user's existing identical location
        locations = synapse_client.locations
        self.storage_location_id = locations.setdefault(
            (self.bucket, self.sts), 1000 + len(locations)
        )
        return self


class FakeEntityView:
    def __init__(self, **kwargs):
        inspect.signature(EntityView).bind(**kwargs)
        self.kwargs = kwargs

    def store(self, *, synapse_client):
        synapse_client._next += 1
        self.id = f"syn{synapse_client._next}"
        key = (self.kwargs["parent_id"], self.kwargs["name"])
        synapse_client.views[key] = (self.id, self.kwargs)
        return self


class FakeCurationTask:
    def __init__(self, **kwargs):
        inspect.signature(CurationTask).bind(**kwargs)
        self.kwargs, self.data_type = kwargs, kwargs["data_type"]

    @classmethod
    def list(cls, *, project_id, synapse_client):
        return (t for t in synapse_client.tasks if t.kwargs["project_id"] == project_id)

    def store(self, *, synapse_client):
        # Only ever created (an update would clear the task's due date), one per dataType in a
        # project
        tasks = self.list(project_id=self.kwargs["project_id"], synapse_client=synapse_client)
        assert self.data_type not in {t.data_type for t in tasks}
        self.task_id = 10 + len(synapse_client.tasks)
        synapse_client.tasks.append(self)
        return self


class FakeUserProfile:
    def get(self, *, synapse_client):
        return SimpleNamespace(id=synapse_client.user)


@pytest.fixture
def syn(monkeypatch):
    world = FakeSynapse()
    monkeypatch.setattr(setup, "find_entity_id", fake_find_entity_id)
    monkeypatch.setattr(setup, "Project", FakeProject)
    monkeypatch.setattr(setup, "Folder", FakeFolder)
    monkeypatch.setattr(setup, "StorageLocation", FakeStorageLocation)
    monkeypatch.setattr(setup, "UserProfile", FakeUserProfile)
    monkeypatch.setattr(setup, "EntityView", FakeEntityView)
    monkeypatch.setattr(setup, "CurationTask", FakeCurationTask)

    def fake_synapse(**kwargs):
        # Never synapseclient's cached default client, which another account could replace
        assert kwargs["cache_client"] is False
        return world

    monkeypatch.setattr(setup, "Synapse", fake_synapse)
    monkeypatch.setenv(f"SYNAPSE_AUTH_TOKEN_{SERVICE_ACCOUNT}", f"pat-{SERVICE_ACCOUNT}")
    return world


# A project entry, as the Synapse template gives it
PROJECT = {"name": "RAPID A", "bucket": "$ref.BucketName.rapid-test-a"}
# The bucket stacks' outputs
BUCKET = {
    "BucketName": "rapid-test-a",
    "SynapseServiceAccountId": SERVICE_ACCOUNT,
    "SourceId": "src-01",
    "ContributorId": "org-01",
}
BUCKET_B = {**BUCKET, "BucketName": "rapid-test-b"}
PROJECT_B = {"name": "RAPID B", "bucket": "$ref.BucketName.rapid-test-b"}


def _files(tmp_path, projects, outputs):
    template, cdk_outputs = tmp_path / "synapse.yaml", tmp_path / "cdk-outputs.json"
    template.write_text(yaml.safe_dump({"projects": projects}))
    cdk_outputs.write_text(json.dumps(outputs))
    return ["--template", str(template), "--cdk-outputs", str(cdk_outputs)]


def test_creates_the_project_on_the_deployed_bucket_with_the_sts_shim(syn):
    result = setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)

    project_id = syn.projects["RAPID A"]
    location_id = syn.locations[("rapid-test-a", False)]
    sts_location_id = syn.locations[("rapid-test-a", True)]
    sts_folder_id = syn.folders[(project_id, "sts")]
    report_folder_id = syn.folders[(project_id, "intake-reports")]
    assert result == {
        "name": "RAPID A",
        "project_id": project_id,
        "bucket": "rapid-test-a",
        "storage_location_id": location_id,
        "sts_folder_id": sts_folder_id,
        "sts_location_id": sts_location_id,
        "report_folder_id": report_folder_id,
        "upload_task_id": syn.tasks[0].task_id,
    }
    assert syn.settings[project_id] == [location_id]
    assert syn.settings[sts_folder_id] == [sts_location_id]
    assert syn.children(sts_folder_id) == {}
    # The reports folder has the project's upload setting: nothing is uploaded through it
    assert report_folder_id not in syn.settings


def test_finds_an_existing_intake_reports_folder(syn):
    project_id = syn.create_project("RAPID A")
    report_folder_id = syn.create_folder("intake-reports", project_id)
    result = setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    assert result["report_folder_id"] == report_folder_id
    assert set(syn.children(project_id)) == {"sts", "intake-reports"}


def test_custom_sts_folder_name(syn):
    setup.setup_project(syn, SERVICE_ACCOUNT, {**PROJECT, "sts_folder": "contribute"}, BUCKET)
    assert set(syn.children(syn.projects["RAPID A"])) == {"contribute", "intake-reports"}


def test_non_empty_sts_folder_is_a_setup_error(syn):
    project_id = syn.create_project("RAPID A")
    syn.create_folder("stray", syn.create_folder("sts", project_id))
    with pytest.raises(setup.SetupError, match="'sts' is empty"):
        setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)


def test_logs_the_contribute_command_for_the_provider(syn, caplog):
    caplog.set_level(logging.INFO)
    result = setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    assert f"python contribute.py --sts-folder {result['sts_folder_id']}" in caplog.text
    assert "s3://rapid-test-a/<s3-folder>/" in caplog.text


def test_rerun_changes_nothing(syn):
    first = setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    state = (dict(syn.projects), dict(syn.folders), dict(syn.settings), dict(syn.views))

    assert setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET) == first
    assert (syn.projects, syn.folders, syn.settings, syn.views) == state
    assert len(syn.tasks) == 1


def test_the_upload_task_is_on_the_sts_folder_with_a_view_of_the_project(syn):
    project = {**PROJECT, "assignees": {"upload": {"user_id": 7000001}}}
    result = setup.setup_project(syn, SERVICE_ACCOUNT, project, BUCKET)

    (task,) = syn.tasks
    ((view_id, view),) = syn.views.values()
    assert task.kwargs["project_id"] == result["project_id"]
    assert task.kwargs["data_type"] == "upload"
    assert task.kwargs["assignee_principal_id"] == "7000001"
    assert task.kwargs["task_properties"] == setup.FileBasedMetadataTaskProperties(
        upload_folder_id=result["sts_folder_id"], file_view_id=view_id
    )
    instructions = task.kwargs["instructions"]
    assert f"python contribute.py --sts-folder {result['sts_folder_id']}" in instructions
    assert setup.CONTRIBUTE_URL in instructions
    # The contributor's draft names what the run checks: the bucket's sourceId and contributorId
    assert (
        "rddc-sidecar generate <local-dir> --source-id src-01 --contributor-id org-01 "
        "--bucket rapid-test-a --prefix '{sourceId}/{batchId}/'" in instructions
    )
    assert instructions.index("rddc-sidecar validate") < instructions.index("contribute.py")
    assert view["name"] == "files" and view["parent_id"] == result["report_folder_id"]
    assert view["scope_ids"] == {result["project_id"]}
    assert view["view_type_mask"] == setup.ViewTypeMask.FILE


def test_an_upload_task_without_an_assignee_is_unassigned(syn):
    setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    assert syn.tasks[0].kwargs["assignee_principal_id"] is None


def test_an_existing_upload_task_is_left_as_it_is(syn):
    setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    # Assigned in the template after the task was made
    project = {**PROJECT, "assignees": {"upload": {"user_id": 7000001}}}
    setup.setup_project(syn, SERVICE_ACCOUNT, project, BUCKET)
    (task,) = syn.tasks
    assert task.kwargs["assignee_principal_id"] is None


def test_existing_project_loses_every_other_upload_location(syn):
    project_id = syn.create_project("RAPID A")
    # Made by hand: Synapse's default storage, plus another bucket
    syn.settings[project_id] = [DEFAULT_SYNAPSE_STORAGE, 999]

    setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)

    assert syn.settings[project_id] == [syn.locations[("rapid-test-a", False)]]


TEAM = 3629180
EDIT = ["READ", "DOWNLOAD", "CREATE", "UPDATE"]
SHARED = {**PROJECT, "project_acl": {"edit": {"team_ids": [TEAM]}}}


def test_shares_the_project(syn):
    setup.setup_project(syn, SERVICE_ACCOUNT, SHARED, BUCKET)
    assert syn.acls[syn.projects["RAPID A"]] == {SERVICE_ACCOUNT: ADMIN, "3629180": EDIT}


def test_rerun_leaves_the_acl_alone(syn):
    setup.setup_project(syn, SERVICE_ACCOUNT, SHARED, BUCKET)
    setup.setup_project(syn, SERVICE_ACCOUNT, SHARED, BUCKET)
    assert syn.acl_writes == 1


def test_acl_is_made_to_match_the_template(syn):
    project_id = syn.create_project("RAPID A")
    # Shared by hand: the team with more than the template's level, someone else, the public
    syn.acls[project_id].update({"3629180": EDIT + ["DELETE"], "42": ["READ"], "273949": ["READ"]})

    setup.setup_project(syn, SERVICE_ACCOUNT, SHARED, BUCKET)

    assert syn.acls[project_id] == {SERVICE_ACCOUNT: ADMIN, "3629180": EDIT}


def test_entry_taken_off_the_acl_is_removed(syn):
    setup.setup_project(syn, SERVICE_ACCOUNT, SHARED, BUCKET)
    setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)  # no acl
    assert syn.acls[syn.projects["RAPID A"]] == {SERVICE_ACCOUNT: ADMIN}


def test_service_account_access_is_never_changed(syn):
    project_id = syn.create_project("RAPID A")
    syn.acls[project_id][SERVICE_ACCOUNT] = ADMIN + ["MODERATE"]
    setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    assert syn.acls[project_id] == {SERVICE_ACCOUNT: ADMIN + ["MODERATE"]}


def test_acl_must_not_list_the_service_account(syn):
    project = {**PROJECT, "project_acl": {"view": {"user_ids": [int(SERVICE_ACCOUNT)]}}}
    with pytest.raises(setup.SetupError, match="lists the service account"):
        setup.setup_project(syn, SERVICE_ACCOUNT, project, BUCKET)
    assert syn.acl_writes == 0


def test_a_notify_team_the_service_account_cannot_message_is_a_setup_error(syn):
    syn.unmessageable.add(3412395)
    project = {**PROJECT, "notify": {"failure": {"team_ids": [3412395]}}}
    with pytest.raises(
        setup.SetupError, match="notify.failure: the service account 1234567 may not message"
    ):
        setup.setup_project(syn, SERVICE_ACCOUNT, project, BUCKET)
    assert syn.projects == {}


def test_principals_of_the_wrong_kind_are_a_setup_error_before_any_change(syn):
    # A user listed as a team, and a team as a user
    project = {
        **PROJECT,
        "project_acl": {"view": {"team_ids": [7000001]}, "edit": {"user_ids": [TEAM]}},
    }
    with pytest.raises(
        setup.SetupError,
        match=r"project_acl.view: 7000001 is not a Synapse team; project_acl.edit: 3629180 is not a Synapse user",
    ):
        setup.setup_project(syn, SERVICE_ACCOUNT, project, BUCKET)
    assert syn.projects == {}


def test_acl_unknown_principal(syn):
    syn.unknown_principals.add(TEAM)
    with pytest.raises(setup.SetupError, match="share the project with 3629180"):
        setup.setup_project(syn, SERVICE_ACCOUNT, SHARED, BUCKET)


def test_name_taken_by_an_invisible_project(syn):
    syn.invisible_projects.add("RAPID A")
    with pytest.raises(setup.SetupError, match="cannot see it"):
        setup.setup_project(syn, SERVICE_ACCOUNT, PROJECT, BUCKET)
    assert syn.projects == {}


def test_must_run_as_the_bucket_stacks_service_account(syn):
    with pytest.raises(setup.SetupError, match="not the service account 1234567"):
        setup.setup_project(syn, "7654321", PROJECT, BUCKET)
    assert syn.projects == {}


def test_login_uses_the_accounts_own_token(syn):
    assert setup.login(SERVICE_ACCOUNT) == (syn, SERVICE_ACCOUNT)
    assert syn.logins == [f"pat-{SERVICE_ACCOUNT}"]


def test_login_without_the_accounts_token(syn):
    with pytest.raises(setup.SetupError, match="Set SYNAPSE_AUTH_TOKEN_7654321 "):
        setup.login("7654321")
    assert syn.logins == []


def test_service_account_must_be_certified(syn):
    syn.uncertified.add(SERVICE_ACCOUNT)
    with pytest.raises(
        setup.SetupError, match=r"1234567 \(from SYNAPSE_AUTH_TOKEN_1234567\) is not"
    ):
        setup.login(SERVICE_ACCOUNT)


@pytest.mark.parametrize(
    "outputs",
    [
        {},  # not deployed
        {"rapid-dev-bucket-rapid-test-b": BUCKET_B},  # another bucket
        {"rapid-dev-bucket-rapid-test-a": BUCKET, "other": BUCKET},  # ambiguous
    ],
)
def test_bucket_outputs_need_exactly_one_bucket_stack(outputs):
    with pytest.raises(setup.SetupError, match="one deployed stack for bucket 'rapid-test-a'"):
        setup.bucket_outputs(outputs, "rapid-test-a")


def test_bucket_outputs_ignore_other_stacks():
    outputs = {
        "rapid-dev-bucket-rapid-test-a": BUCKET,
        "rapid-dev-bucket-rapid-test-b": BUCKET_B,
        "rapid-dev-pipeline": {},  # no BucketName
    }
    assert setup.bucket_outputs(outputs, "rapid-test-a") == BUCKET


OUTPUTS = {"rapid-dev-bucket-rapid-test-a": BUCKET, "rapid-dev-bucket-rapid-test-b": BUCKET_B}


def test_resolve_refs_anywhere():
    value = {
        **PROJECT,
        "project_acl": {"view": {"user_ids": [1]}},
        "notes": ["$ref.SynapseServiceAccountId.rapid-test-b", "plain"],
    }
    assert setup.resolve_refs(value, OUTPUTS) == {
        "name": "RAPID A",
        "bucket": "rapid-test-a",
        "project_acl": {"view": {"user_ids": [1]}},
        "notes": [SERVICE_ACCOUNT, "plain"],
    }


def test_resolve_refs_unknown_output():
    with pytest.raises(setup.SetupError, match="no output 'BucketArn'"):
        setup.resolve_refs("$ref.BucketArn.rapid-test-a", OUTPUTS)


def test_resolve_refs_undeployed_bucket():
    with pytest.raises(setup.SetupError, match="one deployed stack for bucket 'rapid-test-c'"):
        setup.resolve_refs("$ref.BucketName.rapid-test-c", OUTPUTS)


def test_main_sets_up_every_project_and_writes_the_job_summary(syn, monkeypatch, tmp_path):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    args = _files(
        tmp_path,
        [PROJECT, PROJECT_B],
        {"rapid-dev-bucket-rapid-test-a": BUCKET, "rapid-dev-bucket-rapid-test-b": BUCKET_B},
    )

    assert setup.main(args) == 0

    assert set(syn.projects) == {"RAPID A", "RAPID B"}
    # A non-STS and an STS location on each bucket
    assert set(syn.locations) == {
        (b, sts) for b in ("rapid-test-a", "rapid-test-b") for sts in (False, True)
    }
    assert "`rapid-test-a`" in summary.read_text()
    assert "`rapid-test-b`" in summary.read_text()
    assert syn.folders[(syn.projects["RAPID A"], "intake-reports")] in summary.read_text()
    # Both buckets have the same service account: one login
    assert syn.logins == [f"pat-{SERVICE_ACCOUNT}"]


def test_main_sets_up_each_project_as_its_buckets_service_account(syn, monkeypatch, tmp_path):
    monkeypatch.setenv("SYNAPSE_AUTH_TOKEN_7654321", "pat-7654321")
    syn.token_users = {f"pat-{SERVICE_ACCOUNT}": SERVICE_ACCOUNT, "pat-7654321": "7654321"}
    args = _files(
        tmp_path,
        [PROJECT, PROJECT_B],
        {
            "rapid-dev-bucket-rapid-test-a": BUCKET,
            "rapid-dev-bucket-rapid-test-b": {**BUCKET_B, "SynapseServiceAccountId": "7654321"},
        },
    )

    assert setup.main(args) == 0

    assert syn.logins == [f"pat-{SERVICE_ACCOUNT}", "pat-7654321"]
    # Each project's creator, and so its administrator
    assert syn.acls[syn.projects["RAPID A"]] == {SERVICE_ACCOUNT: ADMIN}
    assert syn.acls[syn.projects["RAPID B"]] == {"7654321": ADMIN}


def test_main_missing_token_fails_only_that_accounts_projects(syn, tmp_path, caplog):
    args = _files(
        tmp_path,
        [PROJECT, PROJECT_B],
        {
            "rapid-dev-bucket-rapid-test-a": BUCKET,
            "rapid-dev-bucket-rapid-test-b": {**BUCKET_B, "SynapseServiceAccountId": "7654321"},
        },
    )

    assert setup.main(args) == 1
    assert set(syn.projects) == {"RAPID A"}
    assert "SYNAPSE_AUTH_TOKEN_7654321" in caplog.text


def test_main_continues_past_a_failing_project_and_fails(syn, tmp_path):
    # RAPID A's bucket stack was not deployed
    args = _files(
        tmp_path,
        [PROJECT, PROJECT_B],
        {"rapid-dev-bucket-rapid-test-b": BUCKET_B},
    )

    assert setup.main(args) == 1
    assert set(syn.projects) == {"RAPID B"}


def test_main_project_filter(syn, tmp_path):
    args = _files(tmp_path, [PROJECT], {"rapid-dev-bucket-rapid-test-a": BUCKET})
    with pytest.raises(SystemExit, match="No project 'RAPID Z'"):
        setup.main(args + ["--project", "RAPID Z"])
