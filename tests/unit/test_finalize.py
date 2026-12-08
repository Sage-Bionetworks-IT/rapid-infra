import io
import json

import pytest
from botocore.exceptions import ClientError

import finalize

ARN = "arn:aws:states:us-east-1:111111111111:execution:sync:run-1"
OTHER = "arn:aws:states:us-east-1:111111111111:execution:sync:run-2"
LOCK = "locks/provider-a/src-01/fx-01/lock.json"
RECEIPT = "runs/run-1/receipt.json"
MAP = "runs/run-1/map"


class FakeS3:
    """The results bucket: key → bytes."""

    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        assert Bucket == "results"
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key):
        assert Bucket == "results"
        del self.objects[Key]

    def list_objects_v2(self, Bucket, Prefix):
        assert Bucket == "results"
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys]} if keys else {}


def _state(**changes):
    """The execution's state when Finalize runs: the run context, and error if one was caught."""
    return {
        "runId": "run-1",
        "executionArn": ARN,
        "bucket": "provider-a",
        "prefix": "src-01/fx-01/",
        "receiptKey": RECEIPT,
        "mapResultsPrefix": MAP,
        "rejected": False,
        **changes,
    }


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3({LOCK: json.dumps({"executionArn": ARN}).encode()})
    monkeypatch.setattr(finalize, "s3", fake)
    return fake


def _receipt(s3, *statuses):
    """The receipt's rows: the i-th is file f<i>, with that status."""
    rows = [{"relativePath": f"f{i}", "status": s} for i, s in enumerate(statuses)]
    s3.objects[RECEIPT] = json.dumps({"rows": rows}).encode()


def _registered(path, message="created"):
    return {
        "relativePath": path,
        "status": "REGISTERED",
        "message": message,
        "fileHandleId": "7",
        "entityId": "syn9.1",
    }


def _succeeded(*results):
    """A Map child record (ResultWriter, Transformation NONE): a batch the sync Lambda ran."""
    return {"Status": "SUCCEEDED", "Input": "{}", "Output": json.dumps({"results": list(results)})}


def _failed(*paths, error="States.Timeout", cause="Task timed out"):
    """A Map child record of a batch that failed: Input, Error and Cause, no Output."""
    items = [{"relativePath": path, "key": f"src-01/fx-01/{path}"} for path in paths]
    return {
        "Status": "FAILED",
        "Input": json.dumps({"Items": items, "BatchInput": {}}),
        "Error": error,
        "Cause": cause,
    }


def _map_run(s3, **records):
    """A Map Run's ResultWriter files under MAP/<uuid>/: records by SUCCEEDED, FAILED, PENDING."""
    run = f"{MAP}/0b9c5f27-090b-3ac6-9beb-243cd77144a7"
    result_files = {"SUCCEEDED": [], "FAILED": [], "PENDING": []}
    for status, batches in records.items():
        key = f"{run}/{status}_0.json"
        s3.objects[key] = json.dumps(batches).encode()
        result_files[status].append({"Key": key, "Size": len(s3.objects[key])})
    manifest = {"DestinationBucket": "results", "MapRunArn": "arn", "ResultFiles": result_files}
    s3.objects[f"{run}/manifest.json"] = json.dumps(manifest).encode()


@pytest.mark.parametrize(
    "statuses, rejected, failed, outcome",
    [
        ([None, None], False, False, "SUCCEEDED"),
        (["REGISTERED"], False, False, "SUCCEEDED"),
        ([], False, False, "SUCCEEDED"),
        ([None, "MISSING"], False, False, "SUCCEEDED_WITH_FINDINGS"),
        (["METADATA_MISSING", None], False, False, "SUCCEEDED_WITH_FINDINGS"),
        (["UNEXPECTED"], False, False, "SUCCEEDED_WITH_FINDINGS"),
        # A rejection's ERROR rows are findings, not failures
        (["ERROR", "ERROR", "SIZE_MISMATCH"], True, False, "SUCCEEDED_WITH_FINDINGS"),
        (["ERROR"], True, False, "SUCCEEDED_WITH_FINDINGS"),
        (["REGISTERED", "ERROR"], False, False, "FAILED"),
        ([None], False, True, "FAILED"),
        (["ERROR"], True, True, "FAILED"),
    ],
)
def test_outcome(statuses, rejected, failed, outcome):
    rows = [{"status": s} for s in statuses]
    assert finalize.outcome(rows, rejected=rejected, failed=failed) == outcome


def test_returns_the_outcome_and_releases_its_own_lock(s3):
    _receipt(s3, None, "MISSING")
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    assert finalize.handler(_state(), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}
    assert LOCK not in s3.objects


def test_every_file_registered_succeeds(s3):
    _receipt(s3, None, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0")), _succeeded(_registered("f1"))])
    assert finalize.handler(_state(), None) == {"outcome": "SUCCEEDED"}


def test_rows_get_their_files_results(s3):
    _receipt(s3, None, "MISSING", None)
    error = {
        "relativePath": "f2",
        "status": "ERROR",
        "message": "indexing failed (RuntimeError)",
        "fileHandleId": None,
        "entityId": None,
    }
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0", "unchanged"), error)])

    rows = finalize.report_rows(_state())

    assert rows == [
        _registered("f0", "unchanged"),
        {"relativePath": "f1", "status": "MISSING"},
        error,
    ]
    assert finalize.outcome(rows, rejected=False, failed=False) == "FAILED"


def test_a_failed_batchs_files_are_errors(s3):
    _receipt(s3, None, None, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))], FAILED=[_failed("f1", "f2")])
    assert finalize.report_rows(_state())[1:] == [
        {"relativePath": path, "status": "ERROR", "message": "indexing failed (States.Timeout)"}
        for path in ("f1", "f2")
    ]


def test_a_failed_batchs_cause_is_logged_not_reported(s3, caplog):
    _receipt(s3, None)
    cause = '{"errorMessage": "s3://provider-a/src-01/fx-01/f0 at /var/task/indexer.py"}'
    _map_run(s3, FAILED=[_failed("f0", error="Sandbox.Timedout", cause=cause)])

    (row,) = finalize.report_rows(_state())

    assert row["message"] == "indexing failed (Sandbox.Timedout)"
    assert "errorMessage" in caplog.text


def test_files_without_a_result_were_not_processed(s3):
    # f1's batch never started (PENDING): the Map Run failed first
    _receipt(s3, None, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))], PENDING=[{"Input": "{}"}])
    assert finalize.report_rows(_state())[1] == {
        "relativePath": "f1",
        "status": "ERROR",
        "message": "not processed",
    }


def test_no_manifest_is_fine(s3):
    # A failed Map Run may write no manifest, and a step before the Map may have failed
    _receipt(s3, None, "UNEXPECTED")
    assert finalize.report_rows(_state()) == [
        {"relativePath": "f0", "status": "ERROR", "message": "not processed"},
        {"relativePath": "f1", "status": "UNEXPECTED"},
    ]
    error = {"Error": "States.ExceedToleratedFailureThreshold", "Cause": "{}"}
    assert finalize.handler(_state(error=error), None) == {"outcome": "FAILED"}


def test_a_caught_error_fails_the_run(s3):
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    error = {"Error": "IndexingError", "Cause": "{}"}
    assert finalize.handler(_state(error=error), None) == {"outcome": "FAILED"}
    assert LOCK not in s3.objects


def test_a_rejected_batch_succeeds_with_findings(s3):
    _receipt(s3, "ERROR", "ERROR")
    assert finalize.handler(_state(rejected=True), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


def test_leaves_a_lock_that_names_another_execution(s3):
    # Another run took the lock over after it saw this execution as not running
    s3.objects[LOCK] = json.dumps({"executionArn": OTHER}).encode()
    _receipt(s3, "REGISTERED")
    finalize.handler(_state(), None)
    assert json.loads(s3.objects[LOCK])["executionArn"] == OTHER


def test_no_lock_is_fine(s3):
    del s3.objects[LOCK]
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    assert finalize.handler(_state(), None) == {"outcome": "SUCCEEDED"}


def test_the_lock_is_released_even_if_the_receipt_cannot_be_read(s3):
    with pytest.raises(ClientError):
        finalize.handler(_state(), None)
    assert LOCK not in s3.objects


SIDECAR_ROW = {
    "batchId": "fx-01",
    "relativePath": "_sidecar.json",
    "status": None,
    "missingMetadata": [],
    "message": None,
}


def _receipt_with_sidecar(s3, *rows):
    """A receipt with these rows, and the sidecar's row as Prepare saves it."""
    s3.objects[RECEIPT] = json.dumps({"rows": list(rows), "sidecarRow": SIDECAR_ROW}).encode()


def test_no_submitter_puts_the_sidecars_row_first_with_a_warning(s3):
    _receipt_with_sidecar(s3, {"relativePath": "f0", "status": None})
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    state = _state(submitter={"submittedBy": None})

    rows = finalize.report_rows(state)

    assert rows[0] == {
        **SIDECAR_ROW,
        "status": "METADATA_MISSING",
        "missingMetadata": ["submittedBy"],
        "message": finalize.NO_SUBMITTER,
    }
    assert rows[1:] == [_registered("f0")]
    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


@pytest.mark.parametrize(
    "changes",
    [{"submitter": {"submittedBy": "7000001"}}, {"rejected": True}],
    ids=["known", "rejected: not waited for"],
)
def test_no_sidecar_row_unless_the_wait_found_no_submitter(s3, changes):
    _receipt_with_sidecar(s3, {"relativePath": "f0", "status": "REGISTERED"})
    assert [row["relativePath"] for row in finalize.report_rows(_state(**changes))] == ["f0"]
