import json
from types import SimpleNamespace

import pytest

import finalize
from tests.unit.fakes import FakeS3

RESULTS = "rapid-test-sync-results-111111111111"
RUN = "arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:run-1"
TRACE = "0af7651916cd43dd8448eb211c80319c"
LOCK = (RESULTS, "locks/provider-a/source-a/b01/lock.json")
CONTEXT = {
    "run_id": "run-1",
    "execution_arn": RUN,
    "start_time": "2026-12-17T10:00:00.000Z",
    "traceparent": f"00-{TRACE}-b7ad6b7169203331-01",
    "bucket": "provider-a",
    "prefix": "source-a/b01/",
    "sidecar_key": "source-a/b01/_sidecar.json",
    "receipt_key": "runs/run-1/receipt.json",
    "results_prefix": "runs/run-1/map",
    "rejected": False,
    "batch_id": "b01",
    "pat_secret": "rapid-test-synapse-pat-3",
    "storage": {"report_folder_id": "syn5", "activity_id": None},
}
MAP = "runs/run-1/map/a1b2"


@pytest.fixture
def s3(monkeypatch):
    s3 = FakeS3({LOCK: json.dumps({"execution_arn": RUN}).encode()})
    monkeypatch.setattr(finalize, "s3", s3)
    return s3


class FakeSynapse:
    """The activities, by ID, each with the entities Synapse links to it."""

    def __init__(self):
        self.activities = {}

    async def rest_get_async(self, uri):
        activity_id = uri.removeprefix("/activity/").partition("/")[0]
        return {"results": self.activities[activity_id][:1]}

    async def rest_delete_async(self, uri):
        del self.activities[uri.removeprefix("/activity/")]


@pytest.fixture(autouse=True)
def syn(monkeypatch):
    """Synapse, and the report's RecordSet and message, which test_report.py covers."""
    fake = FakeSynapse()
    fake.published = []
    monkeypatch.setattr(finalize, "sign_in", lambda pat_secret: fake)

    def store_report(syn, run, rows):
        if run.get("report_fails"):
            raise RuntimeError("Synapse 503")
        fake.published.append(("report", [r["status"] for r in rows]))
        return SimpleNamespace(id="syn7", version_number=2)

    monkeypatch.setattr(finalize.report, "store_report", store_report)
    monkeypatch.setattr(
        finalize.report,
        "send_message",
        lambda syn, run, outcome, record_set_id: fake.published.append((outcome, record_set_id)),
    )
    return fake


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
    rows, failed_batches = finalize.report_rows(CONTEXT)
    assert failed_batches == ["Lambda.Timeout: a path"]
    assert [
        (r["relativePath"], r["status"], r.get("message"), r.get("entityId")) for r in rows
    ] == [
        ("f0", "REGISTERED", "created", "syn9.1"),
        # The batch's Cause stays in the log
        ("f1", "ERROR", "indexing failed (Lambda.Timeout)", None),
        ("f2", "ERROR", "not processed", None),
        ("f3", "UNEXPECTED", None, None),
    ]
    assert finalize.handler(CONTEXT, None) == {
        "outcome": "FAILED",
        "cause": "1 Map batches failed: Lambda.Timeout: a path; 2 files ERROR: indexing failed"
        " (Lambda.Timeout); not processed",
    }


@pytest.mark.parametrize("linked, kept", [([{"id": "syn9"}], True), ([], False)])
def test_the_runs_activity_is_deleted_when_no_file_is_linked_to_it(s3, syn, linked, kept):
    syn.activities["act-1"] = linked
    _receipt(s3, "UNEXPECTED")
    finalize.handler(
        {**CONTEXT, "storage": {"report_folder_id": "syn5", "activity_id": "act-1"}}, None
    )
    assert ("act-1" in syn.activities) == kept


def test_the_report_is_published_messaged_and_kept_in_outcome_json(s3, syn):
    _receipt(s3, "UNEXPECTED")
    assert finalize.handler(CONTEXT, None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}
    assert syn.published == [("report", ["UNEXPECTED"]), ("SUCCEEDED_WITH_FINDINGS", "syn7")]
    assert s3.json(RESULTS, "runs/run-1/outcome.json") == {
        "run_id": "run-1",
        "bucket": "provider-a",
        "prefix": "source-a/b01/",
        "sidecar_key": "source-a/b01/_sidecar.json",
        "batch_id": "b01",
        "rejected": False,
        "outcome": "SUCCEEDED_WITH_FINDINGS",
        "cause": None,
        "uploader": "NOT_CHECKED",
        "submitted_by": None,
        "activity_id": None,
        "trace_id": TRACE,
        "published": {"record_set_id": "syn7", "record_set_version": 2},
        "rows": [{"relativePath": "f0", "status": "UNEXPECTED"}],
    }


@pytest.mark.parametrize(
    "event",
    [{**CONTEXT, "report_fails": True}, {k: v for k, v in CONTEXT.items() if k != "storage"}],
)
def test_a_run_whose_report_cannot_be_published_fails_and_still_releases_the_lock(s3, event):
    _receipt(s3, "REGISTERED")
    result = finalize.handler(event, None)
    assert result["outcome"] == "FAILED"
    assert result["cause"].startswith("report not published: ")
    assert s3.json(RESULTS, "runs/run-1/outcome.json")["published"] is None
    assert LOCK not in s3.objects


def test_an_unknown_uploader_is_a_finding_on_the_sidecars_row(s3):
    _receipt(s3, "REGISTERED")
    event = {**CONTEXT, "uploader": {"submitted_by": None, "recorded": False}}
    assert finalize.report_rows(event)[0][0] == {
        "relativePath": "_sidecar.json",
        "status": "UPLOADER_UNKNOWN",
        "message": "CloudTrail names no Synapse user as the uploader of the sidecar",
    }
    assert finalize.handler(event, None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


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
    assert finalize.handler(event, None)["outcome"] == outcome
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


def test_a_caught_errors_message_and_each_failed_files_error_are_the_cause(s3):
    _receipt(s3, None)
    failed = {"key": "source-a/b01/f0", "status": "ERROR", "message": "m"}
    _map_results(s3, succeeded=[[{**failed, "error": "RuntimeError: Synapse 503"}]])
    cause = json.dumps({"errorMessage": "Synapse 503", "errorType": "SynapseHTTPError"})
    event = {**CONTEXT, "error": {"Error": "SynapseHTTPError", "Cause": cause}}
    assert finalize.handler(event, None)["cause"] == (
        "SynapseHTTPError: Synapse 503; 1 files ERROR: m; RuntimeError: Synapse 503"
    )
    assert s3.json(RESULTS, "runs/run-1/outcome.json")["rows"][0]["error"] == (
        "RuntimeError: Synapse 503"
    )


@pytest.mark.parametrize(
    "uploader, decided",
    [
        (None, "NOT_CHECKED"),
        ({"submitted_by": "7000001", "recorded": True}, "SYNAPSE_STS"),
        ({"submitted_by": None, "recorded": True}, "OTHER_CREDENTIALS"),
        ({"submitted_by": None, "recorded": False}, "NO_RECORD"),
    ],
)
def test_the_run_finalized_line_has_the_runs_metrics_and_how_its_uploader_was_decided(
    s3, capsys, uploader, decided
):
    _receipt(s3, "UNEXPECTED", "MISSING", "MISSING")
    event = {**CONTEXT, **({"uploader": uploader} if uploader else {})}
    finalize.handler(event, None)
    line = json.loads(capsys.readouterr().out)
    emf = line.pop("_aws")
    assert [
        (m["Dimensions"], [n["Name"] for n in m["Metrics"]]) for m in emf["CloudWatchMetrics"]
    ] == [
        ([["Outcome"]], ["Runs"]),
        ([[]], ["Files", "DurationSeconds", "BatchesFailed", "UNEXPECTED", "MISSING"]),
    ]
    assert {m["Namespace"] for m in emf["CloudWatchMetrics"]} == {"rapid-test/intake"}
    assert line.pop("DurationSeconds") > 0
    unknown = uploader and not uploader["submitted_by"]
    assert line == {
        "event": "run_finalized",
        "run_id": "run-1",
        "bucket": "provider-a",
        "prefix": "source-a/b01/",
        "batch_id": "b01",
        "rejected": False,
        "uploader": decided,
        # The sidecar's own row is no file
        "sidecar_status": "UPLOADER_UNKNOWN" if unknown else None,
        "Outcome": "SUCCEEDED_WITH_FINDINGS",
        "Runs": 1,
        "Files": 3,
        "BatchesFailed": 0,
        "UNEXPECTED": 1,
        "MISSING": 2,
    }
