import io
import json

import pytest
import finalize

RECEIPT = "runs/run-1/receipt.json"


class FakeS3:
    """The results bucket: key → bytes."""

    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        assert Bucket == "results"
        return {"Body": io.BytesIO(self.objects[Key])}


def _state(**changes):
    """The execution's state when Finalize runs: the run context, and error if one was caught."""
    return {
        "runId": "run-1",
        "receiptKey": RECEIPT,
        "rejected": False,
        **changes,
    }


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3({})
    monkeypatch.setattr(finalize, "s3", fake)
    return fake


def _receipt(s3, *statuses):
    s3.objects[RECEIPT] = json.dumps({"rows": [{"status": s} for s in statuses]}).encode()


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


def test_returns_the_outcome(s3):
    _receipt(s3, None, "MISSING")
    assert finalize.handler(_state(), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


def test_a_caught_error_fails_the_run(s3):
    _receipt(s3, None)
    error = {"Error": "IndexingError", "Cause": "{}"}
    assert finalize.handler(_state(error=error), None) == {"outcome": "FAILED"}


def test_a_rejected_batch_succeeds_with_findings(s3):
    _receipt(s3, "ERROR", "ERROR")
    assert finalize.handler(_state(rejected=True), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}
