import asyncio
import json
import logging
import urllib.request
from types import SimpleNamespace

import httpx
import pytest
import requests
import synapseclient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from synapseclient.core import retry
from synapseclient.core.exceptions import SynapseHTTPError

import sync
import task_run
import telemetry
from report import MESSAGE_RETRY
from tests.unit.fakes import SynapseServer

SECRET_A, SECRET_B = "arn:secret:1234567", "arn:secret:7654321"
BROKEN = "arn:secret:broken"
MD5 = "5d41402abc4b2a76b9719d911017c592"
ANNOTATIONS = {"modality": "clinical_tabular", "recordCount": 3}
REGISTERED = {
    "status": "REGISTERED",
    "message": "created",
    "fileHandleId": "7",
    "entityId": "syn9.1",
}
# The run in Synapse, and how many files it registers
TASK_ID, TASK_RUN_ID, ITEM_COUNT = 42, 7, 3
RUN = f"/curation/task/{TASK_ID}/run/{TASK_RUN_ID}"


@pytest.fixture(autouse=True)
def run_api(monkeypatch):
    """Synapse's run API, as task_run calls it with SECRET_A's token: each status reported."""
    server = SynapseServer({}, access_token=f"pat-{SECRET_A}")
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


@pytest.fixture(autouse=True)
def env(monkeypatch):
    sync._clients.clear()
    calls = {
        "login": [],
        "index": [],
        "activities": [],
        "secret_reads": [],
    }

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            calls["secret_reads"].append(SecretId)
            return {"SecretString": json.dumps({"access_token": f"pat-{SecretId}"})}

    class FakeSynapse:
        def __init__(self, **kwargs):
            # Never synapseclient's cached default client, which another account could replace
            assert kwargs["cache_client"] is False
            # The environment's Synapse, not synapseclient's default
            assert kwargs["repoEndpoint"] == "https://repo-prod.dev.sagebase.org/repo/v1"
            self.pat = None

        def login(self, authToken, silent):
            calls["login"].append(authToken)
            if authToken == f"pat-{BROKEN}":
                raise RuntimeError("Synapse 503")
            self.pat = authToken
            self.credentials = SimpleNamespace(secret=authToken)

    def fake_create_activity(syn, **kwargs):
        calls["activities"].append((syn.pat, kwargs))
        if "broken" in kwargs["name"]:
            raise RuntimeError("Synapse 503")
        return f"act-{len(calls['activities'])}"

    def fake_index(syn, **kwargs):
        calls["index"].append((syn.pat, kwargs))
        if kwargs["key"].endswith("boom.csv"):
            raise RuntimeError("Synapse 503")
        return {"message": "created", "fileHandleId": "7", "entityId": "syn9.1"}

    monkeypatch.setattr(task_run, "secrets", FakeSecrets())
    monkeypatch.setattr(sync.synapseclient, "Synapse", FakeSynapse)
    monkeypatch.setattr(sync, "index_file", fake_index)
    monkeypatch.setattr(sync, "create_activity", fake_create_activity)
    yield calls
    sync._clients.clear()


def _batch(*paths, secret_arn=SECRET_A):
    """A Map child's input: items.json elements and the ItemBatcher's BatchInput."""
    return {
        "Items": [
            {
                "relativePath": path,
                "key": f"src-01/b-01/{path}",
                "size": 5,
                "md5": MD5,
                "versionId": "v1",
                "contentType": "text/csv",
                "annotations": ANNOTATIONS,
            }
            for path in paths
        ],
        "BatchInput": {
            "runId": "run-2",
            "taskId": TASK_ID,
            "taskRunId": TASK_RUN_ID,
            "itemCount": ITEM_COUNT,
            "bucket": "provider-a",
            "prefix": "src-01/b-01/",
            "batchId": "b-01",
            "dataFolderId": "syn2",
            "dataStorageLocationId": 42,
            "tokenRef": secret_arn,
            "activityId": "act-1",
            "sourceId": "src-01",
            "contributorId": "org-01",
            "sidecarId": "urn:uuid:5f0c6a1e-2b7d-4c39-9a51-0d2e8f4b7c10",
            "sidecarVersion": "0.1.0",
            "submittedBy": "7000001",
            "annotationKeys": ["modality", "recordCount"],
        },
    }


SIDECAR_ID = "urn:uuid:5f0c6a1e-2b7d-4c39-9a51-0d2e8f4b7c10"


def _prepared(**changes):
    """Part of Prepare's run context."""
    return {
        "runId": "run-2",
        "taskId": TASK_ID,
        "taskRunId": TASK_RUN_ID,
        "itemCount": ITEM_COUNT,
        "bucket": "provider-a",
        "prefix": "src-01/b-01/",
        "sidecarKey": "src-01/b-01/my batch_sidecar.json",
        "sidecarEntityId": "syn77",
        "sidecarEntityVersion": 2,
        "sourceId": "src-01",
        "batchId": "b-01",
        "sidecarId": SIDECAR_ID,
        "runAsPrincipalId": "1234567",
        "tokenRef": SECRET_A,
        "storage": {
            "projectId": "syn1",
            "dataStorageLocationId": 42,
            "dataFolderId": "syn2",
            "reportFolderId": "syn5",
        },
        "rejected": False,
        **changes,
    }


def test_resolve_storage_creates_the_runs_activity(env):
    # call under test
    assert sync.resolve_storage(_prepared(), None) == "act-1"

    assert env["activities"] == [
        (
            f"pat-{SECRET_A}",
            {
                "name": "intake src-01 b-01",
                "description": "RAPID intake run run-2",
                # The submitted sidecar version the run read
                "entity_id": "syn77",
                "version": 2,
            },
        )
    ]


def test_resolve_storage_makes_a_new_activity_for_every_run(env):
    # The same sidecar again, e.g. after a failed run, gets its own activity too
    first = sync.resolve_storage(_prepared(), None)
    again = sync.resolve_storage(_prepared(runId="run-3"), None)
    assert (first, again) == ("act-1", "act-2")
    assert [kwargs["description"] for _, kwargs in env["activities"]] == [
        "RAPID intake run run-2",
        "RAPID intake run run-3",
    ]


def test_resolve_storage_makes_no_activity_for_a_rejected_batch(env, run_api):
    assert sync.resolve_storage(_prepared(rejected=True), None) is None
    assert env["activities"] == []
    assert run_api.statuses == []


def test_resolve_storage_reports_the_run_registering_its_files(env, run_api):
    # call under test
    sync.resolve_storage(_prepared(), None)

    assert run_api.statuses == [(RUN, {"progress": 50, "message": "registering 3 files"})]


def test_a_containers_batches_report_the_run_registering_its_files_once_an_interval(env, run_api):
    # A Map runs many batches, one after another in each warm container
    for paths in (["1.csv", "2.csv"], ["3.csv"]):
        # call under test
        sync.handler(_batch(*paths), None)

    # The second started within task_run.HEARTBEAT_SECONDS of the first's report
    assert run_api.statuses == [(RUN, {"progress": 50, "message": "registering 3 files"})]
    # Each report with the logged-in client's T2: the run's secret is read once, to log in
    assert env["secret_reads"] == [SECRET_A]


def test_a_batch_of_an_execution_started_before_the_map_passed_the_runs_ids_reports_nothing(
    env, run_api
):
    # The definition an execution started with runs it to the end, on the new code
    batch = _batch("1.csv")
    for key in ("taskId", "taskRunId", "itemCount"):
        del batch["BatchInput"][key]

    # call under test
    result = sync.handler(batch, None)

    assert [r["status"] for r in result["results"]] == ["REGISTERED"]
    assert run_api.statuses == []


def test_resolve_storage_error_resets_login(env):
    with pytest.raises(RuntimeError):
        sync.resolve_storage(_prepared(batchId="broken"), None)
    sync.resolve_storage(_prepared(), None)
    assert len(env["login"]) == 2


def test_indexes_each_file_with_the_batch_input(env):
    assert sync.handler(_batch("data.csv", "sub/more.csv"), None) == {
        "results": [
            {"relativePath": "data.csv", **REGISTERED},
            {"relativePath": "sub/more.csv", **REGISTERED},
        ]
    }
    assert env["index"] == [
        (
            f"pat-{SECRET_A}",
            {
                "bucket": "provider-a",
                "key": f"src-01/b-01/{path}",
                "size": 5,
                "md5": MD5,
                "content_type": "text/csv",
                # The file's annotations, then the run's attribution annotations
                "annotations": {
                    **ANNOTATIONS,
                    "sourceId": "src-01",
                    "batchId": "b-01",
                    "contributorId": "org-01",
                    "sidecarId": "urn:uuid:5f0c6a1e-2b7d-4c39-9a51-0d2e8f4b7c10",
                    "sidecarVersion": "0.1.0",
                    "submittedBy": "7000001",
                },
                # The run context's annotationKeys and the attribution
                "owned": {"modality", "recordCount", *sync._ATTRIBUTION},
                # whose submittedBy is the first uploader's: a file keeps one it has
                "set_once": {"submittedBy"},
                "data_folder_id": "syn2",
                "storage_location_id": 42,
                "activity_id": "act-1",
            },
        )
        for path in ("data.csv", "sub/more.csv")
    ]


def test_attribution_without_a_value_is_left_out(env):
    batch = _batch("data.csv")
    # A sidecar without an @id
    batch["BatchInput"].update(sidecarId=None)
    sync.handler(batch, None)
    ((_, kwargs),) = env["index"]
    assert "sidecarId" not in kwargs["annotations"]
    assert kwargs["annotations"]["batchId"] == "b-01"


def test_a_file_without_a_content_type_is_indexed_without_one(env):
    batch = _batch("data.csv")
    del batch["Items"][0]["contentType"]
    sync.handler(batch, None)
    ((_, kwargs),) = env["index"]
    assert kwargs["content_type"] is None


def test_each_files_log_line_names_its_run(env, caplog):
    caplog.set_level(logging.INFO)
    sync.handler(_batch("1.csv"), None)
    (line,) = [r.getMessage() for r in caplog.records if '"file_sync"' in r.getMessage()]
    # The dashboard's per-run file table reads these keys
    assert json.loads(line) == {
        "event": "file_sync",
        "runId": "run-2",
        "key": "src-01/b-01/1.csv",
        **REGISTERED,
    }


def test_a_files_error_does_not_lose_the_others(env, caplog):
    results = sync.handler(_batch("1.csv", "boom.csv", "2.csv"), None)["results"]
    assert results == [
        {"relativePath": "1.csv", **REGISTERED},
        {
            "relativePath": "boom.csv",
            "status": "ERROR",
            "message": "indexing failed (RuntimeError)",
            "fileHandleId": None,
            "entityId": None,
            # For outcome.json and the run's cause; the report has the message only
            "error": "RuntimeError: Synapse 503",
        },
        {"relativePath": "2.csv", **REGISTERED},
    ]
    assert len(env["index"]) == 3
    assert "Synapse 503" in caplog.text


def _spans(monkeypatch, redact=frozenset()):
    """An in-memory exporter of telemetry.tracer's spans, with the attributes in redact redacted."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(telemetry.RedactingExporter(exporter, redact)))
    monkeypatch.setattr(telemetry, "tracer", provider.get_tracer("test"))
    return exporter


@pytest.mark.parametrize(
    "redact, description",
    [(set(), "RuntimeError: Synapse 503"), ({"exception.message"}, "[REDACTED]")],
)
def test_a_files_error_is_on_its_log_line_and_its_span(
    env, caplog, monkeypatch, redact, description
):
    exporter = _spans(monkeypatch, redact)
    caplog.set_level(logging.INFO)

    sync.handler(_batch("1.csv", "boom.csv"), None)

    lines = {line["key"]: line for line in map(json.loads, caplog.messages) if "key" in line}
    assert "error" not in lines["src-01/b-01/1.csv"]
    assert lines["src-01/b-01/boom.csv"]["error"] == "RuntimeError: Synapse 503"
    spans = exporter.get_finished_spans()
    files = {s.attributes["rapid.file.name"]: s for s in spans if s.name == "index file"}
    assert files["1.csv"].attributes["rapid.file.status"] == "REGISTERED"
    assert files["boom.csv"].attributes["rapid.file.status"] == "ERROR"
    assert files["boom.csv"].status.description == description
    # The file a stage_timeout line would name
    assert telemetry.in_flight == {"key": "src-01/b-01/boom.csv"}


def test_a_files_error_clears_the_folder_cache(env):
    # A folder deleted in Synapse: the file fails, and its retry looks every folder up again
    sync.folder_ids[("syn1", "/src-01")] = "syn3"
    sync.handler(_batch("1.csv", "boom.csv"), None)
    assert sync.folder_ids == {}


def test_a_failed_login_fails_the_batch(env):
    # Step Functions retries the batch
    with pytest.raises(RuntimeError):
        sync.handler(_batch("1.csv", secret_arn=BROKEN), None)
    assert env["index"] == []


def test_login_reused_while_warm(env, monkeypatch):
    spans = _spans(monkeypatch)
    sync.handler(_batch("1.csv", "2.csv"), None)
    sync.handler(_batch("3.csv"), None)
    assert len(env["login"]) == 1
    # The login has its own span, before the first file's
    names = [span.name for span in spans.get_finished_spans()]
    assert names.count("synapse login") == 1
    assert names.index("synapse login") < names.index("index file")


def test_one_login_per_run(env):
    # Each run has its own token secret: a new one logs in again, replacing the last run's login
    runs = (SECRET_A, SECRET_A, SECRET_B, SECRET_B, SECRET_A)
    for secret_arn in runs:
        sync.handler(_batch("1.csv", secret_arn=secret_arn), None)
    assert env["login"] == [f"pat-{SECRET_A}", f"pat-{SECRET_B}", f"pat-{SECRET_A}"]
    assert [pat for pat, _ in env["index"]] == [f"pat-{arn}" for arn in runs]


def test_a_files_error_resets_login(env):
    sync.handler(_batch("1.csv", "boom.csv", "2.csv"), None)
    assert len(env["login"]) == 2
    assert [pat for pat, _ in env["index"]] == [f"pat-{SECRET_A}"] * 3


def test_a_new_runs_login_drops_the_last_runs(env):
    # No other run's token stays in a warm container
    sync.handler(_batch("1.csv", secret_arn=SECRET_A), None)
    sync.handler(_batch("1.csv", secret_arn=SECRET_B), None)
    assert list(sync._clients) == [SECRET_B]


def test_a_synapse_call_that_keeps_failing_gives_up_after_about_a_minute(monkeypatch):
    """
    A persistent 500 is retried for about a minute (the waits between tries) on both of
    synapseclient's paths, then raised; a message (MESSAGE_RETRY) still waits out its 2 minutes.
    """
    waits = []

    async def no_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(retry, "asyncio", SimpleNamespace(sleep=no_sleep))
    monkeypatch.setattr(retry, "doze", waits.append)
    # A real client: the env fixture fakes only synapseclient.Synapse
    syn = synapseclient.client.Synapse(skip_checks=True, silent=True, cache_client=False)
    failing = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500)))

    class FailingSession:
        def get(self, *_, **__):
            response = requests.Response()
            response.status_code, response._content = 500, b""
            return response

    def waited(call):
        waits.clear()
        with pytest.raises(SynapseHTTPError):
            call()
        return sum(waits)

    session = {"requests_session_async_synapse": failing}
    # The models' path (File.store(), RecordSet.store(), ...): rest_*_async
    assert 60 <= waited(lambda: asyncio.run(syn.rest_get_async("/entity/syn1", **session))) < 75
    # restGET, restPUT, ...
    assert 30 < waited(lambda: syn.restGET("/entity/syn1", requests_session=FailingSession())) < 95
    message = syn.rest_post_async("/message", body="{}", retry_policy=MESSAGE_RETRY, **session)
    assert 120 <= waited(lambda: asyncio.run(message)) < 135
