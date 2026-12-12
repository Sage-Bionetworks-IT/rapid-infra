import json
import re

import pytest

from src.synapse_template import (
    PERMISSIONS,
    Ref,
    compile_projects,
    find_refs,
    load_template,
    parse_ref,
    synapseformation_template,
    validate_template,
)
from src.utils import VALID_ENVS, load_context_config

A, B = "$ref.BucketName.rapid-test-a", "$ref.BucketName.rapid-test-b"
# What every project needs besides its name and bucket
S = {"sidecar_schema_id": "example.org-Sidecar-1.0.0"}


def test_load_template(tmp_path):
    path = tmp_path / "dev.yaml"
    path.write_text(
        "projects:\n  - name: RAPID A\n    bucket: $ref.BucketName.rapid-test-a\n"
        "    sidecar_schema_id: example.org-Sidecar-1.0.0\n"
    )
    assert load_template(path) == {"projects": [{"name": "RAPID A", "bucket": A, **S}]}


def test_empty_template_has_no_projects(tmp_path):
    path = tmp_path / "prod.yaml"
    path.write_text("")
    assert load_template(path) == {"projects": []}


@pytest.mark.parametrize(
    "projects, message",
    [
        ("RAPID A", r"projects: 'RAPID A' is not of type 'array'"),
        (["RAPID A"], r"projects\[0\]: 'RAPID A' is not of type 'object'"),
        ([{"bucket": A, **S}], r"projects\[0\]: 'name' is a required property"),
        ([{"name": "  ", "bucket": A, **S}], r"projects\[0\].name: "),
        ([{"name": "a/b", "bucket": A, **S}], r"projects\[0\].name: "),
        ([{"name": "RAPID A", **S}], r"projects\[0\]: 'bucket' is a required property"),
        ([{"name": "RAPID A", "bucket": "Not A Bucket", **S}], r"projects\[0\].bucket: "),
        # A bucket_name, not a reference to its stack
        ([{"name": "RAPID A", "bucket": "rapid-test-a", **S}], r"projects\[0\].bucket: "),
        (
            [{"name": "RAPID A", "bucket": A, **S, "sts_folder": "a/b"}],
            r"projects\[0\].sts_folder: ",
        ),
        (
            [{"name": "RAPID A", "bucket": A, **S, "sts_folder": "  "}],
            r"projects\[0\].sts_folder: ",
        ),
        # A reference, but to another output
        (
            [{"name": "RAPID A", "bucket": "$ref.BucketArn.rapid-test-a", **S}],
            r"projects\[0\].bucket: ",
        ),
        (
            [{"name": "RAPID A", "bucket": "$ref.BucketName.Not_A_Bucket", **S}],
            r"projects\[0\].bucket: ",
        ),
        # A misspelled or unknown key
        (
            [{"name": "RAPID A", "bucket": A, **S, "notes": ["$ref.BucketArn"]}],
            r"projects\[0\]: Additional properties are not allowed \('notes' was unexpected\)",
        ),
        (
            [
                {"name": "RAPID A", "bucket": A, **S},
                {"name": "RAPID A", "bucket": B, **S},
            ],
            r"projects\[1\].name 'RAPID A' is used by another project",
        ),
        (
            [
                {"name": "RAPID A", "bucket": A, **S},
                {"name": "RAPID B", "bucket": A, **S},
            ],
            r"projects\[1\].bucket 'rapid-test-a' is used by another project",
        ),
    ],
)
def test_invalid_template_rejected(projects, message):
    with pytest.raises(ValueError, match=message):
        validate_template({"projects": projects})


def _acl(acl, field="project_acl"):
    return [{"name": "RAPID A", "bucket": A, **S, field: acl}]


@pytest.mark.parametrize("field", ["project_acl", "sts_acl", "report_acl"])
def test_acl_accepted(field):
    acl = {"edit_delete": {"team_ids": [3629180]}, "admin": {"user_ids": [1]}}
    validate_template({"projects": _acl(acl, field)})


def test_a_principal_can_be_in_both_acls():
    # view on the project, edit_delete on the sts folder
    project = {
        "name": "RAPID A",
        "bucket": A,
        **S,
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
    value = {"bucket": A, **S, "project_acl": {"view": {"user_ids": [1]}}, "notes": ["x", B]}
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


def test_compile_projects_gives_each_bucket_its_runs_settings():
    notify = {"contributors": {"user_ids": [7000001]}, "failure": {"team_ids": [3412395]}}
    template = {
        "projects": [
            {**PRIVATE, "bucket": A, "name": "RAPID A", "notify": notify},
            {**PRIVATE, "project_acl": {}},
        ]
    }
    projects = compile_projects(template, TASK_BUCKETS)
    # IDs as strings, and every notify list
    assert {
        bucket: {k: v[k] for k in ("contributorId", "notify")} for bucket, v in projects.items()
    } == {
        "rapid-test-a": {
            "contributorId": "contributor-a",
            "notify": {"contributors": ["7000001"], "failure": ["3412395"], "success": []},
        },
        "rapid-test-b": {
            "contributorId": "contributor-b",
            "notify": {"contributors": [], "failure": [], "success": []},
        },
    }
    assert projects["rapid-test-b"]["dataManagerId"] == "7000002"
    assert projects["rapid-test-b"]["template"] == synapseformation_template(
        template["projects"][1], "rapid-test-b"
    )


def test_an_id_is_a_team_or_a_user_in_every_field():
    project = {
        "name": "RAPID A",
        "bucket": A,
        **S,
        "project_acl": {"view": {"team_ids": [1]}},
        "notify": {"failure": {"user_ids": [1]}},
    }
    with pytest.raises(
        ValueError, match=r"notify.failure: 1 is a user here and a team in project_acl.view"
    ):
        validate_template({"projects": [project]})


def _notify(notify):
    return {"projects": [{"name": "RAPID A", "bucket": A, **S, "notify": notify}]}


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


TASK_BUCKETS = [
    {
        "bucket_name": "rapid-test-a",
        "data_manager_id": "2000001",
        "source_id": "source-a",
        "contributor_id": "contributor-a",
    },
    {
        "bucket_name": "rapid-test-b",
        "data_manager_id": "7000002",
        "source_id": "source-b",
        "contributor_id": "contributor-b",
    },
]
# Team 3629180 and user 1 are in both project_acl and report_acl, at different levels
SHARED = {
    "name": "RAPID A",
    "bucket": A,
    "sidecar_schema_id": "example.org-Sidecar-1.0.0",
    "project_acl": {"admin": {"user_ids": [1]}, "view": {"team_ids": [3629180]}},
    "sts_acl": {"edit": {"team_ids": [3629180]}, "view": {"user_ids": [7]}},
    "report_acl": {"edit": {"team_ids": [3629180]}, "view": {"user_ids": [1]}},
}
PRIVATE = {"name": "RAPID B", "bucket": B, **S}


def _by_principal(grants):
    return sorted(grants, key=lambda g: g["principal"])


def test_every_bucket_needs_a_project():
    with pytest.raises(ValueError, match="BUCKETS rapid-test-b have no project"):
        compile_projects({"projects": [SHARED]}, TASK_BUCKETS)


def test_compile_projects_rejects_a_project_whose_bucket_is_not_in_buckets():
    template = {"projects": [SHARED, {"name": "RAPID Z", "bucket": "$ref.BucketName.rapid-test-z"}]}
    with pytest.raises(ValueError, match="Project 'RAPID Z' names rapid-test-z, not in BUCKETS"):
        compile_projects(template, TASK_BUCKETS[:1])


@pytest.mark.parametrize("field", ["project_acl", "sts_acl", "report_acl"])
def test_compile_projects_rejects_an_acl_that_lists_the_data_manager(field):
    project = {**PRIVATE, field: {"edit": {"user_ids": [7000002]}}}
    with pytest.raises(ValueError, match=f"{field}.edit lists the data manager 7000002"):
        compile_projects({"projects": [project]}, TASK_BUCKETS[1:])


def _resources(project=SHARED):
    return synapseformation_template(project, "rapid-test-a")["resources"]


@pytest.mark.parametrize("project", [SHARED, PRIVATE])
def test_synapseformation_template_references_only_its_own_resources(project):
    template = synapseformation_template(project, "rapid-test-a")
    resources = template["resources"]
    refs = []

    def walk(value):
        if isinstance(value, dict):
            if "Ref" in value:
                assert value == {"Ref": value["Ref"]} and value["Ref"] in resources, value
                refs.append(value["Ref"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(template)
    for name, resource in resources.items():
        props = resource["properties"]
        for value in [props.get("resource"), props.get("parent"), *props.get("locations", [])]:
            assert value is None or set(value) == {"Ref"}, name
    assert refs
    assert not re.search(r"syn\d+", json.dumps(template))


def test_every_acl_is_exclusive():
    acls = {name: r for name, r in _resources().items() if r["type"] == "acl"}
    assert set(acls) == {"project_acl", "sts_folder_acl", "report_folder_acl"}
    assert all(acl["properties"]["exclusive"] is True for acl in acls.values())


def test_sts_uploads_wait_for_the_sts_folder_acl():
    # Upload credentials exist only once the sts folder is shared with sts_acl alone
    assert _resources()["sts_uploads"]["depends_on"] == ["sts_folder_acl"]


def test_sts_folder_acl_is_exactly_sts_acl():
    acl = _resources()["sts_folder_acl"]["properties"]
    assert acl["resource"] == {"Ref": "sts_folder"}
    assert _by_principal(acl["grants"]) == [
        {"principal": 7, "access_type": ["READ"]},
        {"principal": 3629180, "access_type": ["READ", "DOWNLOAD", "CREATE", "UPDATE"]},
    ]


@pytest.mark.parametrize("report_acl", [None, {}])
def test_report_folder_has_no_acl_of_its_own_without_a_report_acl(report_acl):
    project = {**SHARED, "report_acl": report_acl}
    assert "report_folder_acl" not in _resources(project)


def test_report_folder_acl_gives_a_principal_in_both_acls_the_higher_level():
    acl = _resources()["report_folder_acl"]["properties"]
    assert acl["resource"] == {"Ref": "report_folder"}
    assert _by_principal(acl["grants"]) == [
        # admin on the project, view on the reports
        {"principal": 1, "access_type": PERMISSIONS["admin"]},
        # view on the project, edit on the reports
        {"principal": 3629180, "access_type": ["READ", "DOWNLOAD", "CREATE", "UPDATE"]},
    ]


@pytest.mark.parametrize("project", [SHARED, PRIVATE])
def test_synapseformation_parses_the_template(project):
    engine = pytest.importorskip("synapseformation.engine")
    specs = engine.parse_template(synapseformation_template(project, "rapid-test-a"))
    order = [spec.logical_name for spec in specs]
    assert sorted(order) == sorted(_resources(project))
    assert order.index("sts_folder_acl") < order.index("sts_uploads")


@pytest.mark.parametrize("principal", [273948, 273949])
@pytest.mark.parametrize("kind", ["team_ids", "user_ids"])
def test_synapse_public_groups_cannot_be_shared_with(principal, kind):
    # 273948: every signed-in user; 273949: the public
    with pytest.raises(ValueError, match=rf"projects\[0\]\.sts_acl\.view\.{kind}\[0\]: "):
        validate_template({"projects": _acl({"view": {kind: [principal]}}, "sts_acl")})
