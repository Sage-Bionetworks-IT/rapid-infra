import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import receipt

ROOT = Path(__file__).parents[2]


def test_a_validator_failure_raises_and_names_its_exit_status():
    failed = subprocess.CompletedProcess([], 2, "", "error: no such file\n")
    with pytest.raises(RuntimeError, match="rddc-sidecar exited 2: error: no such file"):
        receipt._errors(failed)


def test_only_the_validators_errors_are_issues():
    findings = [
        {"severity": "error", "rule": "schema.required", "path": "", "message": "missing url"},
        {
            "severity": "warning",
            "rule": "identity.url_batch_mismatch",
            "path": "/url",
            "message": "m",
        },
    ]
    found = subprocess.CompletedProcess([], 1, json.dumps({"findings": findings}), "")
    assert receipt._errors(found) == ["schema.required at `/`: missing url"]


def test_the_bundled_layout_runs_with_no_rddc_files_set(validator, tmp_path):
    # As in the Lambda bundle: receipt.py and the three rddc-sidecar files in one
    # directory, and no RDDC_FILES
    shutil.copy(ROOT / "src" / "lambda_prepare" / "receipt.py", tmp_path)
    for path in Path(os.environ["RDDC_FILES"]).iterdir():
        if not path.name.startswith("."):
            shutil.copy(path, tmp_path)
    env = {k: v for k, v in os.environ.items() if k not in ("RDDC_FILES", "PYTHONPATH")}
    probe = "import receipt; print(receipt.VALIDATOR.parent, receipt.validator_errors(b'{}')[:1])"
    out = subprocess.run(
        [sys.executable, "-c", probe], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith(f"{tmp_path} ['schema.")
