import asyncio
import json
import logging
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
import telemetry
from report import MESSAGE_RETRY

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
SCHEMA_ID = "org.example-intake.files-0.1.0"
# Its validation form, as Synapse gives it
SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "properties": {"recordCount": {"type": "integer", "minimum": 1}},
    "required": ["modality"],
}


def _fake_synapse(calls):
    """A synapseclient.Synapse that records its logins and schema lookups in calls."""

    class FakeSynapse:
        def __init__(self, **kwargs):
            # Never synapseclient's cached default client, which another account could replace
            assert kwargs["cache_client"] is False
            self.pat = None

        def login(self, authToken, silent):
            calls["login"].append(authToken)
            if authToken == f"pat-{BROKEN}":
                raise RuntimeError("Synapse 503")
            self.pat = authToken

        def service(self, name):
            assert name == "json_schema"
            return SimpleNamespace(json_schema_validation=self.validation)

        def validation(self, schema_id):
            calls["schemas"].append((self.pat, schema_id))
            if schema_id != SCHEMA_ID:
                raise RuntimeError("Synapse 404")
            return {"validationSchema": SCHEMA}

        def restGET(self, uri):
            entity_id = uri.removeprefix("/entity/").removesuffix("/annotations2")
            assert uri == f"/entity/{entity_id}/annotations2"
            values = calls["annotations"][entity_id]
            return {"annotations": {k: {"type": "STRING", "value": v} for k, v in values.items()}}

    return FakeSynapse


@pytest.fixture(autouse=True)
def env(monkeypatch):
    sync._clients.clear()
    sync._validators.clear()
    calls = {
        "login": [],
        "schemas": [],
        "resolve": [],
        "index": [],
        "activities": [],
        # (parent ID, name) → entity ID
        "entities": {("syn1", "intake-reports"): "syn5"},
        # entity ID → its annotations
        "annotations": {},
    }

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            return {"SecretString": f"pat-{SecretId}"}

    def fake_resolve(syn, project_name, bucket, service_account_id):
        calls["resolve"].append((syn.pat, project_name, bucket, service_account_id))
        if bucket == "broken":
            raise RuntimeError("Synapse 503")
        return "syn1", 42

    def fake_find_entity_id(name, parent, *, synapse_client):
        assert synapse_client.pat
        return calls["entities"].get((parent, name))

    def fake_create_activity(syn, **kwargs):
        calls["activities"].append((syn.pat, kwargs))
        return f"act-{len(calls['activities'])}"

    def fake_index(syn, **kwargs):
        calls["index"].append((syn.pat, kwargs))
        if kwargs["key"].endswith("boom.csv"):
            raise RuntimeError("Synapse 503")
        return {"message": "created", "fileHandleId": "7", "entityId": "syn9.1"}

    monkeypatch.setattr(sync, "secrets", FakeSecrets())
    monkeypatch.setattr(sync.synapseclient, "Synapse", _fake_synapse(calls))
    monkeypatch.setattr(sync, "resolve_synapse_storage", fake_resolve)
    monkeypatch.setattr(sync, "index_file", fake_index)
    monkeypatch.setattr(sync, "create_activity", fake_create_activity)
    monkeypatch.setattr(sync, "find_entity_id", fake_find_entity_id)
    yield calls
    sync._clients.clear()
    sync._validators.clear()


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
            "bucket": "provider-a",
            "prefix": "src-01/b-01/",
            "batchId": "b-01",
            "projectId": "syn1",
            "dataStorageLocationId": 42,
            "patSecretArn": secret_arn,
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
        "bucket": "provider-a",
        "prefix": "src-01/b-01/",
        "sidecarKey": "src-01/b-01/my batch_sidecar.json",
        "sourceId": "src-01",
        "batchId": "b-01",
        "sidecarId": SIDECAR_ID,
        "projectName": "RAPID A",
        "runAsPrincipalId": "1234567",
        "patSecretArn": SECRET_A,
        "rejected": False,
        **changes,
    }


def test_resolve_storage_creates_the_runs_activity(env):
    assert sync.resolve_storage(_prepared(), None) == {
        "projectId": "syn1",
        "dataStorageLocationId": 42,
        # The project's intake-reports folder, for Finalize's report
        "reportFolderId": "syn5",
        "activityId": "act-1",
    }
    assert env["resolve"] == [(f"pat-{SECRET_A}", "RAPID A", "provider-a", "1234567")]
    assert env["activities"] == [
        (
            f"pat-{SECRET_A}",
            {
                "name": "intake src-01 b-01",
                "description": "RAPID intake run run-2",
                # https, with the key URL-quoted but its slashes kept; no MD5 or version
                "url": "https://provider-a.s3.amazonaws.com/src-01/b-01/my%20batch_sidecar.json",
                "url_name": SIDECAR_ID,
            },
        )
    ]


def test_resolve_storage_makes_a_new_activity_for_every_run(env):
    # The same sidecar again, e.g. after a failed run, gets its own activity too
    first = sync.resolve_storage(_prepared(), None)["activityId"]
    again = sync.resolve_storage(_prepared(runId="run-3"), None)["activityId"]
    assert (first, again) == ("act-1", "act-2")
    assert [kwargs["description"] for _, kwargs in env["activities"]] == [
        "RAPID intake run run-2",
        "RAPID intake run run-3",
    ]


def test_resolve_storage_makes_no_activity_for_a_rejected_batch(env):
    assert sync.resolve_storage(_prepared(rejected=True), None)["activityId"] is None
    assert env["activities"] == []


def _reported(env, batch_folder):
    """The source's report of b-01 in intake-reports, with batchFolder unless it is None."""
    env["entities"][("syn5", "intake-report src-01 b-01")] = "syn8"
    env["annotations"]["syn8"] = {} if batch_folder is None else {"batchFolder": [batch_folder]}


def test_resolve_storage_rejects_a_batch_id_that_another_folder_has(env):
    _reported(env, "s3://provider-a/site-a/b-01/")

    storage = sync.resolve_storage(_prepared(), None)

    assert storage["rejection"] == (
        "`batchId` `b-01` is already used by `s3://provider-a/site-a/b-01/`"
    )
    assert storage["activityId"] is None
    assert env["activities"] == []


@pytest.mark.parametrize(
    "batch_folder", ["s3://provider-a/src-01/b-01/", None], ids=["its own", "none: an older one"]
)
def test_resolve_storage_takes_a_batch_id_whose_report_names_no_other_folder(env, batch_folder):
    _reported(env, batch_folder)

    storage = sync.resolve_storage(_prepared(), None)

    assert "rejection" not in storage
    assert storage["activityId"] == "act-1"


@pytest.mark.parametrize("rejected", [False, True])
def test_resolve_storage_needs_the_intake_reports_folder(env, rejected):
    # Never created here: the setup script makes it
    del env["entities"][("syn1", "intake-reports")]
    with pytest.raises(sync.IndexingError, match="no 'intake-reports' folder"):
        sync.resolve_storage(_prepared(rejected=rejected), None)
    assert env["activities"] == []


def test_resolve_storage_error_resets_login(env):
    with pytest.raises(RuntimeError):
        sync.resolve_storage(_prepared(bucket="broken"), None)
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
                # The file's, then the run's attribution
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
                "project_id": "syn1",
                "storage_location_id": 42,
                "activity_id": "act-1",
            },
        )
        for path in ("data.csv", "sub/more.csv")
    ]
    assert env["resolve"] == []  # resolved once per execution, not per batch


def test_attribution_without_a_value_is_left_out(env):
    batch = _batch("data.csv")
    batch["BatchInput"].update(sidecarId=None, submittedBy=None)  # CloudTrail was late
    del batch["Items"][0]["contentType"]
    sync.handler(batch, None)
    ((_, kwargs),) = env["index"]
    assert "sidecarId" not in kwargs["annotations"]
    assert "submittedBy" not in kwargs["annotations"]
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
    """telemetry.tracer's spans, redacted of redact, in the returned in-memory exporter."""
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
    # Its own span, before the first file's
    names = [span.name for span in spans.get_finished_spans()]
    assert names.count("synapse login") == 1
    assert names.index("synapse login") < names.index("index file")


def test_one_login_per_service_account(env):
    for secret_arn in (SECRET_A, SECRET_B, SECRET_A, SECRET_B):
        sync.handler(_batch("1.csv", secret_arn=secret_arn), None)
    assert env["login"] == [f"pat-{SECRET_A}", f"pat-{SECRET_B}"]
    assert [pat for pat, _ in env["index"]] == [f"pat-{arn}" for arn in (SECRET_A, SECRET_B) * 2]


def test_a_files_error_resets_login(env):
    sync.handler(_batch("1.csv", "boom.csv", "2.csv"), None)
    assert len(env["login"]) == 2
    assert [pat for pat, _ in env["index"]] == [f"pat-{SECRET_A}"] * 3


def test_error_resets_only_that_accounts_login(env):
    sync.handler(_batch("1.csv", secret_arn=SECRET_A), None)
    sync.handler(_batch("1.csv", secret_arn=SECRET_B), None)
    sync.handler(_batch("boom.csv", "2.csv", secret_arn=SECRET_A), None)
    sync.handler(_batch("2.csv", secret_arn=SECRET_B), None)
    assert env["login"] == [f"pat-{SECRET_A}", f"pat-{SECRET_B}", f"pat-{SECRET_A}"]


def _with_schema(batch, schema_id=SCHEMA_ID):
    batch["BatchInput"]["metadataSchema"] = schema_id
    return batch


def test_a_file_that_does_not_follow_the_metadata_schema_is_not_written(env):
    batch = _with_schema(_batch("data.csv", "zero.csv"))
    batch["Items"][1] = {**batch["Items"][1], "annotations": {"recordCount": 0}}

    data, zero = sync.handler(batch, None)["results"]

    assert data == {"relativePath": "data.csv", **REGISTERED}
    assert sorted(zero.pop("missingMetadata")) == ["modality", "recordCount"]
    message = zero.pop("message")
    assert "metadata schema: $.recordCount: 0 is less than the minimum of 1" in message
    assert "metadata schema: $: 'modality' is a required property" in message
    assert zero == {
        "relativePath": "zero.csv",
        "status": "METADATA_MISSING",
        "fileHandleId": None,
        "entityId": None,
    }
    assert [kwargs["key"] for _, kwargs in env["index"]] == ["src-01/b-01/data.csv"]


def test_the_metadata_schema_is_read_once_while_warm(env):
    sync.handler(_with_schema(_batch("1.csv", "2.csv")), None)
    sync.handler(_with_schema(_batch("3.csv")), None)
    assert env["schemas"] == [(f"pat-{SECRET_A}", SCHEMA_ID)]


def test_without_a_metadata_schema_nothing_is_read_or_checked(env):
    batch = _batch("data.csv")
    batch["Items"][0]["annotations"] = {}
    batch["BatchInput"]["metadataSchema"] = None
    assert sync.handler(batch, None)["results"] == [{"relativePath": "data.csv", **REGISTERED}]
    assert env["schemas"] == []


def test_a_metadata_schema_that_cannot_be_read_fails_the_batch(env):
    # Step Functions retries the batch
    with pytest.raises(RuntimeError, match="Synapse 404"):
        sync.handler(_with_schema(_batch("1.csv"), "org.example-none-1.0.0"), None)
    assert env["index"] == []


def test_metadata_errors_are_capped():
    validator = sync.Draft7Validator(
        {"type": "object", "additionalProperties": {"type": "integer"}}
    )
    errors = sync.metadata_errors(validator, {f"k{i}": "x" for i in range(60)})
    messages = errors["message"].split("; ")
    assert len(messages) == 51
    assert messages[-1] == "and 10 more errors"
    assert len(errors["missingMetadata"]) == 60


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
