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
    "results_prefix": "runs/run-1/map",
    "rejected": False,
}
MAP = "runs/run-1/map/a1b2"


@pytest.fixture
def s3(monkeypatch):
    s3 = FakeS3({LOCK: json.dumps({"execution_arn": RUN}).encode()})
    monkeypatch.setattr(finalize, "s3", s3)
    return s3


def _receipt(s3, *statuses):
    rows = [{"relativePath": f"f{i}", "status": s} for i, s in enumerate(statuses)]
    s3.objects[(RESULTS, "runs/run-1/receipt.json")] = json.dumps({"rows": rows}).encode()


def _put(s3, key, value):
    s3.objects[(RESULTS, key)] = json.dumps(value).encode()


def _map_results(s3, succeeded=(), failed=()):
    """The Map Run's result files, as Step Functions' ResultWriter lays them out."""
    files = {}
    for status, batches in (("SUCCEEDED", succeeded), ("FAILED", failed)):
        records = [
            {
                "Input": json.dumps({"Items": [{"key": r["key"]} for r in batch]}),
                **({"Output": json.dumps({"results": batch})} if status == "SUCCEEDED" else {}),
                **({"Error": "Lambda.Timeout", "Cause": "a path"} if status == "FAILED" else {}),
            }
            for batch in batches
        ]
        _put(s3, f"{MAP}/{status}_0.json", records)
        files[status] = [{"Key": f"{MAP}/{status}_0.json"}]
    _put(s3, f"{MAP}/manifest.json", {"ResultFiles": files})


def test_each_file_to_register_gets_its_result_and_one_without_is_not_processed(s3):
    _receipt(s3, None, None, None, "UNEXPECTED")
    registered = {
        "key": "source-a/b01/f0",
        "status": "REGISTERED",
        "message": "created",
        "entityId": "syn9.1",
    }
    _map_results(s3, succeeded=[[registered]], failed=[[{"key": "source-a/b01/f1"}]])
    rows = finalize.report_rows(CONTEXT)
    assert [
        (r["relativePath"], r["status"], r.get("message"), r.get("entityId")) for r in rows
    ] == [
        ("f0", "REGISTERED", "created", "syn9.1"),
        # The batch's Cause stays in the log
        ("f1", "ERROR", "indexing failed (Lambda.Timeout)", None),
        ("f2", "ERROR", "not processed", None),
        ("f3", "UNEXPECTED", None, None),
    ]
    assert finalize.handler(CONTEXT, None) == {"outcome": "FAILED"}


@pytest.mark.parametrize(
    "statuses, rejected, failed, outcome",
    [
        (("REGISTERED", "REGISTERED"), False, False, "SUCCEEDED"),
        (("REGISTERED", "UNEXPECTED"), False, False, "SUCCEEDED_WITH_FINDINGS"),
        # A rejected batch's rows are all ERROR: its outcome is a finding, not a failure
        (("ERROR", "ERROR"), True, False, "SUCCEEDED_WITH_FINDINGS"),
        (("REGISTERED", "ERROR"), False, False, "FAILED"),
        (("REGISTERED",), False, True, "FAILED"),
    ],
)
def test_the_outcome_follows_the_rows_and_any_failed_step(s3, statuses, rejected, failed, outcome):
    _receipt(s3, *statuses)
    event = {**CONTEXT, "rejected": rejected, **({"error": {"Error": "X"}} if failed else {})}
    assert finalize.handler(event, None) == {"outcome": outcome}
    assert LOCK not in s3.objects


def test_another_runs_lock_is_left_and_the_lock_is_released_even_on_an_error(s3):
    s3.objects[LOCK] = json.dumps({"execution_arn": "another run"}).encode()
    _receipt(s3, "UNEXPECTED")
    finalize.handler(CONTEXT, None)
    assert LOCK in s3.objects
    s3.objects[LOCK] = json.dumps({"execution_arn": RUN}).encode()
    del s3.objects[(RESULTS, "runs/run-1/receipt.json")]
    with pytest.raises(FakeS3.exceptions.NoSuchKey):
        finalize.handler(CONTEXT, None)
    assert LOCK not in s3.objects
