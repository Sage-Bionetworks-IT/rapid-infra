import json
import sys
from pathlib import Path

import pytest

import executor
import task_run

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import data_manager  # noqa: E402

# poc's bucket, project and data manager (config/aws/poc.yaml, config/synapse/poc.yaml)
BUCKET, PROJECT = "rapid-poc-provider-111111111111", "RAPID executor PoC 2026-12-12"
DATA_MANAGER = 2000001
EXECUTION = "org.sagebionetworks.repo.model.curation.execution."
# What the apply run set up: the project, its folders and its location on the bucket
ENTITIES = {
    (None, PROJECT): "syn10",
    ("syn10", "data"): "syn11",
    ("syn10", "submissions"): "syn12",
    ("syn10", "intake-reports"): "syn13",
}


class FakeSynapse:
    """
    Synapse as the data manager sees it: who they are, each project's tasks, listed page_size at a
    time, and each call.
    """

    def __init__(self, user=DATA_MANAGER):
        self.user, self.tasks, self.calls, self.endpoints = user, {}, [], None
        self.page_size = 10

    def __call__(self, **endpoints):
        self.endpoints = endpoints
        return self

    def login(self, authToken):
        self.token = authToken

    def restGET(self, uri):
        if uri == "/userProfile":
            return {"ownerId": str(self.user)}
        if uri == "/projectSettings/syn10/type/upload":
            return {"locations": [9]}
        return dict(self.tasks[int(uri.rpartition("/")[2])])

    def restPOST(self, uri, body):
        self.calls.append(("POST", uri, body and json.loads(body)))
        if uri == "/curation/task/list":
            request = json.loads(body)
            tasks = [t for t in self.tasks.values() if t["projectId"] == request["projectId"]]
            start = int(request.get("nextPageToken", 0))
            page = {"page": tasks[start : start + self.page_size]}
            if start + self.page_size < len(tasks):
                page["nextPageToken"] = str(start + self.page_size)
            return page
        if uri.endswith("/run"):
            return {"runId": 1, "taskId": int(uri.split("/")[3]), "trigger": "MANUAL"}
        task = {**json.loads(body), "taskId": len(self.tasks) + 1, "etag": "e1"}
        self.tasks[task["taskId"]] = task
        return task

    def restPUT(self, uri, body):
        self.calls.append(("PUT", uri, json.loads(body)))
        task = json.loads(body)
        self.tasks[task["taskId"]] = task
        return task


@pytest.fixture
def syn(monkeypatch):
    fake = FakeSynapse()
    monkeypatch.setattr(data_manager.synapseclient, "Synapse", fake)
    monkeypatch.setattr(
        data_manager,
        "find_entity_id",
        lambda name, parent, *, synapse_client: ENTITIES.get((parent, name)),
    )
    monkeypatch.setenv("SYNAPSE_AUTH_TOKEN", "the-data-managers-own-token")
    return fake


def test_apply_saves_the_config_task_then_starts_its_run(syn, capsys):
    # call under test
    data_manager.main(["--env", "poc", "--bucket", BUCKET, "apply"])

    # As the data manager, on the environment's Synapse stack, in its control project
    assert syn.token == "the-data-managers-own-token"
    assert syn.endpoints["repoEndpoint"] == "https://repo-prod.dev.sagebase.org/repo/v1"
    [(_, _, listed), (_, _, task), run] = syn.calls
    assert listed == {"projectId": "syn100000"}
    assert task == {
        "projectId": "syn100000",
        "dataType": f"config:{BUCKET}",
        "instructions": f"Set up the Synapse project of {BUCKET} from its config.",
        "taskProperties": {
            "concreteType": EXECUTION + "ExternalExecutionTaskProperties",
            "executorId": "rapid-infra-apply",
            "runAsPrincipalId": DATA_MANAGER,
        },
    }
    assert run == ("POST", "/curation/task/1/run", None)
    assert json.loads(capsys.readouterr().out) == {"runId": 1, "taskId": 1, "trigger": "MANUAL"}


def test_upload_task_saves_the_projects_task_on_what_apply_set_up(syn):
    # call under test
    data_manager.main(["--env", "poc", "--bucket", BUCKET, "upload-task"])

    [task] = syn.tasks.values()
    assert task["taskProperties"] == {
        "concreteType": EXECUTION + "UploadTaskProperties",
        "sourceId": "example-source-poc",
        "dataStorageLocationId": 9,
        "dataFolderId": "syn11",
        "submissionsFolderId": "syn12",
        "reportFolderId": "syn13",
        "sidecarSchemaId": "example.org-Sidecar-1.0.0",
        "executorId": "rapid-intake",
        "runAsPrincipalId": DATA_MANAGER,
        "heartbeatSeconds": data_manager.UPLOAD_HEARTBEAT_SECONDS,
        "nextTaskTemplate": {
            "dataType": "qc:${sourceId}:${batchId}",
            "executorId": "cirro-qc-stub",
            "assigneePrincipalId": None,
        },
    }
    assert (task["projectId"], task["dataType"], task["assigneePrincipalId"]) == (
        "syn10",
        "upload:example-source-poc",
        "2000001",
    )


def test_the_upload_tasks_error_contact_is_the_first_of_its_failure_list(syn):
    project = {
        "name": PROJECT,
        "sidecar_schema_id": "example.org-Sidecar-1.0.0",
        "notify": {"failure": {"team_ids": [1000005], "user_ids": [2000002]}},
    }

    # call under test
    task = data_manager.upload_task(syn, project, "src-01", DATA_MANAGER)

    assert task["taskProperties"]["onErrorNotifyPrincipalId"] == "1000005"


def test_the_upload_task_names_the_projects_attestation_text_version(syn):
    project = {
        "name": PROJECT,
        "sidecar_schema_id": "example.org-Sidecar-1.0.0",
        "attestation_text_version": "intake-attestation-v1",
    }

    # call under test
    task = data_manager.upload_task(syn, project, "src-01", DATA_MANAGER)

    assert task["taskProperties"]["attestationTextVersion"] == "intake-attestation-v1"


def test_the_upload_tasks_heartbeat_outlasts_a_run_waiting_for_sync_slots():
    retry = executor.THROTTLE_RETRY
    # Step Functions waits IntervalSeconds, then BackoffRate times longer before each next retry,
    # at most MaxDelaySeconds: about 31 minutes in all
    waits = [
        min(retry["IntervalSeconds"] * retry["BackoffRate"] ** n, retry["MaxDelaySeconds"])
        for n in range(retry["MaxAttempts"])
    ]
    # After up to an interval of quiet before its batches wait (task_run.heartbeat)
    quiet = task_run.HEARTBEAT_SECONDS + sum(waits)
    assert quiet < data_manager.UPLOAD_HEARTBEAT_SECONDS <= 86400


def test_saving_a_task_again_updates_the_one_of_its_data_type(syn):
    data_manager.main(["--env", "poc", "--bucket", BUCKET, "upload-task"])
    syn.tasks[1]["instructions"] = "changed by hand"

    # call under test
    data_manager.main(["--env", "poc", "--bucket", BUCKET, "upload-task"])

    [task] = syn.tasks.values()
    assert syn.calls[-1][:2] == ("PUT", "/curation/task/1")
    # Synapse's etag is sent back, and the config's values replace what changed
    assert (task["etag"], task["instructions"]) == ("e1", data_manager.INSTRUCTIONS)


def test_save_with_its_task_on_the_second_page_updates_it(syn):
    syn.page_size = 1
    for task_id, data_type in [(1, "config:another-bucket"), (2, f"config:{BUCKET}")]:
        syn.tasks[task_id] = {
            "taskId": task_id,
            "projectId": "syn100000",
            "dataType": data_type,
            "etag": f"e{task_id}",
        }
    task = data_manager.config_task("syn100000", BUCKET, DATA_MANAGER)

    # call under test
    saved = data_manager.save(syn, task)

    assert [call[:3] for call in syn.calls] == [
        ("POST", "/curation/task/list", {"projectId": "syn100000"}),
        ("POST", "/curation/task/list", {"projectId": "syn100000", "nextPageToken": "1"}),
        ("PUT", "/curation/task/2", {**task, "taskId": 2, "etag": "e2"}),
    ]
    assert saved == {**task, "taskId": 2, "etag": "e2"}
    assert syn.tasks[1]["dataType"] == "config:another-bucket"


def test_apply_without_a_control_project_says_so(syn, monkeypatch):
    load = data_manager.load_template

    def without_control_project(path):
        return {k: v for k, v in load(path).items() if k != "control_project_id"}

    monkeypatch.setattr(data_manager, "load_template", without_control_project)

    with pytest.raises(SystemExit, match="config/synapse/poc.yaml has no control_project_id"):
        # call under test
        data_manager.main(["--env", "poc", "--bucket", BUCKET, "apply"])

    assert syn.calls == [] and syn.tasks == {}


def test_someone_other_than_the_data_manager_cannot_consent(syn):
    syn.user = 999

    with pytest.raises(SystemExit, match="Only rapid-poc-provider-111111111111's data manager"):
        # call under test
        data_manager.main(["--env", "poc", "--bucket", BUCKET, "apply"])

    assert syn.calls == [] and syn.tasks == {}
