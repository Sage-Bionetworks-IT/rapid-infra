"""
Batches through the whole pipeline: the state machine that modules/sync-pipeline plans
(tests/sync_pipeline.tftest.hcl), walked in process, each Task state running its function's real
handler with its planned environment. One FakeS3 holds the provider and results buckets, and
Prepare checks each sidecar with the pinned validator. Synapse is faked where sync.py and
finalize.py call it, as test_sync.py and test_finalize.py fake it.
"""

import importlib
import itertools
import json
import os
from copy import deepcopy
from types import SimpleNamespace
from unittest import mock

import pytest

import finalize
import prepare
import sync
import uploader
from tests.unit.fakes import FakeS3, client_error
from tests.unit.test_prepare import CONFIG, PREFIX, SIDECAR, FakeSSM, batch  # noqa: F401
from tests.unit.test_tofu import _test_plans
from tests.unit.test_uploader import STS_ARN, FakeLogs, _event

RESULTS = os.environ["RESULTS_BUCKET"]
LOCK = (RESULTS, f"locks/provider-a/{PREFIX}lock.json")
STARTED = "2026-12-17T10:00:00.000Z"
REQUEST = "REQ1"


@pytest.fixture(scope="module")
def machine():
    """The planned state machine definition, and each function's handler and environment by ARN."""
    plan = _test_plans("tests/sync_pipeline.tftest.hcl")[
        "a_run_maps_over_the_files_prepare_lists_then_finalizes"
    ]
    resources = plan["planned_values"]["root_module"]["resources"]
    functions = {
        f"arn:aws:lambda:us-east-1:111111111111:function:{r['values']['function_name']}": (
            r["values"]["handler"],
            r["values"]["environment"][0]["variables"],
        )
        for r in resources
        if r["type"] == "aws_lambda_function"
    }
    (definition,) = [
        r["values"]["definition"] for r in resources if r["type"] == "aws_sfn_state_machine"
    ]
    return json.loads(definition), functions


class StatesError(Exception):
    """A state's error, as Step Functions records it: its Error and its Cause."""

    def __init__(self, error, cause):
        super().__init__(error, cause)
        self.error, self.cause = error, cause


# The fields of each state type that the walker runs. Retry is ignored: a Task's error is caught
# or fails the execution at once. A Map's batches run one at a time
FIELDS = {
    "Task": {"Type", "Resource", "Parameters", "ResultPath", "Retry", "Catch"},
    "Map": {
        "Type", "ItemReader", "ItemBatcher", "ItemProcessor", "MaxConcurrency",
        "ToleratedFailurePercentage", "ResultWriter", "ResultPath", "Catch",
    },  # fmt: skip
    "Choice": {"Type", "Choices", "Default"},
    "Succeed": {"Type"},
    "Fail": {"Type", "Error", "CausePath"},
}


def path_value(path, data, context):
    """The value at a reference path, $.a.b, or $$.a.b in the context object."""
    root, *keys = path.split(".")
    value = {"$": data, "$$": context}[root]
    for key in keys:
        value = value[key]
    return value


def render(template, data, context):
    """Parameters, or a BatchInput: each "<key>.$" is its path's value."""
    return {
        key.removesuffix(".$"): path_value(value, data, context) if key.endswith(".$") else value
        for key, value in template.items()
    }


def with_result(data, path, result):
    """The state after a ResultPath of $.<key>, or $ itself."""
    if path == "$":
        return result
    return {**deepcopy(data), path.removeprefix("$."): result}


def choose(state, data):
    """The Choice state's next state: its first rule whose Variable equals its value."""
    for rule in state["Choices"]:
        (operator,) = set(rule) - {"Variable", "Next"}
        assert operator in ("BooleanEquals", "StringEquals")
        if path_value(rule["Variable"], data, {}) == rule[operator]:
            return rule["Next"]
    return state["Default"]


class Pipeline:
    """
    Executions of the state machine over the fakes. It is also Prepare's Step Functions client: an
    execution is RUNNING until its walk ends.
    """

    def __init__(self, machine, s3):
        (self.definition, self.functions), self.s3 = machine, s3
        self.statuses = {}  # execution ARN → status
        # The names of Task states whose function raises instead of running
        self.failing = set()
        self._runs = itertools.count(1)

    def describe_execution(self, executionArn):
        if executionArn not in self.statuses:
            raise client_error("ExecutionDoesNotExist")
        return {"status": self.statuses[executionArn]}

    def run(self, key=SIDECAR):
        """An execution of S3's event of the sidecar at key: its run ID, status and states."""
        run_id = f"run-{next(self._runs)}"
        arn = f"arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:{run_id}"
        context = {"Execution": {"Id": arn, "Name": run_id, "StartTime": STARTED}}
        detail = {"bucket": {"name": "provider-a"}, "object": {"key": key}, "request-id": REQUEST}
        execution = {"run_id": run_id, "states": [], "status": "SUCCEEDED"}
        self.statuses[arn] = "RUNNING"
        try:
            self._walk(self.definition, detail, context, execution["states"])
        except StatesError as e:
            execution.update(status="FAILED", error=e.error, cause=e.cause)
        self.statuses[arn] = execution["status"]
        return execution

    def outcome(self, execution):
        return self.s3.json(RESULTS, f"runs/{execution['run_id']}/outcome.json")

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
                    payload = data
                    if "Parameters" in state:
                        payload = render(state["Parameters"], data, context)
                    result = self._invoke(name, state["Resource"], payload)
                else:
                    result = self._map(state, data, context)
            except StatesError as e:
                catcher = next(
                    (c for c in state.get("Catch", []) if "States.ALL" in c["ErrorEquals"]), None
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

    def _invoke(self, name, arn, payload):
        """A Lambda invocation: JSON in and out, with its planned environment."""
        handler, environment = self.functions[arn]
        module, _, function = handler.partition(".")
        try:
            if name in self.failing:
                raise RuntimeError(f"{name} failed")
            # Each upload's CloudTrail event is in the log group before its run starts, or never
            with mock.patch.dict(os.environ, {**environment, "WAIT_SECONDS": "0"}):
                result = getattr(importlib.import_module(module), function)(
                    json.loads(json.dumps(payload)), None
                )
        except AssertionError:
            raise  # a fake's: the functions have no assert
        except Exception as e:
            cause = {"errorMessage": str(e), "errorType": type(e).__name__}
            raise StatesError(type(e).__name__, json.dumps(cause)) from e
        return json.loads(json.dumps(result))

    def _map(self, state, data, context):
        """
        A Distributed Map: ItemReader's JSON items, each MaxItemsPerBatch of them a child execution
        with the BatchInput, and ResultWriter's files of their results.
        """
        reader, batcher = state["ItemReader"], state["ItemBatcher"]
        assert reader["Resource"] == "arn:aws:states:::s3:getObject"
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
                records["SUCCEEDED"].append({**record, "Output": json.dumps(output)})
            except StatesError as e:
                failed_items += len(child["Items"])
                records["FAILED"].append({**record, "Error": e.error, "Cause": e.cause})
        destination = render(state["ResultWriter"]["Parameters"], data, context)
        map_run = f"{destination['Prefix']}/a1b2"
        files = {}
        for status, batches in records.items():
            key = f"{map_run}/{status}_0.json"
            self.s3.put_object(Bucket=destination["Bucket"], Key=key, Body=json.dumps(batches))
            files[status] = [{"Key": key}]
        manifest = json.dumps({"ResultFiles": files})
        self.s3.put_object(
            Bucket=destination["Bucket"], Key=f"{map_run}/manifest.json", Body=manifest
        )
        if failed_items * 100 > state["ToleratedFailurePercentage"] * len(items):
            raise StatesError("States.ExceedToleratedFailureThreshold", "threshold exceeded")
        return {"MapRunArn": f"arn:aws:states:us-east-1:111111111111:mapRun:{map_run}"}


@pytest.fixture
def pipeline(machine, monkeypatch, validator, batch):  # noqa: F811
    """The pipeline, with the batch in provider-a, and each function's clients the fakes."""
    s3, logs = FakeS3(batch), FakeLogs()
    logs.events = [_event({"type": "AssumedRole", "arn": STS_ARN}, REQUEST)]
    pipeline = Pipeline(machine, s3)
    pipeline.logs, pipeline.synapse = logs, {"indexed": [], "reports": [], "messages": []}
    monkeypatch.setattr(prepare, "VALIDATOR", validator)
    for module in (prepare, finalize):
        monkeypatch.setattr(module, "s3", s3)
    monkeypatch.setattr(prepare, "ssm", FakeSSM())
    monkeypatch.setattr(prepare, "sfn", pipeline)
    monkeypatch.setattr(uploader, "logs", logs)

    def index_file(syn, **kwargs):
        pipeline.synapse["indexed"].append(kwargs)
        return {"message": "created", "entityId": "syn9.1"}

    def store_report(syn, run, rows):
        pipeline.synapse["reports"].append([(r["relativePath"], r["status"]) for r in rows])
        return SimpleNamespace(id="syn7", version_number=1)

    for module in (sync, finalize):
        monkeypatch.setattr(module, "sign_in", lambda pat_secret: object())
    monkeypatch.setattr(sync, "resolve_synapse_storage", lambda syn, project, bucket: ("syn1", 42))
    monkeypatch.setattr(sync, "find_entity_id", lambda name, parent, synapse_client: "syn5")
    monkeypatch.setattr(sync, "create_activity", lambda syn, **kwargs: "act-1")
    monkeypatch.setattr(sync, "index_file", index_file)
    monkeypatch.setattr(finalize, "delete_unused_activity", lambda syn, activity_id: None)
    monkeypatch.setattr(finalize.report, "store_report", store_report)
    monkeypatch.setattr(
        finalize.report,
        "send_message",
        lambda syn, run, outcome, record_set_id: pipeline.synapse["messages"].append(outcome),
    )
    return pipeline


def _statuses(outcome):
    return {row["relativePath"]: row["status"] for row in outcome["rows"]}


def test_a_valid_batch_registers_every_file_as_its_uploader_and_releases_the_lock(pipeline, capsys):
    execution = pipeline.run()
    assert execution["states"] == [
        "Prepare", "CheckBusy", "ResolveStorage", "CheckRejected", "WaitForSubmitter",
        "SyncFiles", "Finalize", "CheckOutcome", "Synced",
    ]  # fmt: skip
    outcome = pipeline.outcome(execution)
    assert _statuses(outcome) == {"README.md": "REGISTERED", "docs/dictionary.csv": "REGISTERED"}
    assert (outcome["outcome"], outcome["uploader"], outcome["submitted_by"]) == (
        "SUCCEEDED", "SYNAPSE_STS", "7000001",
    )  # fmt: skip
    assert [f["annotations"]["submittedBy"] for f in pipeline.synapse["indexed"]] == ["7000001"] * 2
    assert pipeline.synapse["messages"] == ["SUCCEEDED"]
    assert LOCK not in pipeline.s3.objects
    line = json.loads(capsys.readouterr().out)
    assert (line["event"], line["run_id"], line["Outcome"], line["Files"]) == (
        "run_finalized", "run-1", "SUCCEEDED", 2,
    )  # fmt: skip


def test_a_rejected_batch_registers_nothing_and_reports_every_issue(pipeline):
    sidecar = pipeline.s3.json("provider-a", SIDECAR)
    pipeline.s3.objects[("provider-a", SIDECAR)] = json.dumps(
        {**sidecar, "batchId": "b02"}
    ).encode()
    execution = pipeline.run()
    assert execution["states"][-4:] == ["CheckRejected", "Finalize", "CheckOutcome", "Synced"]
    outcome = pipeline.outcome(execution)
    assert (outcome["outcome"], outcome["uploader"]) == ("SUCCEEDED_WITH_FINDINGS", "NOT_CHECKED")
    assert set(_statuses(outcome).values()) == {"ERROR"}
    assert pipeline.synapse["indexed"] == []


def test_a_batch_another_running_run_holds_ends_the_run_at_once(pipeline):
    holder = "arn:aws:states:us-east-1:111111111111:execution:rapid-test-sync:run-0"
    pipeline.statuses[holder] = "RUNNING"
    pipeline.s3.objects[LOCK] = json.dumps({"execution_arn": holder}).encode()
    execution = pipeline.run()
    assert execution["states"] == ["Prepare", "CheckBusy", "BatchBusy"]
    assert not any(key.endswith("outcome.json") for _, key in pipeline.s3.objects)


@pytest.mark.parametrize("stage", ["ResolveStorage", "WaitForSubmitter", "SyncFile"])
def test_a_caught_error_at_any_stage_fails_the_run_with_finalizes_cause(pipeline, stage):
    pipeline.failing.add(stage)
    execution = pipeline.run()
    assert execution["states"][-3:] == ["Finalize", "CheckOutcome", "Failed"]
    outcome = pipeline.outcome(execution)
    assert (execution["error"], execution["cause"]) == ("SyncFailed", outcome["cause"])
    caught = "States.ExceedToleratedFailureThreshold" if stage == "SyncFile" else "RuntimeError"
    assert outcome["cause"].startswith(caught)
    # A run without storage has no project to report to
    assert len(pipeline.synapse["reports"]) == (stage != "ResolveStorage")
    assert LOCK not in pipeline.s3.objects


def test_an_unknown_uploader_is_a_finding_on_the_sidecars_row(pipeline):
    pipeline.logs.events = []
    outcome = pipeline.outcome(pipeline.run())
    assert (outcome["outcome"], outcome["uploader"]) == ("SUCCEEDED_WITH_FINDINGS", "NO_RECORD")
    assert _statuses(outcome)["_sidecar.json"] == "UPLOADER_UNKNOWN"
    assert "submittedBy" not in pipeline.synapse["indexed"][0]["annotations"]
