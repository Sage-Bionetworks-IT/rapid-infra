import pytest

from src.synapse_template import (
    Ref,
    find_refs,
    load_template,
    parse_ref,
    project_names,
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


def _acl(acl):
    return [{"name": "RAPID A", "bucket": A, "project_acl": acl}]


def test_acl_accepted():
    validate_template(
        {"projects": _acl({"edit": {"team_ids": [3629180]}, "admin": {"user_ids": [1]}})}
    )


@pytest.mark.parametrize(
    "acl, message",
    [
        ([], r"project_acl: \[\] is not of type 'object'"),
        (
            {"write": {"user_ids": [1]}},
            r"project_acl: Additional properties .* \('write' was unexpected",
        ),
        ({"edit": {"principal_ids": [1]}}, r"project_acl.edit: Additional properties"),
        (
            {"edit": {"team_ids": ["3629180"]}},
            r"project_acl.edit.team_ids\[0\]: '3629180' is not of type",
        ),
        ({"edit": {"user_ids": [True]}}, r"project_acl.edit.user_ids\[0\]: True is not of type"),
        (
            {"edit": {"user_ids": [1, 1]}},
            r"project_acl.edit.user_ids: \[1, 1\] has non-unique elements",
        ),
        (
            {"edit": {"user_ids": [1]}, "view": {"user_ids": [1]}},
            r"project_acl.view: 1 is also under project_acl.edit: a principal gets one level",
        ),
        (
            {"edit": {"team_ids": [1]}, "view": {"user_ids": [1]}},
            r"project_acl.view: 1 is a user here and a team in project_acl.edit",
        ),
    ],
)
def test_invalid_acl_rejected(acl, message):
    with pytest.raises(ValueError, match=r"projects\[0\]\." + message):
        validate_template({"projects": _acl(acl)})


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


def test_project_names_by_bucket_name():
    template = {"projects": [{"name": "RAPID A", "bucket": A}, {"name": "RAPID B", "bucket": B}]}
    buckets = [{"bucket_name": "rapid-test-a"}, {"bucket_name": "rapid-test-b"}]
    assert project_names(template, buckets) == {
        "rapid-test-a": "RAPID A",
        "rapid-test-b": "RAPID B",
    }


def test_every_bucket_needs_a_project():
    with pytest.raises(ValueError, match="BUCKETS rapid-test-b have no project"):
        project_names(
            {"projects": [{"name": "RAPID A", "bucket": A}]},
            [{"bucket_name": "rapid-test-a"}, {"bucket_name": "rapid-test-b"}],
        )
