"""
Prepare, on sidecars that rddc-sidecar generates for small batches, and its run with stand-ins for
S3 and SSM.
"""

import json
import subprocess

import pytest

import prepare
from tests.unit.fakes import FakeS3

RESULTS = "rapid-test-sync-results-111111111111"
CONFIG = {
    "project_name": "RAPID A",
    "pat_secret": "rapid-test-synapse-pat-3",
    "source_id": "source-a",
    "contributor_id": "contributor-a",
    "notify": {"contributors": [], "failure": ["1000005"], "success": []},
}
PREFIX = "source-a/b01/"
SIDECAR = f"{PREFIX}_sidecar.json"
RUN = "arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:run-1"
START = "2026-12-17T10:00:00.000Z"


class FakeSSM:
    class exceptions:
        class ParameterNotFound(Exception):
            pass

    def get_parameter(self, Name):
        if Name != "/rapid-test-sync/buckets/provider-a":
            raise self.exceptions.ParameterNotFound(Name)
        return {"Parameter": {"Value": json.dumps(CONFIG)}}


@pytest.fixture(scope="module")
def batch(tmp_path_factory, validator):
    """A batch's objects in provider-a, by key: two files, and the sidecar rddc-sidecar makes."""
    folder = tmp_path_factory.mktemp("batch")
    (folder / "docs").mkdir()
    (folder / "README.md").write_text("# Read me\n")
    (folder / "docs" / "dictionary.csv").write_text("a,b\n1,2\n")
    subprocess.run(
        [validator, "generate", folder, "--quiet", "--batch-id", "b01", "--bucket", "provider-a",
         "--source-id", "source-a", "--contributor-id", "contributor-a",
         "--prefix", "{sourceId}/{batchId}/", "--contributor-contact", "a@example.org",
         "--attest-direct-identifiers-removed"],
        check=True,
    )  # fmt: skip
    return {
        ("provider-a", PREFIX + path.relative_to(folder).as_posix()): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def aws(monkeypatch, validator, batch):
    """The stand-ins, with the batch in its bucket."""
    monkeypatch.setenv("SIDECAR_FILENAME", "_sidecar.json")
    monkeypatch.setenv("BUCKET_PARAMETERS", "/rapid-test-sync/buckets")
    monkeypatch.setattr(prepare, "VALIDATOR", validator)
    s3 = FakeS3(batch)
    monkeypatch.setattr(prepare, "s3", s3)
    monkeypatch.setattr(prepare, "ssm", FakeSSM())
    return s3


def _run(key=SIDECAR, bucket="provider-a"):
    event = {"bucket": {"name": bucket}, "object": {"key": key}, "request-id": "REQ1"}
    return prepare.handler(
        {"detail": event, "run_id": "run-1", "execution_arn": RUN, "start_time": START}, None
    )


def _edit_sidecar(s3, change, key=SIDECAR):
    sidecar = json.loads(s3.objects[("provider-a", key)])
    change(sidecar)
    s3.objects[("provider-a", key)] = json.dumps(sidecar).encode()


def _receipt(s3):
    return s3.json(RESULTS, "runs/run-1/receipt.json")


def test_a_valid_batch_registers_every_file_it_lists(aws):
    s3 = aws
    context = _run()
    assert context == {
        "run_id": "run-1",
        "execution_arn": RUN,
        "start_time": START,
        # Tracing is off in the tests
        "traceparent": "",
        "bucket": "provider-a",
        "prefix": PREFIX,
        "sidecar_key": SIDECAR,
        "sidecar_request_id": "REQ1",
        "batch_id": "b01",
        "receipt_key": "runs/run-1/receipt.json",
        "items_key": "runs/run-1/items.json",
        "results_prefix": "runs/run-1/map",
        "rejected": False,
        "busy": False,
        # The project, the secret, the source and the contributor come from config
        **CONFIG,
    }
    sidecar = s3.json("provider-a", SIDECAR)
    file_ids = [f["@id"] for f in sidecar["distribution"]]
    # Each file's attribution, then what the sidecar and rddc-sidecar's inspect --files give it
    annotations = {
        "sourceId": "source-a",
        "contributorId": "contributor-a",
        "batchId": "b01",
        "sidecarId": sidecar["@id"],
        "sidecarVersion": "0.1.0",
        "modality": "metadata",
        "rddcClass": "DocumentationFile",
        "directIdentifiersRemoved": True,
        "synthetic": False,
        "containsDates": False,
        "containsSubStateGeography": False,
        "containsFreeText": False,
        "containsBiometricIdentifiers": False,
    }
    assert s3.json(RESULTS, "runs/run-1/items.json") == [
        {
            "key": f"{PREFIX}README.md",
            "size": 10,
            "md5": "1fe0ed139448339aa95c856de3282ba4",
            "content_type": "text/plain",
            "annotations": {**annotations, "rddcFileId": file_ids[0]},
        },
        {
            "key": f"{PREFIX}docs/dictionary.csv",
            "size": 8,
            "md5": "e5ebd4c02cefbe7955977c67ada242b7",
            "content_type": "text/csv",
            "annotations": {**annotations, "rddcFileId": file_ids[1], "recordCount": 1},
        },
    ]
    receipt = _receipt(s3)
    assert receipt["run_context"] == context and receipt["issues"] == []
    assert [(r["relativePath"], r["status"], r["observedSize"]) for r in receipt["rows"]] == [
        ("README.md", None, 10),
        ("docs/dictionary.csv", None, 8),
    ]


def test_an_encoded_key_falls_back_to_the_decoded_one(aws):
    s3 = aws
    s3.objects[("provider-a", "source-a/b 01/_sidecar.json")] = s3.objects.pop(
        ("provider-a", SIDECAR)
    )
    context = _run("source-a/b+01/_sidecar.json")
    assert (context["sidecar_key"], context["prefix"]) == (
        "source-a/b 01/_sidecar.json",
        "source-a/b 01/",
    )


@pytest.mark.parametrize(
    "key, bucket, message",
    [
        (SIDECAR, "unknown", "no Synapse project"),
        ("_sidecar.json", "provider-a", "inside a folder"),
        (f"{PREFIX}other.json", "provider-a", "inside a folder"),
    ],
)
def test_an_event_of_no_configured_sidecar_fails_its_run(aws, key, bucket, message):
    with pytest.raises(prepare.InvalidSidecarError, match=message):
        _run(key, bucket)


@pytest.mark.parametrize(
    "change, issue",
    [
        (
            lambda s: s.update(sourceId="source-b"),
            "`sourceId` `source-b` is not the bucket's `source-a`",
        ),
        (lambda s: s.update(contributorId="x"), "`contributorId` `x` is not the bucket's"),
        (lambda s: s.update(url="s3://provider-a/elsewhere/"), "is not the sidecar's folder"),
        (lambda s: s.update(interaction="withdraw"), "`interaction` `withdraw` is not supported"),
        (lambda s: s.update(batchId="b:01"), "cannot name a Synapse folder"),
        (lambda s: s.pop("conformsTo"), "schema.invalid"),
        (lambda s: s["distribution"][0].update(contentUrl="a:b.md"), "cannot name a Synapse file"),
    ],
)
def test_a_sidecar_with_an_issue_rejects_its_batch(aws, change, issue):
    s3 = aws
    _edit_sidecar(s3, change)
    context = _run()
    assert context["rejected"] and context["batch_id"] is None
    assert s3.json(RESULTS, "runs/run-1/items.json") == []
    rows = _receipt(s3)["rows"]
    assert rows[0]["relativePath"] == "_sidecar.json" and rows[0]["status"] == "ERROR"
    assert issue in rows[0]["message"]
    # No file is registered
    assert all(row["status"] for row in rows)


def test_a_batch_outside_its_folder_is_rejected(aws):
    s3 = aws
    s3.objects = {(b, k.replace("/b01/", "/b02/")): v for (b, k), v in s3.objects.items()}
    _edit_sidecar(
        s3, lambda s: s.update(url="s3://provider-a/source-a/b02/"), "source-a/b02/_sidecar.json"
    )
    assert _run("source-a/b02/_sidecar.json")["rejected"]
    assert "not its batch's folder `s3://provider-a/source-a/b01/`" in _receipt(s3)["issues"][0]


def test_a_sidecar_that_is_not_json_is_rejected(aws):
    s3 = aws
    s3.objects[("provider-a", SIDECAR)] = b"not json"
    assert _run()["rejected"]
    assert "syntax.json" in _receipt(s3)["issues"][-1]


def test_another_sidecar_below_the_folder_rejects_the_batch(aws):
    s3 = aws
    s3.objects[("provider-a", f"{PREFIX}docs/_sidecar.json")] = b"{}"
    assert _run()["rejected"]
    assert _receipt(s3)["issues"] == [
        "another _sidecar.json is in this folder or below it: `docs/_sidecar.json`"
    ]


def test_each_file_that_differs_from_the_sidecar_is_a_finding_not_a_rejection(aws):
    s3 = aws
    s3.objects[("provider-a", f"{PREFIX}extra.txt")] = b"x"
    del s3.objects[("provider-a", f"{PREFIX}README.md")]
    s3.objects[("provider-a", f"{PREFIX}docs/dictionary.csv")] = b"a,b\n"
    assert not _run()["rejected"]
    assert s3.json(RESULTS, "runs/run-1/items.json") == []
    assert [(r["relativePath"], r["status"], r["message"]) for r in _receipt(s3)["rows"]] == [
        ("README.md", "MISSING", "not in S3"),
        ("docs/dictionary.csv", "SIZE_MISMATCH", "S3 has 4 bytes, the sidecar 8 B"),
        ("extra.txt", "UNEXPECTED", "not in the sidecar"),
    ]


def test_another_runs_claim_makes_a_run_busy_and_is_never_taken_over(aws):
    s3 = aws
    claim = (RESULTS, f"locks/provider-a/{PREFIX}lock.json")
    other = {"execution_arn": RUN.replace("run-1", "run-0")}
    s3.objects[claim] = json.dumps(other).encode()
    assert _run()["busy"]
    assert (RESULTS, "runs/run-1/receipt.json") not in s3.objects
    assert s3.json(*claim) == other


def test_a_run_claims_its_batch_and_its_retried_invocation_goes_on(aws):
    s3 = aws
    assert not _run()["busy"]
    assert s3.json(RESULTS, f"locks/provider-a/{PREFIX}lock.json") == {"execution_arn": RUN}
    assert not _run()["busy"]


@pytest.mark.parametrize(
    "body, most, issue",
    [
        (b"[" * 100_000, prepare.MAX_SIDECAR_BYTES, "syntax.json"),
        (b"{}" + b" " * 100, 64, "more than the 64 B Prepare checks"),
    ],
    ids=["nested too deep", "too large"],
)
def test_a_sidecar_too_deep_or_too_large_to_parse_rejects_its_batch(
    aws, monkeypatch, body, most, issue
):
    s3 = aws
    monkeypatch.setattr(prepare, "MAX_SIDECAR_BYTES", most)
    s3.objects[("provider-a", SIDECAR)] = body
    assert _run()["rejected"]
    (sidecar_row,) = [r for r in _receipt(s3)["rows"] if r["relativePath"] == "_sidecar.json"]
    assert issue in sidecar_row["message"]


def test_a_files_sets_extensions_and_typed_fields_are_its_annotations():
    item = {
        "@id": "urn:uuid:1",
        "additionalType": "rddc:TabularFile",
        "contentUrl": "a.csv",
        "md5": "0" * 32,
        "recordCount": 3,
        "diagnosisCodeSystems": ["ICD-10"],
        "about": [{"@id": "a node"}],
        "subjectIds": ["P1"],
        "additionalProperty": [
            {"propertyID": "ext:ta2:cohort", "value": "A"},
            {"propertyID": "ext:ta2:cohort", "value": "B"},
        ],
    }
    inspected = {
        "modality": "clinical_tabular",
        "sensitivity": {"containsDates": True},
        "fileSets": [
            {"@id": "set-1", "conformsTo": ["https://example.org/b"]},
            {"@id": "set-2", "conformsTo": ["https://example.org/a", "https://example.org/b"]},
        ],
    }
    assert prepare.annotations(item, inspected) == {
        "modality": "clinical_tabular",
        "rddcFileId": "urn:uuid:1",
        "rddcClass": "TabularFile",
        "containsDates": True,
        "fileSetId": ["set-1", "set-2"],
        "conformsTo": ["https://example.org/a", "https://example.org/b"],
        "recordCount": 3,
        "diagnosisCodeSystems": ["ICD-10"],
        "ext.ta2.cohort": ["A", "B"],
    }


def _stand_in(tmp_path, script):
    validator = tmp_path / "rddc-sidecar"
    validator.write_text(f"#!/bin/sh\n{script}\n")
    validator.chmod(0o755)
    return validator


def test_the_validator_gets_the_sidecar_on_stdin_and_no_environment(monkeypatch, tmp_path):
    script = f"env > {tmp_path}/env; cat > {tmp_path}/stdin; echo '{{\"findings\": []}}'"
    monkeypatch.setattr(prepare, "VALIDATOR", _stand_in(tmp_path, script))
    assert prepare.validator_errors(b"{}") == []
    assert (tmp_path / "stdin").read_bytes() == b"{}"
    assert "AWS_" not in (tmp_path / "env").read_text()


def test_a_failed_validator_fails_the_run(monkeypatch, tmp_path):
    monkeypatch.setattr(prepare, "VALIDATOR", _stand_in(tmp_path, "echo broken >&2; exit 2"))
    with pytest.raises(RuntimeError, match="exited 2: broken"):
        prepare.validator_errors(b"{}")
