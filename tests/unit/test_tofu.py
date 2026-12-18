"""The OpenTofu root module, infra/: the state's encryption."""

import re

from tests.conftest import ROOT


def test_every_state_and_plan_is_encrypted_with_the_bootstraps_key():
    versions = (ROOT / "infra" / "versions.tf").read_text()
    alias = (ROOT / "infra" / "state.yaml").read_text()
    assert "alias/rapid-${Environment}-tofu-state" in alias
    assert 'kms_key_id = "alias/rapid-${var.env}-tofu-state"' in versions
    assert len(re.findall(r"^\s*enforced\s*=\s*true$", versions, re.M)) == 2
