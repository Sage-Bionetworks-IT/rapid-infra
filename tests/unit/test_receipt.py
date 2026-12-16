import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import receipt

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import make_fixtures  # noqa: E402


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


GOOD = make_fixtures.good("provider-a", "src-01", "org-01", "fx-01", receipt.SUPPORTED_VERSION)[0]
WHERE = {"bucket": "provider-a", "prefix": "src-01/fx-01/", "source_id": "src-01"}


def test_crowded_folders_names_each_folder_past_synapses_limit(monkeypatch):
    monkeypatch.setattr(receipt, "MAX_FOLDER_CHILDREN", 2)
    paths = ["a.csv", "data/1.csv", "data/2.csv", "data/sub/3.csv", "two/1.csv", "two/2.csv"]

    # call under test
    issues = receipt.crowded_folders(paths, "src-01/b-01/")

    # The batch folder holds a.csv, data and two, and data holds 1.csv, 2.csv and sub; two holds
    # 2, the most
    assert [issue.partition(" would")[0] for issue in issues] == [
        "the folder `src-01/b-01/`",
        "the folder `src-01/b-01/data/`",
    ]


def test_a_sidecar_in_its_own_folder_for_its_bucket_has_no_issue():
    assert receipt.check_sidecar(GOOD, **WHERE, contributor_id="org-01") == []


def test_a_sidecar_for_another_source_has_that_issue():
    issues = receipt.check_sidecar({**GOOD, "sourceId": "src-09"}, **WHERE, contributor_id="org-01")
    assert "`sourceId` `src-09` is not the bucket's `src-01`" in issues


def test_content_urls_that_cannot_be_synapse_names_are_capped():
    distribution = [{"@type": "cr:FileObject", "contentUrl": f"d/{i:02d}:x.csv"} for i in range(60)]
    issues = receipt.check_sidecar(
        {**GOOD, "distribution": distribution}, **WHERE, contributor_id="org-01"
    )
    assert len([i for i in issues if "cannot name a Synapse file or folder" in i]) == 50
    assert "and 10 more such `contentUrl`s" in issues


def test_the_validator_runs_with_no_environment(tmp_path, monkeypatch):
    # The Lambda's AWS credentials are in its environment
    finding = '{"findings": [{"severity": "error", "rule": "r", "path": "", "message": "%s"}]}'
    script = tmp_path / "rddc-sidecar"
    script.write_text(f"#!/bin/sh\nprintf '{finding}' \"$AWS_SECRET_ACCESS_KEY\"\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.setattr(receipt, "VALIDATOR", script)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "a-secret")
    sidecar = tmp_path / "_sidecar.json"
    sidecar.write_text("{}")
    assert receipt.validator_errors(sidecar) == ["r at `/`: "]


def test_a_sidecar_with_only_a_validator_warning_has_no_validator_errors(validator, tmp_path):
    sidecar, _ = make_fixtures.good(
        "provider-a", "src-01", "org-01", "fx-01", receipt.SUPPORTED_VERSION
    )
    sidecar["url"] = sidecar["url"].removesuffix("fx-01/") + "elsewhere/"
    path = tmp_path / "_sidecar.json"
    path.write_text(json.dumps(sidecar))
    report = subprocess.run(
        [str(validator), "validate", str(path), "--no-data", "--format", "json"],
        capture_output=True,
        text=True,
    )
    assert {f["severity"] for f in json.loads(report.stdout)["findings"]} == {"warning"}
    assert receipt.validator_errors(path) == []


def test_the_bundled_layout_runs_with_no_rddc_files_set(validator, tmp_path):
    # As in the Lambda bundle: receipt.py, telemetry.py and the three rddc-sidecar files in one
    # directory, and no RDDC_FILES
    for path in (ROOT / "src" / "lambda_prepare" / "receipt.py", ROOT / "src" / "telemetry.py"):
        shutil.copy(path, tmp_path)
    for path in Path(os.environ["RDDC_FILES"]).iterdir():
        if not path.name.startswith("."):
            shutil.copy(path, tmp_path)
    env = {k: v for k, v in os.environ.items() if k not in ("RDDC_FILES", "PYTHONPATH")}
    (tmp_path / "_sidecar.json").write_text("{}")
    probe = (
        "import receipt; print(receipt.VALIDATOR.parent, "
        "receipt.validator_errors('_sidecar.json')[:1])"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith(f"{tmp_path} ['schema.")
