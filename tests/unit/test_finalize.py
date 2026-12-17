import json

import pytest

import finalize
from tests.unit.fakes import FakeS3

RESULTS = "rapid-test-sync-results-111111111111"
RUN = "arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:run-1"
LOCK = (RESULTS, "locks/provider-a/source-a/b01/lock.json")
CONTEXT = {
    "run_id": "run-1",
    "execution_arn": RUN,
    "bucket": "provider-a",
    "prefix": "source-a/b01/",
    "receipt_key": "runs/run-1/receipt.json",
    "rejected": False,
}


@pytest.fixture
def s3(monkeypatch):
    s3 = FakeS3({LOCK: json.dumps({"execution_arn": RUN}).encode()})
    monkeypatch.setattr(finalize, "s3", s3)
    return s3


def _receipt(s3, *statuses):
    rows = [{"relativePath": f"f{i}", "status": s} for i, s in enumerate(statuses)]
    s3.objects[(RESULTS, "runs/run-1/receipt.json")] = json.dumps({"rows": rows}).encode()


@pytest.mark.parametrize(
    "statuses, rejected, failed, outcome",
    [
        ((None, "REGISTERED"), False, False, "SUCCEEDED"),
        ((None, "UNEXPECTED"), False, False, "SUCCEEDED_WITH_FINDINGS"),
        # A rejected batch's rows are all ERROR: its outcome is a finding, not a failure
        (("ERROR", "ERROR"), True, False, "SUCCEEDED_WITH_FINDINGS"),
        ((None, "ERROR"), False, False, "FAILED"),
        ((None,), False, True, "FAILED"),
    ],
)
def test_the_outcome_follows_the_rows_and_any_failed_step(s3, statuses, rejected, failed, outcome):
    _receipt(s3, *statuses)
    event = {**CONTEXT, "rejected": rejected, **({"error": {"Error": "X"}} if failed else {})}
    assert finalize.handler(event, None) == {"outcome": outcome}
    assert LOCK not in s3.objects


def test_another_runs_lock_is_left_and_the_lock_is_released_even_on_an_error(s3):
    s3.objects[LOCK] = json.dumps({"execution_arn": "another run"}).encode()
    _receipt(s3, None)
    finalize.handler(CONTEXT, None)
    assert LOCK in s3.objects
    s3.objects[LOCK] = json.dumps({"execution_arn": RUN}).encode()
    del s3.objects[(RESULTS, "runs/run-1/receipt.json")]
    with pytest.raises(FakeS3.exceptions.NoSuchKey):
        finalize.handler(CONTEXT, None)
    assert LOCK not in s3.objects
