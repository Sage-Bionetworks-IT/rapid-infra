"""src/tfvars.py: an environment's config, rendered as the AWS root module's variables."""

import json
import zipfile

import pytest

from src import tfvars
from src.synapse_template import load_template
from src.utils import VALID_ENVS, load_context_config
from tests.conftest import ROOT

ZIPS = {"prepare": "build/lambda/prepare.zip", "sync": "build/lambda/sync.zip"}


def _vars(env):
    template = load_template(ROOT / "config" / "synapse" / f"{env}.yaml")
    return tfvars.aws_vars(env, load_context_config(env), template, ZIPS)


@pytest.mark.parametrize("env", sorted(VALID_ENVS))
def test_every_variable_of_the_root_module_is_rendered(env):
    declared = set()
    for path in (ROOT / "infra" / "aws").glob("*.tf"):
        declared |= {
            line.split('"')[1]
            for line in path.read_text().splitlines()
            if line.startswith("variable ")
        }
    assert set(_vars(env)) == declared


def test_dev_renders_its_bucket_with_its_project_and_owners():
    assert _vars("dev")["buckets"] == {
        "rapid-dev-provider-example": {
            "service_account_id": "3631461",
            "project_name": "RAPID dev provider examples",
            "owner_ids": ["3627882"],
        }
    }
    assert _vars("dev")["aws_account"] == "576802370683"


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
    rendered = tfvars.aws_vars("prod", config, template, ZIPS)
    assert rendered["buckets"]["rapid-test-a"]["owner_ids"] == ["1000001", "1000002", "2000001"]


def test_every_bucket_needs_a_project():
    with pytest.raises(ValueError, match="BUCKETS rapid-dev-provider-example have no project"):
        tfvars.aws_vars("dev", load_context_config("dev"), {"projects": []}, ZIPS)


def test_a_bundle_holds_its_modules_at_the_root(tmp_path):
    zip_path = tmp_path / "prepare.zip"
    tfvars.bundle(ROOT / "src" / "lambda_prepare", zip_path)
    assert zipfile.ZipFile(zip_path).namelist() == ["prepare.py"]


def test_the_rendered_variables_are_json(tmp_path, monkeypatch):
    monkeypatch.setattr(tfvars, "bundle", lambda *args: None)
    tfvars.main("prod", str(tmp_path))
    rendered = json.loads((tmp_path / "aws.tfvars.json").read_text())
    assert rendered["lambda_zips"] == {
        "prepare": str(tmp_path / "lambda" / "prepare.zip"),
        "sync": str(tmp_path / "lambda" / "sync.zip"),
    }
