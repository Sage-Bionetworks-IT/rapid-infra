import io
import json
from datetime import datetime

import pytest
from botocore.exceptions import ClientError

import finalize
import receipt
import report
from src.config_schema import check

ARN = "arn:aws:states:us-east-1:111111111111:execution:sync:run-1"
OTHER = "arn:aws:states:us-east-1:111111111111:execution:sync:run-2"
LOCK = "locks/provider-a/src-01/fx-01/lock.json"
RECEIPT = "runs/run-1/receipt.json"
MAP = "runs/run-1/map"
STARTED = "2026-12-09T12:00:00.000Z"
OUTCOME = "runs/run-1/outcome.json"
# What report.publish returns
IDS = {
    "recordSetId": "syn20",
    "recordSetVersion": 3,
    "filesTaskId": 12,
    "fileViewId": "syn21",
}


class FakeS3:
    """The results bucket: key → bytes."""

    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        assert Bucket == "results"
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType):
        assert (Bucket, ContentType) == ("results", "application/json")
        self.objects[Key] = Body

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
        "startTime": STARTED,
        "bucket": "provider-a",
        "prefix": "src-01/fx-01/",
        "sidecarKey": "src-01/fx-01/_sidecar.json",
        "receiptKey": RECEIPT,
        "mapResultsPrefix": MAP,
        "sourceId": "src-01",
        "batchId": "fx-01",
        "patSecretArn": "arn:secret:1234567",
        "rejected": False,
        **changes,
    }


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3({LOCK: json.dumps({"executionArn": ARN}).encode()})
    monkeypatch.setattr(finalize, "s3", fake)
    return fake


@pytest.fixture(autouse=True)
def published(monkeypatch):
    """
    report.py's Synapse calls, faked (test_report.py tests them): what each was called with.
    orphaned: the ORPHANED rows to find; error: what publish() raises.
    """
    calls = {"logins": [], "folders": [], "published": [], "orphaned": [], "error": None}
    finalize._clients.clear()

    def fake_synapse(secret_arn):
        calls["logins"].append(secret_arn)
        finalize._clients[secret_arn] = "syn"
        return "syn"

    def fake_batch_folder(syn, project_id, prefix):
        calls["folders"].append((project_id, prefix))
        return "syn7"

    def fake_orphaned_rows(syn, run, folder_id, rows):
        assert folder_id == "syn7"
        return calls["orphaned"]

    def fake_publish(syn, run, rows, folder_id, outcome):
        assert folder_id == "syn7"
        if calls["error"]:
            raise calls["error"]
        calls["published"].append((syn, run, [dict(row) for row in rows], outcome))
        return IDS

    monkeypatch.setattr(finalize, "_synapse", fake_synapse)
    monkeypatch.setattr(finalize.report, "batch_folder", fake_batch_folder)
    monkeypatch.setattr(finalize.report, "orphaned_rows", fake_orphaned_rows)
    monkeypatch.setattr(finalize.report, "publish", fake_publish)
    yield calls
    finalize._clients.clear()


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


def test_a_file_that_fails_the_metadata_schema_is_a_finding(s3):
    _receipt(s3, None, None)
    failed = {
        "relativePath": "f1",
        "status": "METADATA_MISSING",
        "missingMetadata": ["recordCount"],
        "message": "metadata schema: $: 'recordCount' is a required property",
        "fileHandleId": None,
        "entityId": None,
    }
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"), failed)])
    assert finalize.report_rows(_state())[0] == [_registered("f0"), failed]
    assert finalize.handler(_state(), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


def test_returns_the_outcome_and_releases_its_own_lock(s3):
    _receipt(s3, None, "MISSING")
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    assert finalize.handler(_state(), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}
    assert LOCK not in s3.objects


def test_the_run_finalized_line_carries_the_runs_metrics(s3, capsys, monkeypatch):
    _receipt(s3, None, None, "MISSING")
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"), _registered("f1"))])
    started = datetime.fromisoformat(STARTED).timestamp()
    monkeypatch.setattr(finalize.time, "time", lambda: started + 90.5)

    finalize.handler(_state(), None)

    # The whole line is the JSON object: CloudWatch reads no metric from a prefixed one
    assert json.loads(capsys.readouterr().out) == {
        "_aws": {
            "Timestamp": int((started + 90.5) * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "rapid/Intake",
                    "Dimensions": [["Environment", "Outcome"]],
                    "Metrics": [{"Name": "Runs", "Unit": "Count"}],
                },
                {
                    "Namespace": "rapid/Intake",
                    "Dimensions": [["Environment"]],
                    "Metrics": [
                        {"Name": "Files", "Unit": "Count"},
                        {"Name": "DurationSeconds", "Unit": "Seconds"},
                        {"Name": "BatchesFailed", "Unit": "Count"},
                        {"Name": "REGISTERED", "Unit": "Count"},
                        {"Name": "MISSING", "Unit": "Count"},
                    ],
                },
            ],
        },
        "event": "run_finalized",
        "runId": "run-1",
        # The run explorer's list of runs
        "bucket": "provider-a",
        "prefix": "src-01/fx-01/",
        "batchId": "fx-01",
        "rejected": False,
        "submitter": "NOT_CHECKED",
        # The sidecar has no row
        "sidecarStatus": None,
        "Environment": "dev",
        "Outcome": "SUCCEEDED_WITH_FINDINGS",
        "Runs": 1,
        "Files": 3,
        "DurationSeconds": 90.5,
        "BatchesFailed": 0,
        "REGISTERED": 2,
        "MISSING": 1,
    }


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

    rows = finalize.report_rows(_state())[0]

    assert rows == [
        _registered("f0", "unchanged"),
        {"relativePath": "f1", "status": "MISSING"},
        error,
    ]
    assert finalize.outcome(rows, rejected=False, failed=False) == "FAILED"


def test_a_failed_batchs_files_are_errors(s3):
    _receipt(s3, None, None, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))], FAILED=[_failed("f1", "f2")])
    assert finalize.report_rows(_state())[0][1:] == [
        {"relativePath": path, "status": "ERROR", "message": "indexing failed (States.Timeout)"}
        for path in ("f1", "f2")
    ]


def test_a_failed_batchs_cause_is_logged_not_reported(s3, caplog):
    _receipt(s3, None)
    cause = '{"errorMessage": "s3://provider-a/src-01/fx-01/f0 at /var/task/indexer.py"}'
    _map_run(s3, FAILED=[_failed("f0", error="Sandbox.Timedout", cause=cause)])

    (row,) = finalize.report_rows(_state())[0]

    assert row["message"] == "indexing failed (Sandbox.Timedout)"
    (line,) = [json.loads(m) for m in caplog.messages if '"batch_failed"' in m]
    # Which batch: its size and first file
    assert line == {
        "event": "batch_failed",
        "runId": "run-1",
        "error": "Sandbox.Timedout",
        "cause": cause,
        "files": 1,
        "firstKey": "src-01/fx-01/f0",
    }


def test_files_without_a_result_were_not_processed(s3):
    # f1's batch never started (PENDING): the Map Run failed first
    _receipt(s3, None, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))], PENDING=[{"Input": "{}"}])
    assert finalize.report_rows(_state())[0][1] == {
        "relativePath": "f1",
        "status": "ERROR",
        "message": "not processed",
    }


def test_no_manifest_is_fine(s3):
    # A failed Map Run may write none, and a step before the Map may have failed
    _receipt(s3, None, "UNEXPECTED")
    assert finalize.report_rows(_state())[0] == [
        {"relativePath": "f0", "status": "ERROR", "message": "not processed"},
        {"relativePath": "f1", "status": "UNEXPECTED"},
    ]
    error = {"Error": "States.ExceedToleratedFailureThreshold", "Cause": "{}"}
    assert finalize.handler(_state(error=error), None)["outcome"] == "FAILED"


def test_a_caught_error_fails_the_run(s3):
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    cause = json.dumps({"errorMessage": "Project syn1 has no 'intake-reports' folder"})
    error = {"Error": "IndexingError", "Cause": cause}
    assert finalize.handler(_state(error=error), None) == {
        "outcome": "FAILED",
        "cause": "IndexingError: Project syn1 has no 'intake-reports' folder",
    }
    assert LOCK not in s3.objects


def test_a_failed_runs_cause_says_which_batches_and_files_failed(s3, capsys):
    _receipt(s3, None, None, None, None)
    cause = json.dumps({"errorMessage": "404 JSON Schema not found", "errorType": "x"})
    file_error = {
        "relativePath": "f3",
        "status": "ERROR",
        "message": "indexing failed (ValueError)",
    }
    _map_run(
        s3,
        SUCCEEDED=[_succeeded(_registered("f0"), file_error)],
        FAILED=[_failed("f1", "f2", error="SynapseHTTPError", cause=cause)],
    )
    error = {"Error": "States.ExceedToleratedFailureThreshold", "Cause": "threshold exceeded"}

    assert finalize.handler(_state(error=error), None) == {
        "outcome": "FAILED",
        "cause": "States.ExceedToleratedFailureThreshold: threshold exceeded; "
        "1 batches failed: SynapseHTTPError: 404 JSON Schema not found; "
        "3 files ERROR: indexing failed (SynapseHTTPError); indexing failed (ValueError)",
    }
    # A failed batch's files read like a failed file's in the report: the line tells them apart
    assert json.loads(capsys.readouterr().out)["BatchesFailed"] == 1


def test_a_failed_files_error_is_in_its_outcome_row_and_the_cause_never_the_report(s3, published):
    files = [receipt.row(batchId="fx-01", relativePath=f"f{i}") for i in range(3)]
    s3.objects[RECEIPT] = json.dumps({"rows": files, "sidecarRow": SIDECAR_ROW}).encode()
    error = "ValueError: Synapse's syn5 at 'src-01/fx-01/f1' is not a file"

    def failed(path, text):
        return {
            "relativePath": path,
            "status": "ERROR",
            "message": "indexing failed (ValueError)",
            "fileHandleId": None,
            "entityId": None,
            "error": text,
        }

    _map_run(
        s3,
        SUCCEEDED=[_succeeded(_registered("f0"), failed("f1", error), failed("f2", "x" * 500))],
    )

    result = finalize.handler(_state(**PUBLISHED), None)

    record = json.loads(s3.objects[OUTCOME])
    check("RunOutcome", record)
    assert [row["error"] for row in record["rows"]] == [None, error, "x" * 500]
    # The Fail state's cause, so the failure email's: each error cut to 300 characters
    assert result["cause"] == (
        "2 files ERROR: indexing failed (ValueError); " + error + "; " + "x" * 300
    )
    # The report has the exception's type only: anyone who can view the project reads it
    ((_, _, reported, _),) = published["published"]
    csv = report.csv_text(reported)
    assert "indexing failed (ValueError)" in csv
    assert "is not a file" not in csv and "xxx" not in csv


def test_a_rejected_batch_succeeds_with_findings(s3):
    _receipt(s3, "ERROR", "ERROR")
    assert finalize.handler(_state(rejected=True), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


def test_leaves_a_lock_that_names_another_execution(s3):
    # Taken over after this execution was seen as not running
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


@pytest.mark.parametrize(
    "recorded, cause",
    [
        (True, "the sidecar was not uploaded with Synapse STS credentials"),
        (False, "CloudTrail's record of the upload did not arrive in time"),
    ],
    ids=["another writer", "no record in time"],
)
def test_no_submitter_puts_the_sidecars_row_first_with_its_cause(s3, recorded, cause):
    _receipt_with_sidecar(s3, {"relativePath": "f0", "status": None})
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    state = _state(submitter={"submittedBy": None, "recorded": recorded})

    rows = finalize.report_rows(state)[0]

    assert rows[0] == {
        **SIDECAR_ROW,
        "status": "METADATA_MISSING",
        "missingMetadata": ["submittedBy"],
        "message": f"`submittedBy` is unknown: {cause}",
    }
    assert rows[1:] == [_registered("f0")]
    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}


@pytest.mark.parametrize(
    "changes, status, counts",
    [
        (
            {"submitter": {"submittedBy": None, "recorded": True}},
            "METADATA_MISSING",
            {"REGISTERED": 1},
        ),
        ({"rejected": True}, "ERROR", {"ERROR": 1}),
        ({"submitter": {"submittedBy": "7000001", "recorded": True}}, None, {"REGISTERED": 1}),
    ],
    ids=["no submitter", "rejected", "no sidecar row"],
)
def test_the_run_finalized_line_counts_data_files_only(s3, capsys, changes, status, counts):
    file = {"relativePath": "f0", "status": "ERROR" if "rejected" in changes else None}
    # A rejected batch's sidecar row is Prepare's; a run without a submitter gets Finalize's
    rows = [{**SIDECAR_ROW, "status": "ERROR", "message": "issue"}] if status == "ERROR" else []
    s3.objects[RECEIPT] = json.dumps({"rows": [*rows, file], "sidecarRow": SIDECAR_ROW}).encode()
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])

    finalize.handler(_state(**changes), None)

    line = json.loads(capsys.readouterr().out)
    # The sidecar's own row is a property of the line, not a file in its metrics
    assert line["sidecarStatus"] == status
    assert line["Files"] == 1
    assert {s: line[s] for s in ("REGISTERED", "METADATA_MISSING", "ERROR") if s in line} == counts
    metrics = {m["Name"] for m in line["_aws"]["CloudWatchMetrics"][1]["Metrics"]}
    assert "sidecarStatus" not in metrics and set(counts) <= metrics


@pytest.mark.parametrize(
    "changes",
    [{"submitter": {"submittedBy": "7000001", "recorded": True}}, {"rejected": True}],
    ids=["known", "rejected: not waited for"],
)
def test_no_warning_unless_the_wait_found_no_submitter(s3, changes):
    _receipt_with_sidecar(s3, {"relativePath": "f0", "status": "REGISTERED"})
    assert [row["relativePath"] for row in finalize.report_rows(_state(**changes))[0]] == ["f0"]


STORAGE = {"projectId": "syn1", "dataStorageLocationId": 42}
PUBLISHED = {"storage": {**STORAGE, "reportFolderId": "syn5", "activityId": None}}
ORPHANED = {"relativePath": "gone.csv", "status": "ORPHANED", "message": "in Synapse, ..."}


def test_publishes_the_report_as_the_service_account(s3, published):
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    state = _state(**PUBLISHED)

    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED"}

    assert published["logins"] == ["arn:secret:1234567"]
    # The batch's Synapse folder is the one at its prefix
    assert published["folders"] == [("syn1", "src-01/fx-01/")]
    # With the outcome, for its message
    assert published["published"] == [("syn", state, [_registered("f0")], "SUCCEEDED")]
    assert LOCK not in s3.objects


def test_orphaned_files_are_findings_in_the_report(s3, published):
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    published["orphaned"] = [ORPHANED]

    assert finalize.handler(_state(**PUBLISHED), None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}

    ((_, _, rows, outcome),) = published["published"]
    assert rows == [_registered("f0"), ORPHANED]
    assert outcome == "SUCCEEDED_WITH_FINDINGS"


@pytest.mark.parametrize(
    "changes, outcome",
    [
        ({"rejected": True}, "SUCCEEDED_WITH_FINDINGS"),
        ({"error": {"Error": "States.ExceedToleratedFailureThreshold", "Cause": "{}"}}, "FAILED"),
    ],
    ids=["rejected", "failed partway"],
)
def test_rejected_and_failed_runs_are_reported_too(s3, published, changes, outcome):
    _receipt(s3, "ERROR" if "rejected" in changes else None)
    assert finalize.handler(_state(**PUBLISHED, **changes), None)["outcome"] == outcome
    ((*_, messaged),) = published["published"]
    assert messaged == outcome


REUSED = "`batchId` `fx-01` is already used by `s3://provider-a/site-a/fx-01/`"


@pytest.mark.parametrize("prepare_rejected", [False, True])
def test_a_batch_id_another_folder_has_is_rejected_and_reported_as_this_folder(
    s3, published, prepare_rejected
):
    if prepare_rejected:
        sidecar = {**SIDECAR_ROW, "status": "ERROR", "message": "unsupported sidecar version"}
        files = [{**SIDECAR_ROW, "relativePath": "f0", **finalize.REJECTED}]
        _receipt_with_sidecar(s3, sidecar, *files)
    else:
        _receipt_with_sidecar(s3, {**SIDECAR_ROW, "relativePath": "f0"})
    storage = {**PUBLISHED["storage"], "rejection": REUSED}
    state = _state(storage=storage, folderBatchId="_src-01_fx-01", rejected=prepare_rejected)

    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}

    ((_, run, rows, _),) = published["published"]
    # Its report, tasks and message are this folder's: the other folder's report is untouched
    assert (run["batchId"], run["rejected"]) == ("_src-01_fx-01", True)
    issues = "unsupported sidecar version; " + REUSED if prepare_rejected else REUSED
    assert [(r["relativePath"], r["status"], r["message"]) for r in rows] == [
        ("_sidecar.json", "ERROR", issues),
        ("f0", "ERROR", "not registered: the sidecar was rejected"),
    ]
    assert {row["batchId"] for row in rows} == {"_src-01_fx-01"}


def test_a_run_whose_storage_failed_is_not_reported(s3, published):
    # No project to report to
    _receipt(s3, None)
    state = _state(error={"Error": "IndexingError", "Cause": "{}"})
    assert finalize.handler(state, None)["outcome"] == "FAILED"
    assert published["logins"] == published["published"] == []
    assert LOCK not in s3.objects


def test_a_publishing_error_fails_the_run_and_still_releases_the_lock(s3, published):
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0"))])
    published["error"] = RuntimeError("Synapse 503")

    assert finalize.handler(_state(**PUBLISHED), None) == {
        "outcome": "FAILED",
        "cause": "report not published: RuntimeError: Synapse 503",
    }

    assert LOCK not in s3.objects
    # The next run logs in again
    assert "arn:secret:1234567" not in finalize._clients


class ActivitySynapse:
    """Synapse's activity endpoints: {activity ID: the files it generated}."""

    def __init__(self, generated):
        self.generated, self.deleted = generated, []

    def restGET(self, uri):
        activity_id = uri.removeprefix("/activity/").removesuffix("/generated?limit=1")
        assert uri == f"/activity/{activity_id}/generated?limit=1"
        return {"results": self.generated[activity_id]}

    def restDELETE(self, uri):
        self.deleted.append(uri)


@pytest.mark.parametrize(
    "generated, deleted",
    [([], ["/activity/42"]), ([{"targetId": "syn9", "targetVersionNumber": 1}], [])],
    ids=["no file linked: deleted", "a file linked: kept"],
)
def test_the_runs_activity_is_deleted_when_no_file_is_linked_to_it(
    s3, published, monkeypatch, generated, deleted
):
    syn = ActivitySynapse({"42": generated})
    monkeypatch.setattr(finalize, "_synapse", lambda secret_arn: syn)
    _receipt(s3, None)
    _map_run(s3, SUCCEEDED=[_succeeded(_registered("f0", "unchanged"))])
    state = _state(storage={**PUBLISHED["storage"], "activityId": "42"})

    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED"}
    assert syn.deleted == deleted


def test_an_earlier_activity_its_updates_moved_the_last_file_off_is_deleted(
    s3, published, monkeypatch
):
    # f0's version left 41, which has no other file; f1's left 40, which still has one
    syn = ActivitySynapse({"42": [{"targetId": "syn9"}], "41": [], "40": [{"targetId": "syn8"}]})
    monkeypatch.setattr(finalize, "_synapse", lambda secret_arn: syn)
    _receipt(s3, None, None)
    updated = [
        {**_registered(f"f{i}", "annotations updated"), "previousActivityId": previous}
        for i, previous in enumerate(["41", "40"])
    ]
    _map_run(s3, SUCCEEDED=[_succeeded(*updated)])
    state = _state(storage={**PUBLISHED["storage"], "activityId": "42"})

    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED"}
    assert syn.deleted == ["/activity/41"]


def test_every_run_records_its_outcome_its_rows_and_what_it_published(s3):
    sidecar = receipt.row(batchId="fx-01", relativePath="_sidecar.json", observedSize=10)
    files = [
        receipt.row(batchId="fx-01", relativePath="f0", expectedSize=4, observedSize=4),
        receipt.row(batchId="fx-01", relativePath="f1", expectedSize=4, status="MISSING"),
    ]
    files[0]["annotations"] = {"modality": "imaging", "synthetic": True}
    s3.objects[RECEIPT] = json.dumps({"rows": files, "sidecarRow": sidecar}).encode()
    # The previous activity is Finalize's to delete, not a column of the report
    result = {**_registered("f0", "annotations updated"), "previousActivityId": None}
    _map_run(s3, SUCCEEDED=[_succeeded(result)])
    submitter = {"submittedBy": "7000001", "recorded": True}
    storage = {**PUBLISHED["storage"], "activityId": "42"}
    state = _state(storage=storage, submitter=submitter)

    assert finalize.handler(state, None) == {"outcome": "SUCCEEDED_WITH_FINDINGS"}

    record = json.loads(s3.objects[OUTCOME])
    check("RunOutcome", record)
    rows = record.pop("rows")
    assert record == {
        "runId": "run-1",
        "bucket": "provider-a",
        "prefix": "src-01/fx-01/",
        "sidecarKey": "src-01/fx-01/_sidecar.json",
        "batchId": "fx-01",
        "outcome": "SUCCEEDED_WITH_FINDINGS",
        "cause": None,
        "rejected": False,
        "submittedBy": "7000001",
        "submitter": "SYNAPSE_STS",
        "activityId": "42",
        # The batch's Synapse folder too
        "published": {**IDS, "batchFolderId": "syn7"},
    }
    # The report's rows: its columns, then the annotations
    assert [list(row) for row in rows] == [finalize.ROW_KEYS] * 2
    assert [(r["relativePath"], r["status"], r["entityId"]) for r in rows] == [
        ("f0", "REGISTERED", "syn9.1"),
        ("f1", "MISSING", None),
    ]
    assert rows[0]["annotations"] == {"modality": "imaging", "synthetic": True}


@pytest.mark.parametrize("error", [None, RuntimeError("Synapse 503")], ids=["no storage", "failed"])
def test_a_run_that_published_nothing_records_it_and_why_it_failed(s3, published, error):
    _receipt(s3, None)
    if error:
        published["error"] = error
        state = _state(**PUBLISHED)
    else:
        state = _state(error={"Error": "IndexingError", "Cause": "{}"})

    result = finalize.handler(state, None)

    record = json.loads(s3.objects[OUTCOME])
    assert (record["outcome"], record["published"]) == (result["outcome"], None) == ("FAILED", None)
    # The Fail state's
    assert record["cause"] == result["cause"]
    assert ("report not published: RuntimeError" if error else "IndexingError: ") in record["cause"]


@pytest.mark.parametrize(
    "changes, submitter",
    [
        ({"submitter": {"submittedBy": "7000001", "recorded": True}}, "SYNAPSE_STS"),
        ({"submitter": {"submittedBy": None, "recorded": True}}, "OTHER_CREDENTIALS"),
        ({"submitter": {"submittedBy": None, "recorded": False}}, "NO_RECORD"),
        ({"rejected": True}, "NOT_CHECKED"),
    ],
    ids=["upload session", "other credentials", "no record in time", "rejected: not waited for"],
)
def test_the_outcome_says_how_the_uploader_was_decided(s3, changes, submitter):
    _receipt_with_sidecar(s3, {**SIDECAR_ROW, "relativePath": "f0", "status": "REGISTERED"})
    finalize.handler(_state(**changes), None)
    record = json.loads(s3.objects[OUTCOME])
    assert (record["submitter"], record["rejected"]) == (submitter, "rejected" in changes)
