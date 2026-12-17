"""infra/state.yaml: the CloudFormation template of an environment's OpenTofu state bucket and key."""

import pytest
import yaml

from tests.conftest import ROOT

RESOURCES = yaml.safe_load((ROOT / "infra/state.yaml").read_text())["Resources"]
ENVS = sorted(
    p.stem for p in (ROOT / "config/aws").glob("*.yaml") if p.stem not in ("base", "example")
)


def test_every_resource_is_kept_when_the_stack_is_deleted_or_replaces_it():
    # A new key could not decrypt the state, and a new bucket would not hold it
    assert set(RESOURCES) == {"StateBucket", "StateBucketPolicy", "StateKey", "StateKeyAlias"}
    for name, resource in RESOURCES.items():
        assert resource["DeletionPolicy"] == resource["UpdateReplacePolicy"] == "Retain", name


def test_the_state_bucket_is_versioned_private_encrypted_and_tls_only():
    bucket = RESOURCES["StateBucket"]["Properties"]
    assert bucket["BucketName"] == {"Fn::Sub": "rapid-${Environment}-tofu-state-${AWS::AccountId}"}
    assert bucket["VersioningConfiguration"] == {"Status": "Enabled"}
    assert set(bucket["PublicAccessBlockConfiguration"].values()) == {True}
    assert len(bucket["PublicAccessBlockConfiguration"]) == 4
    assert bucket["OwnershipControls"] == {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}
    (sse,) = bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert sse["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"
    (deny,) = RESOURCES["StateBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    assert deny["Effect"] == "Deny" and deny["Action"] == "s3:*"
    assert deny["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}


def test_the_state_key_rotates_and_has_the_alias_tofu_reads():
    assert RESOURCES["StateKey"]["Properties"]["EnableKeyRotation"] is True
    alias = RESOURCES["StateKeyAlias"]["Properties"]
    assert alias == {
        "AliasName": {"Fn::Sub": "alias/rapid-${Environment}-tofu-state"},
        "TargetKeyId": {"Ref": "StateKey"},
    }


@pytest.mark.parametrize("env", ENVS)
def test_the_state_bucket_and_key_carry_the_environments_cost_center(env):
    configs = [
        yaml.safe_load((ROOT / f"config/aws/{name}.yaml").read_text()) for name in ("base", env)
    ]
    cost_center = {**configs[0]["TAGS"], **(configs[1].get("TAGS") or {})}["CostCenter"]
    for kept in ("StateBucket", "StateKey"):
        tags = {t["Key"]: t["Value"] for t in RESOURCES[kept]["Properties"]["Tags"]}
        assert tags["CostCenter"] == cost_center, (env, kept)
