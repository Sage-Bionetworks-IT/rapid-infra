"""
The apply executor's one state (rapid-infra-apply): apply a bucket's synapseformation template
(src/synapse_template.synapseformation_template) to Synapse, as the bucket's data manager, with
the run's token, then complete the run.

Input:  {"invocation": {"taskId", "taskRunId", "tokenRef", "traceparent"}, "runId",
         "executionArn", "startTime",
         "projects": {<bucket>: {"dataManagerId", "template"}}}
Output: {"outcome": "SUCCEEDED", "projectId", "changes": {<op>: count}, "seconds"}
Raises ApplyError, which the state machine does not retry, for anything a retry cannot fix; a
run that raises is completed FAILED by Cleanup.

1. The run's task, read from Synapse with the run's access token (GET /curation/task/{taskId}/
   run/{taskRunId}), is a bucket's config task, which the data manager started
   (tools/data_manager.py): its dataType is config:<bucket_name>. The token's user
   (GET /userProfile) must be the bucket's data manager. The project's Upload Task is not
   applied here: Synapse saves its runAsPrincipalId only with the user's own credentials.
2. The template is applied as the bucket's stack, <environment>-<bucket>, in PULUMI_BACKEND_URL
   with its secrets under PULUMI_SECRETS_PROVIDER, the way every project is applied
   (src/synapse_stack.py): `up`, which refreshes first so whatever changed by hand (a principal
   shared outside config) is put back; then the check that Synapse matches the template; then
   the check that the stack's state holds no trace of the token. The token reaches
   synapseformation only through the environment, with SYNAPSEFORMATION_REQUIRE_TOKEN.
3. The run is completed SUCCEEDED in Synapse, which revokes its tokens.

Until then, from the start, the run reports `applying the project's template` to Synapse every
task_run.HEARTBEAT_SECONDS, so that Synapse never finds it quiet while Pulumi works.

Each Pulumi resource operation is an event on the apply span. The apply_finished line, which the
dashboard reads, gives the outcome, the project and the operations by kind.
"""

import json
import logging
import os
import time
from collections import Counter

from opentelemetry import trace
from pulumi import automation as auto

import synapse_stack
import task_run
import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("apply")

# A bucket's config task, whose run applies its project, has the dataType config:<bucket_name>
CONFIG_TASK = "config:"


class ApplyError(Exception):
    """A config task's apply cannot proceed; a retry will not help until it is fixed."""


@telemetry.traced("apply")
def handler(event, _context):
    started = time.monotonic()
    invocation = event["invocation"]
    task_id = invocation["taskId"]
    line = {"event": "apply_finished", "taskId": task_id, "runId": event["runId"]}
    try:
        result = _apply(event, invocation, task_id)
    except Exception as e:
        logger.error(
            json.dumps(
                {
                    **line,
                    "outcome": "FAILED",
                    "seconds": round(time.monotonic() - started, 1),
                    "cause": telemetry.error_text(e),
                }
            )
        )
        raise
    result["seconds"] = round(time.monotonic() - started, 1)
    logger.info(json.dumps({**line, **result}))
    return result


def _apply(event: dict, invocation: dict, task_id: str) -> dict:
    token = task_run.tokens(invocation["tokenRef"])["access_token"]
    run_id = invocation["taskRunId"]
    with task_run.heartbeat(token, task_id, run_id, 50, "applying the project's template"):
        result = _apply_template(event, token, task_id, run_id)
    task_run.complete(token, task_id, run_id, "SUCCEEDED")
    return result


def _apply_template(event: dict, token: str, task_id: str, run_id) -> dict:
    span = trace.get_current_span()
    run_path = task_run.path(task_id, run_id)
    data_type = task_run.synapse(token, "GET", run_path)["task"]["dataType"]
    bucket = data_type.removeprefix(CONFIG_TASK) if data_type.startswith(CONFIG_TASK) else None
    project = event["projects"].get(bucket)
    if project is None:
        raise ApplyError(f"task {task_id} is not the config task of a bucket of this environment")
    user = str(task_run.synapse(token, "GET", "/userProfile")["ownerId"])
    if user != project["dataManagerId"]:
        raise ApplyError(f"the run's user is not {bucket}'s data manager")

    environment = os.environ.get("ENVIRONMENT", "env")
    span.set_attributes({"rapid.bucket": bucket, "pulumi.stack": f"{environment}-{bucket}"})
    project_stack = synapse_stack.stack(
        environment,
        bucket,
        project["template"],
        endpoint=task_run.SYNAPSE,
        backend_url=os.environ["PULUMI_BACKEND_URL"],
        secrets_provider=os.environ["PULUMI_SECRETS_PROVIDER"],
        work_dir=f"/tmp/apply/{environment}-{bucket}",
        pulumi_home=os.environ.get("PULUMI_HOME", "/tmp/pulumi-home"),
    )
    operations = Counter()

    def on_event(engine_event):
        step = engine_event.resource_pre_event
        if step and step.metadata.op.value not in ("same", "read"):
            operations[step.metadata.op.value] += 1
            span.add_event(
                "pulumi " + step.metadata.op.value,
                {
                    "pulumi.type": step.metadata.type,
                    "pulumi.name": step.metadata.urn.rsplit("::", 1)[-1],
                },
            )

    try:
        up = synapse_stack.apply(
            project_stack,
            token,
            task_run.SYNAPSE,
            on_event=on_event,
            on_output=_log_output,
            step=telemetry.tracer.start_as_current_span,
        )
    except synapse_stack.StateHoldsToken:
        raise ApplyError("the stack's state holds the run's token") from None

    project_id = (up.outputs.get("project") or auto.OutputValue(None, False)).value
    span.set_attributes(
        {
            "rapid.project.id": str(project_id),
            **{f"pulumi.ops.{op}": n for op, n in operations.items()},
        }
    )
    return {"outcome": "SUCCEEDED", "projectId": project_id, "changes": dict(operations)}


def _log_output(text: str) -> None:
    """Pulumi's progress lines: resource names and operations, never a value."""
    if text.strip():
        logger.info(json.dumps({"event": "pulumi", "line": text.rstrip()[:300]}))
