"""
Batches through the whole intake executor: the rapid-intake state machine's definition
(infra/executor.py), walked in process, each Task state running its Lambda function's real
handler. One fake S3 holds the provider and results buckets, and one fake Synapse is what every
stage reads and writes, the submitted sidecars included. The batches are tools/make_fixtures.py's,
and Prepare checks each with the pinned RDDC validator.
"""

import csv
import hashlib
import importlib
import io
import itertools
import json
import os
import sys
import urllib.request
import uuid
from copy import deepcopy
from pathlib import Path

import pytest
from synapseclient.models import StorageLocationType

import executor
import finalize
import indexer
import prepare
import receipt
import report
import sync
import task_run
from src.synapse_template import compile_projects
from tests.unit.fakes import (
    FakeFile,
    FakeFolder,
    FakeProject,
    FakeRecordSet,
    FakeS3,
    FakeStorageLocation,
    FakeSynapse,
    SynapseServer,
    _World,
    client_error,
    fake_find_entity_id,
    upload_task,
)

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import make_fixtures  # noqa: E402

BUCKET, SOURCE, CONTRIBUTOR, BATCH = "rapid-test-a", "src-01", "org-01", "fx-01"
PREFIX = f"{SOURCE}/{BATCH}/"
DATA_MANAGER, PROJECT, PROJECT_ID = "1234567", "RAPID A", "syn1"
NOTIFY = {"contributors": ["7000001"], "failure": ["3412395"], "success": ["3412396"]}
# The project's data folder, where each file is registered at its S3 key
DATA = "data/"
# The Synapse user who submits each sidecar
UPLOADER = "7000009"
# The run's token secret, which Invoke writes
TOKEN_REF = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-dev/run/run"
RESULTS = os.environ["RESULTS_BUCKET"]
LOCK = f"locks/{BUCKET}/{PREFIX}lock.json"
STARTED = "2026-12-10T12:00:00.000Z"
SYNC = {
    # Two batches for the three files of `good`
    "files_per_batch": 2,
    "max_concurrency": 7,
    "tolerated_failure_percentage": 0,
    "prepare_memory_mb": 3008,
    "sync_memory_mb": 1536,
    "finalize_memory_mb": 2560,
    "run_timeout_hours": 6,
    "runs_retention_days": 30,
}

PATIENTS, VISITS, README = "fhir/Patient.ndjson", "registry/visits.csv", "docs/README.txt"
SUBMISSIONS = "submissions"
LABS = "registry/labs.csv"
# The content of `files-missing`'s labs.csv, which the batch leaves out
LABS_CONTENT = b"subject_id,result\nS0001,7.1\n"
BATCHES = {
    name: batch
    for name, batch, *_ in make_fixtures.fixtures(
        BUCKET, SOURCE, CONTRIBUTOR, BATCH, receipt.SUPPORTED_VERSION
    )
}


def folder(name):
    """A batch's S3 folder: its sidecar's url, or where EXPECTED.md copies an unreadable sidecar."""
    sidecar, _ = BATCHES[name]
    if isinstance(sidecar, str):
        return f"{SOURCE}/{BATCH}-{name}/"
    return sidecar["url"].removeprefix(f"s3://{BUCKET}/")


# ---------- the state machine


@pytest.fixture(scope="module")
def definition():
    """
    The rapid-intake state machine's definition, in which each Lambda function's ARN is its
    handler ("prepare.handler") and the results bucket's name is RESULTS_BUCKET, as the handlers
    have it in these tests. Its projects are compiled from a Synapse template with the bucket's
    project, as the Pulumi program does.
    """
    template = {
        "projects": [
            {
                "name": PROJECT,
                "bucket": f"$ref.BucketName.{BUCKET}",
                "sidecar_schema_id": "example.org-Sidecar-1.0.0",
                "notify": {f: {"user_ids": [int(i) for i in ids]} for f, ids in NOTIFY.items()},
            }
        ]
    }
    buckets = [
        {
            "bucket_name": BUCKET,
            "data_manager_id": DATA_MANAGER,
            "source_id": SOURCE,
            "contributor_id": CONTRIBUTOR,
        }
    ]
    projects = compile_projects(template, buckets)
    arns = {
        "prepare": "prepare.handler",
        "resolve": "sync.resolve_storage",
        "sync": "sync.handler",
        "finalize": "finalize.handler",
        "bucket": RESULTS,
    }
    # As the Pulumi program serializes it
    return json.loads(json.dumps(executor.intake_definition(arns, SYNC, projects)))


class StatesError(Exception):
    """A state's error, as Step Functions records it: its Error and its Cause."""

    def __init__(self, error, cause):
        super().__init__(error, cause)
        self.error, self.cause = error, cause


# The fields of each state type that the walker runs. Retry is ignored: a Task's error is caught
# or fails the execution at once. A Map's batches run one at a time, whatever its MaxConcurrency.
FIELDS = {
    "Task": {"Type", "Resource", "Parameters", "ResultSelector", "ResultPath", "Retry", "Catch"},
    "Map": {
        "Type",
        "ItemReader",
        "ItemBatcher",
        "ItemProcessor",
        "MaxConcurrency",
        "ToleratedFailurePercentage",
        "ResultWriter",
        "ResultPath",
        "Catch",
    },
    "Choice": {"Type", "Choices", "Default"},
    "Succeed": {"Type"},
    "Fail": {"Type", "Error", "CausePath"},
}


def path_value(path, data, context):
    """The value at a reference path ($.a.b, or $$.a.b in the context object); KeyError if none."""
    root, *keys = path.split(".")
    value = {"$": data, "$$": context}[root]
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            raise KeyError(f"{path} matches nothing")
        value = value[key]
    return value


def render(template, data, context):
    """Parameters, a ResultSelector or a BatchInput: each "<key>.$" is its path's value."""
    return {
        key.removesuffix(".$"): (
            path_value(value, data, context)
            if key.endswith(".$")
            else render(value, data, context) if isinstance(value, dict) else value
        )
        for key, value in template.items()
    }


def with_result(data, path, result):
    """The state after a ResultPath: the result at the path, or the whole state for $."""
    if path == "$":
        return result
    data = deepcopy(data)
    *parents, last = path.split(".")[1:]
    target = data
    for key in parents:
        target = target.setdefault(key, {})
    target[last] = result
    return data


def choose(state, data):
    """The Choice state's next state."""
    for rule in state["Choices"]:
        (operator,) = set(rule) - {"Variable", "Next"}
        if operator == "IsPresent":
            try:
                path_value(rule["Variable"], data, {})
                present = True
            except KeyError:
                present = False
            matched = present is rule["IsPresent"]
        else:
            value, expected = path_value(rule["Variable"], data, {}), rule[operator]
            kind = {"BooleanEquals": bool, "StringEquals": str}[operator]
            matched = isinstance(value, kind) and value == expected
        if matched:
            return rule["Next"]
    return state["Default"]


class Pipeline:
    """
    Executions of the state machine, in process, against one fake S3 and one fake Synapse. It is
    also Prepare's Step Functions client: an execution is RUNNING until the walk ends.
    """

    def __init__(self, definition, s3, syn):
        self.definition, self.s3, self.syn = definition, s3, syn
        self.statuses = {}  # execution ARN → status
        # The names of Task states (a Map's too) whose Lambda raises instead of running
        self.failing = set()
        self._runs = itertools.count(1)
        # By handler, the reports its own process made, which task_run.heartbeat remembers
        self._processes = {}

    def describe_execution(self, executionArn):
        if executionArn not in self.statuses:
            raise client_error("ExecutionDoesNotExist", "DescribeExecution")
        return {"status": self.statuses[executionArn]}

    def upload(self, name, sidecar=None, files=None, uploader=UPLOADER):
        """
        Upload a batch as a contributor (the Synapse user uploader) does with tools/contribute.py:
        its files to S3, then its sidecar (by default the fixture's own) submitted, as
        _sidecar.json, to the project's Upload Task, which stores it in its submissions folder.
        Returns the submission, which the run names.
        """
        default_sidecar, default_files = BATCHES[name]
        sidecar = default_sidecar if sidecar is None else sidecar
        prefix = folder(name)
        for path, content in (default_files if files is None else files).items():
            self.s3.put(BUCKET, prefix + path, content)
        body = sidecar if isinstance(sidecar, str) else json.dumps(sidecar)
        submissions = self.syn.entity(SUBMISSIONS)["id"]
        return self.syn.submit(submissions, receipt.SIDECAR_SUFFIX, body.encode(), uploader)

    def run(self, submission):
        """
        An execution started, as Invoke starts it, for the run Synapse made for the submission:
        its runId, status, the states it entered.
        """
        run_id = f"run-{next(self._runs)}"
        arn = f"arn:aws:states:us-east-1:111111111111:execution:rapid-dev-intake:{run_id}"
        context = {"Execution": {"Id": arn, "Name": run_id, "StartTime": STARTED}}
        execution = {"runId": run_id, "states": [], "status": "SUCCEEDED", "cause": None}
        task_id, task_run_id = self.syn.task_run(self.syn.task, submission, self.syn.submitters[-1])
        execution["run"] = f"/curation/task/{task_id}/run/{task_run_id}"
        invocation = {
            "taskId": task_id,
            "taskRunId": task_run_id,
            "tokenRef": TOKEN_REF,
            "traceparent": "",
        }
        self.statuses[arn] = "RUNNING"
        try:
            self._walk(self.definition, invocation, context, execution["states"])
        except StatesError as e:
            execution.update(status="FAILED", error=e.error, cause=e.cause)
        self.statuses[arn] = execution["status"]
        return execution

    def outcome(self, execution):
        """The execution's runs/<runId>/outcome.json."""
        key = f"runs/{execution['runId']}/outcome.json"
        return json.loads(self.s3.objects[(RESULTS, key)]["body"])

    def _walk(self, machine, data, context, entered):
        name = machine["StartAt"]
        while True:
            state = machine["States"][name]
            entered.append(name)
            kind = state["Type"]
            unsupported = set(state) - FIELDS[kind] - {"Next", "End"}
            assert not unsupported, f"{name}: the walker does not run {unsupported}"
            if kind == "Succeed":
                return data
            if kind == "Fail":
                raise StatesError(state["Error"], path_value(state["CausePath"], data, context))
            if kind == "Choice":
                name = choose(state, data)
                continue
            try:
                if kind == "Task":
                    result = self._task(name, state, data, context)
                else:
                    result = self._map(state, data, context)
            except StatesError as e:
                catcher = next(
                    (
                        c
                        for c in state.get("Catch", [])
                        if {"States.ALL", e.error} & set(c["ErrorEquals"])
                    ),
                    None,
                )
                if catcher is None:
                    raise
                data = with_result(
                    data, catcher["ResultPath"], {"Error": e.error, "Cause": e.cause}
                )
                name = catcher["Next"]
                continue
            data = with_result(data, state.get("ResultPath", "$"), result)
            if state.get("End"):
                return data
            name = state["Next"]

    def _task(self, name, state, data, context):
        payload = render(state["Parameters"], data, context) if "Parameters" in state else data
        result = self._invoke(name, state["Resource"], payload)
        if "ResultSelector" in state:
            result = render(state["ResultSelector"], result, context)
        return result

    def _invoke(self, name, handler, payload):
        """A Lambda invocation: JSON in and out, and an exception the task's error."""
        module, _, function = handler.partition(".")
        # Each function runs in its own processes, each Map batch in the same one here
        task_run._reported = self._processes.setdefault(handler, {})
        try:
            if name in self.failing:
                raise RuntimeError(f"{name} failed")
            result = getattr(importlib.import_module(module), function)(
                json.loads(json.dumps(payload)), None
            )
        except AssertionError:
            raise  # a fake's: the Lambda code has no assert
        except Exception as e:
            cause = {"errorMessage": str(e), "errorType": type(e).__name__}
            raise StatesError(type(e).__name__, json.dumps(cause)) from e
        return json.loads(json.dumps(result))

    def _map(self, state, data, context):
        """
        A Distributed Map: the JSON items that ItemReader names, each MaxItemsPerBatch of them a
        child execution with the rendered BatchInput, and ResultWriter's files of their results.
        The fixture batches' items are far under MaxInputBytesPerBatch.
        """
        reader, batcher = state["ItemReader"], state["ItemBatcher"]
        assert reader["Resource"] == "arn:aws:states:::s3:getObject"
        assert reader["ReaderConfig"] == {"InputType": "JSON"}
        assert set(batcher) == {"MaxItemsPerBatch", "MaxInputBytesPerBatch", "BatchInput"}
        items = json.loads(
            self.s3.get_object(**render(reader["Parameters"], data, context))["Body"].read()
        )
        batch_input = render(batcher["BatchInput"], data, context)
        size = batcher["MaxItemsPerBatch"]
        records, failed_items = {"SUCCEEDED": [], "FAILED": []}, 0
        for start in range(0, len(items), size):
            child = {"Items": items[start : start + size], "BatchInput": batch_input}
            record = {"Input": json.dumps(child)}
            try:
                output = self._walk(state["ItemProcessor"], child, context, [])
                records["SUCCEEDED"].append(
                    {"Status": "SUCCEEDED", **record, "Output": json.dumps(output)}
                )
            except StatesError as e:
                failed_items += len(child["Items"])
                records["FAILED"].append(
                    {"Status": "FAILED", **record, "Error": e.error, "Cause": e.cause}
                )

        writer = state["ResultWriter"]
        assert writer["Resource"] == "arn:aws:states:::s3:putObject"
        destination = render(writer["Parameters"], data, context)
        map_run = f"{destination['Prefix']}/{uuid.uuid4()}"
        result_files = {"SUCCEEDED": [], "FAILED": [], "PENDING": []}
        for status, batches in records.items():
            if batches:
                key, body = f"{map_run}/{status}_0.json", json.dumps(batches).encode()
                self.s3.put(destination["Bucket"], key, body)
                result_files[status].append({"Key": key, "Size": len(body)})
        manifest = {
            "DestinationBucket": destination["Bucket"],
            "MapRunArn": f"arn:aws:states:us-east-1:111111111111:mapRun:{map_run}",
            "ResultFiles": result_files,
        }
        self.s3.put(
            destination["Bucket"], f"{map_run}/manifest.json", json.dumps(manifest).encode()
        )
        if failed_items * 100 > state.get("ToleratedFailurePercentage", 0) * len(items):
            raise StatesError(
                "States.ExceedToleratedFailureThreshold",
                "The specified tolerated failure threshold was exceeded",
            )
        return {
            "MapRunArn": manifest["MapRunArn"],
            "ResultWriterDetails": {
                "Bucket": destination["Bucket"],
                "Key": f"{map_run}/manifest.json",
            },
        }


# ---------- Synapse


class PipelineSynapse(FakeSynapse):
    """
    The Synapse of every stage: FakeSynapse's entities, file handles and activities, and what
    report.py publishes (record sets, uploads and messages).
    """

    def __init__(self):
        super().__init__()
        self.uploads = {}  # file handle ID → the text uploaded to Synapse's own storage
        self.record_sets = {}  # ID → the kwargs each version was stored with
        self.messages = []  # the body of each POST /message

    async def rest_post_async(self, uri, body=None, endpoint=None, retry_policy=None):
        if uri != "/message":
            return await super().rest_post_async(uri, body=body, endpoint=endpoint)
        self.messages.append(json.loads(body))
        return {"id": str(len(self.messages))}

    def restGET(self, uri):
        if uri.startswith("/curation/") or uri.endswith("/generatedBy"):
            return super().restGET(uri)
        activity_id = uri.removeprefix("/activity/").removesuffix("/generated?limit=1")
        assert uri == f"/activity/{activity_id}/generated?limit=1"
        generated = [
            {"targetId": entity_id, "targetVersionNumber": version}
            for (entity_id, version), generator in self.generated_by.items()
            if generator == activity_id
        ]
        return {"results": generated[:1]}

    def restDELETE(self, uri):
        activity_id = uri.removeprefix("/activity/")
        assert uri == f"/activity/{activity_id}"
        del self.activities[activity_id]

    def entity(self, path):
        """The entity at a path under the project, or None."""
        entity = {"id": PROJECT_ID}
        for name in path.strip("/").split("/"):
            entity = self.entities.get((entity["id"], name))
            if entity is None:
                return None
        return entity

    def report(self, batch_id):
        """The rows of the batch's report (its RecordSet's latest CSV), by relativePath."""
        record_set = self.entity(f"intake-reports/intake-report {SOURCE} {batch_id}")
        text = self.uploads[self.record_sets[record_set["id"]][-1]["data_file_handle_id"]]
        rows = csv.DictReader(io.StringIO(text), escapechar="\\", doublequote=False)
        return {row["relativePath"]: row for row in rows}


async def fake_upload(syn, text, **kwargs):
    """multipart_upload_string_async: the text, stored in Synapse; its file handle ID."""
    file_handle_id = f"fh{len(syn.uploads) + 1}"
    syn.uploads[file_handle_id] = text
    return file_handle_id


class FakeSecrets:
    def get_secret_value(self, SecretId):
        return {"SecretString": json.dumps({"access_token": f"pat-{SecretId}"})}


@pytest.fixture
def pipeline(definition, monkeypatch, validator):
    """The pipeline, each Lambda module's AWS and Synapse clients patched to the fakes."""
    s3, syn = FakeS3(), PipelineSynapse()
    _World.current = syn
    # What the apply executor sets up: the data manager's project, its storage location on the
    # bucket (not STS), its data, submissions and intake-reports folders, and its Upload Task
    syn.entities[(None, PROJECT)] = {
        "id": PROJECT_ID,
        "type": "project",
        "created_by": DATA_MANAGER,
    }
    syn.locations[42] = {"bucket": BUCKET, "type": StorageLocationType.EXTERNAL_S3, "sts": False}
    syn.readable.add(42)
    for name in (DATA.rstrip("/"), SUBMISSIONS, "intake-reports"):
        syn.entities[(PROJECT_ID, name)] = {"id": syn.new_id(), "type": "folder"}
    syn.task = upload_task(
        1,
        PROJECT_ID,
        run_as=DATA_MANAGER,
        location_id=42,
        folders=[syn.entity(name)["id"] for name in (DATA, SUBMISSIONS, "intake-reports")],
        source_id=SOURCE,
    )
    pipeline = Pipeline(definition, s3, syn)
    # Synapse's run API, as task_run calls it with the run's token: each status and completion
    pipeline.run_api = SynapseServer({}, access_token=f"pat-{TOKEN_REF}")
    monkeypatch.setattr(urllib.request, "urlopen", pipeline.run_api.urlopen)

    for module in (prepare, finalize):
        monkeypatch.setattr(module, "s3", s3)
    monkeypatch.setattr(prepare, "sfn", pipeline)
    monkeypatch.setattr(task_run, "secrets", FakeSecrets())
    # Prepare's client and sync's (Finalize's too) are both synapseclient.Synapse
    monkeypatch.setattr(sync.synapseclient, "Synapse", lambda **_: syn)
    for module in (prepare, indexer, report):
        monkeypatch.setattr(module, "find_entity_id", fake_find_entity_id)
    for name, fake in [
        ("Project", FakeProject),
        ("StorageLocation", FakeStorageLocation),
        ("File", FakeFile),
        ("Folder", FakeFolder),
    ]:
        monkeypatch.setattr(prepare, name, fake)
    for name, fake in [("Folder", FakeFolder), ("File", FakeFile)]:
        monkeypatch.setattr(indexer, name, fake)
    for name, fake in [
        ("Folder", FakeFolder),
        ("RecordSet", FakeRecordSet),
        ("multipart_upload_string_async", fake_upload),
    ]:
        monkeypatch.setattr(report, name, fake)
    sync._clients.clear()
    indexer.folder_ids.clear()
    yield pipeline
    _World.current = None
    sync._clients.clear()
    indexer.folder_ids.clear()


def results(outcome):
    """{relativePath: (status, message)} of the outcome's rows."""
    return {row["relativePath"]: (row["status"], row["message"]) for row in outcome["rows"]}


def as_synapse(annotations):
    """Annotations as Synapse returns them: each value a list."""
    return {k: v if isinstance(v, list) else [v] for k, v in annotations.items()}


def locks(pipeline):
    """The batch locks in the results bucket."""
    return [key for bucket, key in pipeline.s3.objects if key.startswith("locks/")]


# ---------- scenarios


def test_a_new_batch_registers_every_file_and_publishes_its_report(pipeline):
    sidecar, files = BATCHES["good"]
    submission = pipeline.upload("good")

    execution = pipeline.run(submission)

    assert execution["status"] == "SUCCEEDED"
    assert execution["states"] == [
        "Prepare",
        "CheckBusy",
        "ResolveStorage",
        "CheckRejected",
        "SyncFiles",
        "Finalize",
        "CheckOutcome",
        "Synced",
    ]
    outcome = pipeline.outcome(execution)
    assert (outcome["outcome"], outcome["submittedBy"]) == ("SUCCEEDED", UPLOADER)
    assert results(outcome) == {path: ("REGISTERED", "created") for path in files}

    syn = pipeline.syn
    activity_id = outcome["activityId"]
    # The run's provenance used the sidecar version it read, in the submissions folder
    assert syn.activities[activity_id]["used"][0]["reference"] == {
        "targetId": submission["sidecarEntityId"],
        "targetVersionNumber": submission["versionNumber"],
    }
    # Every stage logged in with the run's token; Prepare never read the bucket
    assert set(syn.logins) == {f"pat-{TOKEN_REF}"}
    assert not [k for b, k in pipeline.s3.objects if b == BUCKET and k.endswith("_sidecar.json")]
    attribution = {
        "sourceId": SOURCE,
        "batchId": BATCH,
        "contributorId": CONTRIBUTOR,
        "sidecarId": sidecar["@id"],
        "sidecarVersion": receipt.SUPPORTED_VERSION,
        "submittedBy": UPLOADER,
    }
    for row in outcome["rows"]:
        entity = syn.entity(DATA + PREFIX + row["relativePath"])
        assert row["entityId"] == f"{entity['id']}.1"
        assert entity["annotations"] == as_synapse({**row["annotations"], **attribution})
        assert syn.generated_by[(entity["id"], 1)] == activity_id
    # The sidecar's item, and the file set whose hasPart lists it
    assert (
        syn.entity(DATA + PREFIX + PATIENTS)["annotations"].items()
        >= {
            "resourceType": ["Patient"],
            "recordCount": [30],
            "fileSetId": ["fhir_bulk_export"],
            "conformsTo": ["http://hl7.org/fhir/R4"],
        }.items()
    )

    rows = syn.report(BATCH)
    assert {path: row["status"] for path, row in rows.items()} == dict.fromkeys(files, "REGISTERED")
    assert rows[PATIENTS]["resourceType"] == "Patient"

    (message,) = syn.messages
    assert message["recipients"] == NOTIFY["success"]
    assert message["subject"] == "RAPID intake: succeeded"
    assert f"Run ID: {execution['runId']}" in syn.uploads[message["fileHandleId"]]
    assert locks(pipeline) == []
    # The run's progress as each stage starts, and once Prepare is done. ResolveStorage reports
    # the files to register, and so does the Map's first batch, with the itemCount the Map passes
    # each batch; the second (SYNC.files_per_batch is 2) starts in the same process within
    # task_run.HEARTBEAT_SECONDS, so it does not. Then the outcome, with its CSV
    assert [(s["progress"], s["message"]) for _, s in pipeline.run_api.statuses] == [
        (0, "preparing: checking the sidecar and its folder"),
        (10, f"prepared: {len(files)} files"),
        (50, f"registering {len(files)} files"),
        (50, f"registering {len(files)} files"),
        (90, "publishing the report"),
    ]
    assert pipeline.run_api.completions == [
        (
            execution["run"],
            {"outcome": "SUCCEEDED", "resultFileHandleId": outcome["published"]["fileHandleId"]},
        )
    ]


def test_the_same_batch_again_writes_no_file_and_deletes_its_unused_activity(pipeline):
    syn = pipeline.syn
    first = pipeline.outcome(pipeline.run(pipeline.upload("good")))
    writes = (syn.file_stores, len(syn.handles), len(syn.links))

    again = pipeline.outcome(pipeline.run(pipeline.upload("good")))

    assert again["outcome"] == "SUCCEEDED"
    assert results(again) == {path: ("REGISTERED", "unchanged") for path in BATCHES["good"][1]}
    assert (syn.file_stores, len(syn.handles), len(syn.links)) == writes
    # No file links to the second run's activity; the first run's files still link to theirs
    assert again["activityId"] not in syn.activities
    assert first["activityId"] in syn.activities


@pytest.mark.parametrize(
    "sidecar, reason",
    [
        # A contributor sends the batch's sidecar again with a typo in its sourceId
        ({**BATCHES["good"][0], "sourceId": "src-09"}, "`sourceId` `src-09`"),
        # or with one file's metadata corrected: an accepted sidecar cannot change
        (BATCHES["reject-sidecar-changed"][0], "differs from the one first accepted"),
    ],
    ids=["typo", "corrected"],
)
def test_a_rejected_sidecar_over_a_registered_batch_leaves_its_report_and_files(
    pipeline, sidecar, reason
):
    syn = pipeline.syn
    first = pipeline.outcome(pipeline.run(pipeline.upload("good")))
    report_versions = {k: len(v) for k, v in syn.record_sets.items()}
    registered = {path: syn.entity(DATA + PREFIX + path) for path in BATCHES["good"][1]}
    before = deepcopy(registered)

    rejected = pipeline.outcome(pipeline.run(pipeline.upload("good", sidecar=sidecar, files={})))

    assert (rejected["outcome"], rejected["rejected"]) == ("SUCCEEDED_WITH_FINDINGS", True)
    # Its report is the folder's, and the batch's own report gains no version
    assert rejected["batchId"] == "_" + PREFIX.rstrip("/").replace("/", "_")
    assert reason in syn.report(rejected["batchId"])["_sidecar.json"]["message"]
    assert all(len(syn.record_sets[k]) == n for k, n in report_versions.items())
    # Each file keeps its ID, versions and annotations
    assert {path: syn.entity(DATA + PREFIX + path) for path in registered} == before
    # and its provenance still names the sidecar its run read, now an earlier version of the
    # submitted file
    reference = syn.activities[first["activityId"]]["used"][0]["reference"]
    entity = syn.by_id(reference["targetId"])
    assert entity["versions"] == reference["targetVersionNumber"] + 1
    read = syn.handles[entity["history"][reference["targetVersionNumber"]]["handle_id"]]
    assert json.loads(read["body"]) == BATCHES["good"][0]


def test_a_batch_resumed_by_someone_else_keeps_its_first_uploader(pipeline):
    first = pipeline.upload("good")
    pipeline.run(first)

    # Another user sends the same sidecar again, e.g. to resume the batch after a failure:
    # Synapse keeps the same bytes as the same version, and the new run is that user's
    again = pipeline.upload("good", files={}, uploader="7000123")
    resumed = pipeline.outcome(pipeline.run(again))

    assert again == first
    assert resumed["submittedBy"] == "7000123"
    assert results(resumed) == {path: ("REGISTERED", "unchanged") for path in BATCHES["good"][1]}
    assert {
        pipeline.syn.entity(DATA + PREFIX + path)["annotations"]["submittedBy"][0]
        for path in BATCHES["good"][1]
    } == {UPLOADER}


def test_a_missing_file_is_reported_then_registers_once_uploaded(pipeline):
    name = "files-missing"
    sidecar, files = BATCHES[name]
    batch_id = sidecar["batchId"]
    assert hashlib.md5(LABS_CONTENT).hexdigest() == make_fixtures.item(BATCHES[name], LABS)["md5"]

    first = pipeline.outcome(pipeline.run(pipeline.upload(name)))

    assert first["outcome"] == "SUCCEEDED_WITH_FINDINGS"
    assert results(first) == {
        LABS: ("MISSING", "not in S3"),
        **{path: ("REGISTERED", "created") for path in files},
    }
    assert pipeline.syn.report(batch_id)[LABS]["status"] == "MISSING"
    assert pipeline.syn.entity(DATA + folder(name) + LABS) is None

    # The missing file, then the same sidecar again
    second = pipeline.outcome(pipeline.run(pipeline.upload(name, files={LABS: LABS_CONTENT})))

    assert second["outcome"] == "SUCCEEDED"
    assert results(second) == {
        LABS: ("REGISTERED", "created"),
        **{path: ("REGISTERED", "unchanged") for path in files},
    }
    assert pipeline.syn.report(batch_id)[LABS]["status"] == "REGISTERED"


def test_a_file_added_by_hand_to_the_batchs_synapse_folder_is_orphaned_and_kept(pipeline):
    syn = pipeline.syn
    pipeline.run(pipeline.upload("good"))
    docs = syn.entity(DATA + PREFIX + "docs")
    notes = {"id": syn.new_id(), "type": "file", "handle_id": None, "versions": 1}
    syn.entities[(docs["id"], "curator-notes.txt")] = notes

    # The same sidecar again, as after a failed run
    outcome = pipeline.outcome(pipeline.run(pipeline.upload("good", files={})))

    assert outcome["outcome"] == "SUCCEEDED_WITH_FINDINGS"
    assert results(outcome) == {
        PATIENTS: ("REGISTERED", "unchanged"),
        VISITS: ("REGISTERED", "unchanged"),
        README: ("REGISTERED", "unchanged"),
        "docs/curator-notes.txt": ("ORPHANED", report.ORPHANED),
    }
    (orphaned,) = [row for row in outcome["rows"] if row["status"] == "ORPHANED"]
    assert orphaned["entityId"] == f"{notes['id']}.1"
    assert syn.report(BATCH)["docs/curator-notes.txt"]["status"] == "ORPHANED"
    # Reported, never deleted
    assert syn.entity(DATA + PREFIX + "docs/curator-notes.txt")["id"] == notes["id"]


@pytest.mark.parametrize(
    "earlier, name, reason",
    [
        ([], "reject-invalid-json", "not valid JSON"),
        # Not at the RDDC batch location, <sourceId>/<batchId>/, after another batch's run
        (["good"], "reject-folder", "a batch's folder is its sourceId, then its batchId"),
    ],
)
def test_a_rejected_batch_registers_nothing_and_its_report_says_why(
    pipeline, earlier, name, reason
):
    for batch in earlier:
        pipeline.run(pipeline.upload(batch))
    syn = pipeline.syn
    report_versions = {k: len(v) for k, v in syn.record_sets.items()}
    syn.messages.clear()
    # A rejected sidecar's report is named after its folder: an unreadable one names none, so
    # its folder is the bucket's root
    batch_id = "_" + folder(name).rstrip("/").replace("/", "_")
    if name == "reject-invalid-json":
        batch_id = "_root"

    execution = pipeline.run(pipeline.upload(name))

    assert execution["status"] == "SUCCEEDED"
    assert execution["states"] == [
        "Prepare",
        "CheckBusy",
        "ResolveStorage",
        "CheckRejected",
        "Finalize",
        "CheckOutcome",
        "Synced",
    ]
    outcome = pipeline.outcome(execution)
    assert (outcome["outcome"], outcome["rejected"]) == ("SUCCEEDED_WITH_FINDINGS", True)
    # Not SUCCEEDED, so Synapse starts no next task for it
    assert pipeline.run_api.completions[-1][1]["outcome"] == "SUCCEEDED_WITH_FINDINGS"
    assert outcome["batchId"] == batch_id
    rows = syn.report(batch_id)
    assert rows["_sidecar.json"]["status"] == "ERROR"
    assert reason in rows["_sidecar.json"]["message"]
    for path, row in rows.items():
        if path != "_sidecar.json":
            assert (row["status"], row["message"]) == ("ERROR", prepare.REJECTED)
    assert syn.entity(DATA + folder(name)) is None
    # Another folder's report of the batchId is untouched
    assert all(len(syn.record_sets[k]) == n for k, n in report_versions.items())
    (message,) = syn.messages
    assert message["recipients"] == [
        *NOTIFY["contributors"],
        *NOTIFY["failure"],
        *NOTIFY["success"],
    ]
    assert locks(pipeline) == []


def test_a_run_while_another_holds_the_batch_lock_is_turned_away(pipeline, monkeypatch):
    turned_away = []
    resolve_storage = sync.resolve_storage

    def invoke_again_then_resolve(event, context):
        assert locks(pipeline) == [LOCK]
        turned_away.append(pipeline.run(pipeline.upload("good")))
        return resolve_storage(event, context)

    monkeypatch.setattr(sync, "resolve_storage", invoke_again_then_resolve)

    first = pipeline.run(pipeline.upload("good"))

    (second,) = turned_away
    assert second["status"] == "SUCCEEDED"
    assert second["states"] == ["Prepare", "CheckBusy", "BatchBusy"]
    assert not [k for b, k in pipeline.s3.objects if k.startswith(f"runs/{second['runId']}/")]
    assert pipeline.outcome(first)["outcome"] == "SUCCEEDED"
    (versions,) = pipeline.syn.record_sets.values()
    assert len(versions) == 1
    assert locks(pipeline) == []


@pytest.mark.parametrize(
    "state",
    [
        # The run's activity: Finalize still reports, to the task's report folder
        "ResolveStorage",
        # A batch of the Map: the Map fails
        "SyncFile",
    ],
)
def test_a_caught_error_still_reaches_finalize_which_records_it_and_releases_the_lock(
    pipeline, state
):
    pipeline.failing.add(state)

    execution = pipeline.run(pipeline.upload("good"))

    assert (execution["status"], execution["error"]) == ("FAILED", "SyncFailed")
    assert execution["states"][-3:] == ["Finalize", "CheckOutcome", "Failed"]
    outcome = pipeline.outcome(execution)
    assert outcome["outcome"] == "FAILED"
    assert execution["cause"] == outcome["cause"]
    assert f"RuntimeError: {state} failed" in outcome["cause"]
    assert all(row["status"] == "ERROR" for row in outcome["rows"])
    syn = pipeline.syn
    assert set(syn.report(BATCH)) == set(BATCHES["good"][1])
    (message,) = syn.messages
    assert message["recipients"] == NOTIFY["failure"]
    assert pipeline.run_api.completions == [
        (
            execution["run"],
            {"outcome": "FAILED", "resultFileHandleId": outcome["published"]["fileHandleId"]},
        )
    ]
    assert locks(pipeline) == []


def test_a_submission_outside_the_submissions_folder_fails_the_run_at_prepare(pipeline):
    # A file elsewhere in the project, which an invocation could name
    syn = pipeline.syn
    submission = syn.submit(PROJECT_ID, receipt.SIDECAR_SUFFIX, b"{}", UPLOADER)

    execution = pipeline.run(submission)

    # Not caught: there is no batch to report on, and nothing is locked or written
    assert (execution["status"], execution["error"]) == ("FAILED", "InvalidSidecarError")
    assert execution["states"] == ["Prepare"]
    assert not [k for b, k in pipeline.s3.objects if b == RESULTS]
    assert syn.record_sets == {} and syn.messages == []
