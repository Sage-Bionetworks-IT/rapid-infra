"""src/tfvars.py: an environment's config, rendered as the AWS root's and each bucket root's variables."""

import json
import os
import zipfile

import pytest

from src import tfvars
from src.synapse_template import load_template
from src.utils import load_context_config
from tests.conftest import ENVS, ROOT, declared_variables

ZIPS = {"prepare": "build/lambda/prepare.zip", "sync": "build/lambda/sync.zip"}


def _vars(env):
    template = load_template(ROOT / "config" / "synapse" / f"{env}.yaml")
    return tfvars.aws_vars(env, load_context_config(env), template, ZIPS)


@pytest.mark.parametrize("env", ENVS)
def test_every_variable_of_the_aws_root_and_nothing_else_is_rendered(env):
    assert set(_vars(env)) == declared_variables("aws")


@pytest.mark.parametrize("env", ENVS)
def test_every_variable_of_the_bucket_root_but_the_token_is_rendered(env):
    template = load_template(ROOT / "config" / "synapse" / f"{env}.yaml")
    for bucket, variables in tfvars.bucket_vars(env, load_context_config(env), template).items():
        assert set(variables) | {"synapse_token"} == declared_variables("bucket"), bucket


def test_dev_renders_its_bucket_with_its_project_and_owners():
    assert _vars("dev")["buckets"] == {
        "rapid-dev-provider-example": {
            "service_account_id": "3631461",
            "project_name": "RAPID dev provider examples",
        }
    }
    assert _vars("dev")["aws_account"] == "576802370683"
    template = load_template(ROOT / "config" / "synapse" / "dev.yaml")
    bucket = tfvars.bucket_vars("dev", load_context_config("dev"), template)
    assert {k: v for k, v in bucket["rapid-dev-provider-example"].items() if "acl" not in k} == {
        "env": "dev",
        "aws_account": "576802370683",
        "tags": load_context_config("dev")["TAGS"],
        "data_store_tags": load_context_config("dev")["DATA_STORE_TAGS"],
        "synapse_aws_account_ids": load_context_config("dev")["SYNAPSE"]["aws_account_ids"],
        "repo_endpoint": "https://repo-prod.prod.sagebase.org/repo/v1",
        "file_endpoint": "https://repo-prod.prod.sagebase.org/file/v1",
        "owner_ids": ["3627882"],
        "sidecar_filename": "sidecar.json",
        "synapse_in_a_box": False,
        "service_account_id": "3631461",
        "bucket": "rapid-dev-provider-example",
        "project_name": "RAPID dev provider examples",
        "sts_folder": "sts",
    }


def test_owner_ids_are_the_teams_then_the_users():
    config = {
        **load_context_config("prod"),
        "BUCKETS": [
            {
                "bucket_name": "rapid-test-a",
                "service_account_id": "3000001",
                "synapse_owners": {"user_ids": [2000001], "team_ids": [1000001, 1000002]},
            }
        ],
    }
    template = {"projects": [{"name": "RAPID A", "bucket": "$ref.BucketName.rapid-test-a"}]}
    rendered = tfvars.bucket_vars("prod", config, template)
    assert rendered["rapid-test-a"]["owner_ids"] == ["1000001", "1000002", "2000001"]


def test_every_bucket_needs_a_project_and_every_project_a_bucket():
    with pytest.raises(ValueError, match="BUCKETS rapid-dev-provider-example have no project"):
        tfvars.aws_vars("dev", load_context_config("dev"), {"projects": []}, ZIPS)
    stray = {"name": "RAPID Z", "bucket": "$ref.BucketName.rapid-test-z"}
    template = load_template(ROOT / "config" / "synapse" / "dev.yaml")
    with pytest.raises(ValueError, match="names rapid-test-z, not in BUCKETS"):
        tfvars.aws_vars(
            "dev", load_context_config("dev"), {"projects": template["projects"] + [stray]}, ZIPS
        )


def test_a_synapse_in_a_box_sandbox_calls_synapse_at_its_api_url():
    config = load_context_config("dev")
    template = load_template(ROOT / "config" / "synapse" / "dev.yaml")
    assert _vars("dev")["synapse_endpoint"] == "https://repo-prod.prod.sagebase.org"
    assert not _vars("dev")["synapse_in_a_box"]
    sandbox = {
        **config,
        "SYNAPSE_IN_A_BOX": True,
        "SYNAPSE": {
            "endpoint": "http://localhost:8080/services-repository-develop-SNAPSHOT",
            "api_url": "http://backend:8080/services-repository-develop-SNAPSHOT",
            "aws_account_ids": ["000000000000"],
        },
    }
    rendered = tfvars.aws_vars("dev", sandbox, template, ZIPS)
    assert (
        rendered["synapse_endpoint"] == "http://backend:8080/services-repository-develop-SNAPSHOT"
    )
    assert rendered["synapse_in_a_box"]
    [bucket] = tfvars.bucket_vars("dev", sandbox, template).values()
    assert bucket["synapse_in_a_box"]
    # The deploy itself calls Synapse at its endpoint
    assert (
        bucket["repo_endpoint"]
        == "http://localhost:8080/services-repository-develop-SNAPSHOT/repo/v1"
    )


def test_the_sync_bundle_is_built_for_syncs_architecture(tmp_path, monkeypatch):
    built = {}
    monkeypatch.setattr(
        tfvars, "bundle", lambda source, path, *args: built.update({path.name: args})
    )
    tfvars.main("prod", str(tmp_path))
    assert built["sync.zip"][1] == load_context_config("prod")["SYNC"]["lambda_architecture"]


def test_a_bundle_holds_its_modules_at_the_root(tmp_path):
    zip_path = tmp_path / "prepare.zip"
    tfvars.bundle(ROOT / "src" / "lambda_prepare", zip_path)
    assert zipfile.ZipFile(zip_path).namelist() == ["prepare.py"]


def test_a_bundle_of_the_same_files_is_the_same_bytes(tmp_path):
    # Its hash is the function's source_code_hash: a new one plans a change
    source = tmp_path / "source"
    source.mkdir()
    (source / "handler.py").write_text("print('hi')\n")
    tfvars.bundle(source, tmp_path / "first.zip")
    os.utime(source / "handler.py", (0, 0))
    tfvars.bundle(source, tmp_path / "second.zip")
    assert (tmp_path / "first.zip").read_bytes() == (tmp_path / "second.zip").read_bytes()


def test_main_writes_the_variables_with_the_bundles_paths_in_the_build_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tfvars, "bundle", lambda *args: None)
    tfvars.main("prod", str(tmp_path))
    rendered = json.loads((tmp_path / "aws.tfvars.json").read_text())
    assert rendered["lambda_zips"] == {
        "prepare": str(tmp_path / "lambda" / "prepare.zip"),
        "sync": str(tmp_path / "lambda" / "sync.zip"),
    }
