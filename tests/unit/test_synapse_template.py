import pytest

from src.synapse_template import (
    Ref,
    assignee_id,
    find_refs,
    load_template,
    parse_ref,
    project_settings,
    validate_template,
)
from src.utils import VALID_ENVS, load_context_config

A, B = "$ref.BucketName.rapid-test-a", "$ref.BucketName.rapid-test-b"


def test_load_template(tmp_path):
    path = tmp_path / "dev.yaml"
    path.write_text("projects:\n  - name: RAPID A\n    bucket: $ref.BucketName.rapid-test-a\n")
    assert load_template(path) == {"projects": [{"name": "RAPID A", "bucket": A}]}


def test_empty_template_has_no_projects(tmp_path):
    path = tmp_path / "prod.yaml"
    path.write_text("")
    assert load_template(path) == {"projects": []}


@pytest.mark.parametrize(
    "projects, message",
    [
        ("RAPID A", r"projects: 'RAPID A' is not of type 'array'"),
        (["RAPID A"], r"projects\[0\]: 'RAPID A' is not of type 'object'"),
        ([{"bucket": A}], r"projects\[0\]: 'name' is a required property"),
        ([{"name": "  ", "bucket": A}], r"projects\[0\].name: "),
        ([{"name": "a/b", "bucket": A}], r"projects\[0\].name: "),
        ([{"name": "RAPID A"}], r"projects\[0\]: 'bucket' is a required property"),
        ([{"name": "RAPID A", "bucket": "Not A Bucket"}], r"projects\[0\].bucket: "),
        # A bucket_name, not a reference to its stack
        ([{"name": "RAPID A", "bucket": "rapid-test-a"}], r"projects\[0\].bucket: "),
        ([{"name": "RAPID A", "bucket": A, "sts_folder": "a/b"}], r"projects\[0\].sts_folder: "),
        ([{"name": "RAPID A", "bucket": A, "sts_folder": "  "}], r"projects\[0\].sts_folder: "),
        # A reference, but to another output
        ([{"name": "RAPID A", "bucket": "$ref.BucketArn.rapid-test-a"}], r"projects\[0\].bucket: "),
        (
            [{"name": "RAPID A", "bucket": "$ref.BucketName.Not_A_Bucket"}],
            r"projects\[0\].bucket: ",
        ),
        # A misspelled or unknown key
        (
            [{"name": "RAPID A", "bucket": A, "notes": ["$ref.BucketArn"]}],
            r"projects\[0\]: Additional properties are not allowed \('notes' was unexpected\)",
        ),
        (
            [
                {"name": "RAPID A", "bucket": A},
                {"name": "RAPID A", "bucket": B},
            ],
            r"projects\[1\].name 'RAPID A' is used by another project",
        ),
        (
            [
                {"name": "RAPID A", "bucket": A},
                {"name": "RAPID B", "bucket": A},
            ],
            r"projects\[1\].bucket 'rapid-test-a' is used by another project",
        ),
    ],
)
def test_invalid_template_rejected(projects, message):
    with pytest.raises(ValueError, match=message):
        validate_template({"projects": projects})


def _acl(acl, field="project_acl"):
    return [{"name": "RAPID A", "bucket": A, field: acl}]


@pytest.mark.parametrize("field", ["project_acl", "sts_acl", "report_acl"])
def test_acl_accepted(field):
    acl = {"edit_delete": {"team_ids": [3629180]}, "admin": {"user_ids": [1]}}
    validate_template({"projects": _acl(acl, field)})


def test_a_principal_can_be_in_both_acls():
    # view on the project, edit_delete on the sts folder
    project = {
        "name": "RAPID A",
        "bucket": A,
        "project_acl": {"view": {"team_ids": [3629180]}},
        "sts_acl": {"edit_delete": {"team_ids": [3629180]}},
    }
    validate_template({"projects": [project]})


@pytest.mark.parametrize("field", ["project_acl", "sts_acl", "report_acl"])
@pytest.mark.parametrize(
    "acl, message",
    [
        ([], r"{field}: \[\] is not of type 'object'"),
        (
            {"write": {"user_ids": [1]}},
            r"{field}: Additional properties .* \('write' was unexpected",
        ),
        ({"edit": {"principal_ids": [1]}}, r"{field}.edit: Additional properties"),
        ({"edit": {"team_ids": ["3629180"]}}, r"{field}.edit.team_ids\[0\]: '3629180' is not of"),
        ({"edit": {"user_ids": [True]}}, r"{field}.edit.user_ids\[0\]: True is not of type"),
        ({"edit": {"user_ids": [1, 1]}}, r"{field}.edit.user_ids: \[1, 1\] has non-unique"),
        (
            {"edit": {"user_ids": [1]}, "view": {"user_ids": [1]}},
            r"{field}.view: 1 is also under {field}.edit: a principal gets one level",
        ),
        (
            {"edit": {"team_ids": [1]}, "view": {"user_ids": [1]}},
            r"{field}.view: 1 is a user here and a team in {field}.edit",
        ),
    ],
)
def test_invalid_acl_rejected(field, acl, message):
    with pytest.raises(ValueError, match=r"projects\[0\]\." + message.format(field=field)):
        validate_template({"projects": _acl(acl, field)})


@pytest.mark.parametrize(
    "value, ref",
    [
        ("$ref.BucketName.rapid-test-a", Ref("BucketName", "rapid-test-a")),
        (
            "$ref.SynapseServiceAccountId.rapid-test-a",
            Ref("SynapseServiceAccountId", "rapid-test-a"),
        ),
        ("rapid-test-a", None),
        (3629180, None),
    ],
)
def test_parse_ref(value, ref):
    assert parse_ref(value) == ref


@pytest.mark.parametrize(
    "value",
    ["$ref", "$ref.BucketName", "$ref.BucketName.", "$ref..rapid-test-a", "$ref.Bucket-Name.a1b"],
)
def test_malformed_ref_rejected(value):
    with pytest.raises(ValueError, match="must be"):
        parse_ref(value)


def test_find_refs():
    value = {"bucket": A, "project_acl": {"view": {"user_ids": [1]}}, "notes": ["x", B]}
    assert dict(find_refs(value, "p")) == {
        "p.bucket": Ref("BucketName", "rapid-test-a"),
        "p.notes[1]": Ref("BucketName", "rapid-test-b"),
    }


@pytest.mark.parametrize("env", sorted(VALID_ENVS))
def test_repo_templates_reference_configured_buckets(env):
    template = load_template(f"config/synapse/{env}.yaml")
    bucket_names = {b["bucket_name"] for b in load_context_config(env).get("BUCKETS") or []}
    for i, project in enumerate(template["projects"]):
        for where, ref in find_refs(project, f"projects[{i}]"):
            assert ref.bucket in bucket_names, f"{env}: {where} → {ref.bucket}"


def test_project_settings_by_bucket_name():
    notify = {"contributors": {"user_ids": [7000001]}, "failure": {"team_ids": [3412395]}}
    template = {
        "projects": [
            {
                "name": "RAPID A",
                "bucket": A,
                "assignees": {"upload": {"team_id": 3629181}},
                "notify": notify,
            },
            {
                "name": "RAPID B",
                "bucket": B,
                "project_acl": {},
                "assignees": {"files": {"user_id": 3629182}},
                "metadata_schema": "org.example-intake.files-0.1.0",
                "report_schema": "org.example-intake.report-0.1.0",
            },
        ]
    }
    buckets = [{"bucket_name": "rapid-test-a"}, {"bucket_name": "rapid-test-b"}]
    # Only what the pipeline needs (not the upload task's assignee); IDs as strings, and every
    # notify list
    assert project_settings(template, buckets) == {
        "rapid-test-a": {
            "project_name": "RAPID A",
            "notify": {"contributors": ["7000001"], "failure": ["3412395"], "success": []},
        },
        "rapid-test-b": {
            "project_name": "RAPID B",
            "files_assignee_id": "3629182",
            "metadata_schema": "org.example-intake.files-0.1.0",
            "report_schema": "org.example-intake.report-0.1.0",
            "notify": {"contributors": [], "failure": [], "success": []},
        },
    }


def test_settings_left_out_are_not_set():
    # Empty assignees and notify lists, as in the repo's templates
    project = {"name": "RAPID A", "bucket": A, "assignees": {}}
    project.update(notify={"contributors": {}, "success": {"user_ids": []}})
    template = {"projects": [project]}
    validate_template(template)
    assert project_settings(template, [{"bucket_name": "rapid-test-a"}]) == {
        "rapid-test-a": {
            "project_name": "RAPID A",
            "notify": {"contributors": [], "failure": [], "success": []},
        }
    }


@pytest.mark.parametrize(
    "assignee, error",
    [
        ({}, "should be non-empty"),
        ({"team_id": 1, "user_id": 2}, "has too many properties"),
        ({"team_ids": [1]}, "'team_ids' was unexpected"),
    ],
)
def test_an_assignee_is_one_team_or_one_user(assignee, error):
    project = {"name": "RAPID A", "bucket": A, "assignees": {"files": assignee}}
    with pytest.raises(ValueError, match=rf"projects\[0\].assignees.files: .*{error}"):
        validate_template({"projects": [project]})


@pytest.mark.parametrize("assignee", [{"team_id": 1}, {"user_id": 1}])
def test_an_assignee_is_a_team_or_a_user(assignee):
    project = {"name": "RAPID A", "bucket": A, "assignees": {"files": assignee}}
    validate_template({"projects": [project]})
    assert assignee_id(project, "files") == "1"


def test_an_id_is_a_team_or_a_user_in_every_field():
    project = {
        "name": "RAPID A",
        "bucket": A,
        "project_acl": {"view": {"team_ids": [1]}},
        "assignees": {"files": {"user_id": 1}},
    }
    with pytest.raises(
        ValueError, match=r"assignees.files: 1 is a user here and a team in project_acl.view"
    ):
        validate_template({"projects": [project]})


def _notify(notify):
    return {"projects": [{"name": "RAPID A", "bucket": A, "notify": notify}]}


def test_fifty_principals_can_be_notified():
    # A principal in several lists is one recipient
    users = {"user_ids": list(range(1000, 1050))}
    validate_template(_notify({"contributors": users, "failure": users, "success": users}))


def test_more_than_fifty_principals_cannot_be_notified():
    # Synapse sends a message to at most 50 recipients, a team counting as one, and a run sends
    # one message
    notify = {
        "contributors": {"user_ids": list(range(1000, 1030))},
        "failure": {"team_ids": list(range(1030, 1051))},
    }
    with pytest.raises(
        ValueError, match=r"projects\[0\].notify lists 51 principals: .* at most 50"
    ):
        validate_template(_notify(notify))


@pytest.mark.parametrize(
    "notify, message",
    [
        ([7000001], r"notify: \[7000001\] is not of type 'object'"),
        ({"failures": {"user_ids": [7000001]}}, r"notify: .* \('failures' was unexpected\)"),
        ({"success": [7000001]}, r"notify.success: \[7000001\] is not of type 'object'"),
    ],
)
def test_invalid_notify_rejected(notify, message):
    with pytest.raises(ValueError, match=message):
        validate_template(_notify(notify))


def test_every_bucket_needs_a_project():
    with pytest.raises(ValueError, match="BUCKETS rapid-test-b have no project"):
        project_settings(
            {"projects": [{"name": "RAPID A", "bucket": A}]},
            [{"bucket_name": "rapid-test-a"}, {"bucket_name": "rapid-test-b"}],
        )


@pytest.mark.parametrize(
    "schema",
    [
        "org.example-intake.files",  # no version
        "org.example-intake-files-0.1",
        "1org-files-0.1.0",
        "https://repo-prod.prod.sagebase.org/repo/v1/schema/type/registered/org-files-0.1.0",
        7,
    ],
)
@pytest.mark.parametrize("field", ["metadata_schema", "report_schema"])
def test_a_schema_must_be_a_versioned_schema_id(field, schema):
    with pytest.raises(ValueError, match=rf"projects\[0\].{field}: "):
        validate_template({"projects": [{"name": "RAPID A", "bucket": A, field: schema}]})


@pytest.mark.parametrize("field", ["metadata_schema", "report_schema"])
def test_a_schema_id_accepted(field):
    schema = "org.example.rapid-intake.Files2-1.0.10"
    validate_template({"projects": [{"name": "RAPID A", "bucket": A, field: schema}]})
