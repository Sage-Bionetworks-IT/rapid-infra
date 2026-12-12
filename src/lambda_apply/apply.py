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
2. The template is applied with the Pulumi Automation API: one stack per project,
   <environment>-<bucket>, in PULUMI_BACKEND_URL with its secrets under PULUMI_SECRETS_PROVIDER.
   `up` refreshes first, so whatever changed by hand (a principal shared outside config) is put
   back. The token reaches synapseformation only through this process's SYNAPSE_AUTH_TOKEN,
   which its providers' process inherits with SYNAPSEFORMATION_ENDPOINT, the run's Synapse;
   SYNAPSEFORMATION_REQUIRE_TOKEN makes them refuse any other credential. The token is never a
   Pulumi input, config or output.
3. Then the check that Synapse matches the template: a refresh, then a preview, each expecting
   no changes.
4. Then the check that the stack's state holds no trace of the token.
5. The run is completed SUCCEEDED in Synapse, which revokes its tokens.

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

import task_run
import telemetry

logger = logging.getLogger()
logger.setLevel(logging.INFO)

telemetry.setup("apply")

PROJECT = "rapid-synapse"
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
    span = trace.get_current_span()
    token = task_run.tokens(invocation["tokenRef"])["access_token"]
    run_path = task_run.path(task_id, invocation["taskRunId"])
    data_type = task_run.synapse(token, "GET", run_path)["task"]["dataType"]
    bucket = data_type.removeprefix(CONFIG_TASK) if data_type.startswith(CONFIG_TASK) else None
    project = event["projects"].get(bucket)
    if project is None:
        raise ApplyError(f"task {task_id} is not the config task of a bucket of this environment")
    user = str(task_run.synapse(token, "GET", "/userProfile")["ownerId"])
    if user != project["dataManagerId"]:
        raise ApplyError(f"the run's user is not {bucket}'s data manager")

    from synapseformation.engine import build_program

    stack_name = f"{os.environ.get('ENVIRONMENT', 'env')}-{bucket}"
    span.set_attributes({"rapid.bucket": bucket, "pulumi.stack": stack_name})
    work_dir = f"/tmp/apply/{stack_name}"
    os.makedirs(work_dir, exist_ok=True)
    os.environ["SYNAPSE_AUTH_TOKEN"] = token
    os.environ["SYNAPSEFORMATION_ENDPOINT"] = task_run.SYNAPSE
    try:
        stack = auto.create_or_select_stack(
            stack_name=stack_name,
            project_name=PROJECT,
            program=build_program(project["template"]),
            opts=auto.LocalWorkspaceOptions(
                work_dir=work_dir,
                pulumi_home=os.environ.get("PULUMI_HOME", "/tmp/pulumi-home"),
                secrets_provider=os.environ["PULUMI_SECRETS_PROVIDER"],
                # The work dir is new in each container: the stack's settings are given every
                # run, not read from a Pulumi.<stack>.yaml an earlier run wrote
                stack_settings={
                    stack_name: auto.StackSettings(
                        secrets_provider=os.environ["PULUMI_SECRETS_PROVIDER"]
                    )
                },
                project_settings=auto.ProjectSettings(
                    name=PROJECT,
                    runtime="python",
                    backend=auto.ProjectBackend(url=os.environ["PULUMI_BACKEND_URL"]),
                ),
            ),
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

        with telemetry.tracer.start_as_current_span("pulumi up"):
            up = stack.up(refresh=True, on_event=on_event, on_output=_log_output)
        with telemetry.tracer.start_as_current_span("check synapse matches the template"):
            stack.refresh(expect_no_changes=True, on_output=_log_output)
            stack.preview(expect_no_changes=True, on_output=_log_output)
        with telemetry.tracer.start_as_current_span("check the state holds no token"):
            if token in json.dumps(stack.export_stack().deployment):
                raise ApplyError("the stack's state holds the run's token")
    finally:
        os.environ.pop("SYNAPSE_AUTH_TOKEN", None)
        os.environ.pop("SYNAPSEFORMATION_ENDPOINT", None)

    project_id = (up.outputs.get("project") or auto.OutputValue(None, False)).value
    span.set_attributes(
        {
            "rapid.project.id": str(project_id),
            **{f"pulumi.ops.{op}": n for op, n in operations.items()},
        }
    )
    task_run.complete(token, task_id, invocation["taskRunId"], "SUCCEEDED")
    return {"outcome": "SUCCEEDED", "projectId": project_id, "changes": dict(operations)}


def _log_output(text: str) -> None:
    """Pulumi's progress lines: resource names and operations, never a value."""
    if text.strip():
        logger.info(json.dumps({"event": "pulumi", "line": text.rstrip()[:300]}))
