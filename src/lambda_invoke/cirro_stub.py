"""
The cirro-qc-stub executor: a stand-in for Cirro's nf-synapse-delegation, which Synapse launches
for the QC task that an intake run's nextTaskTemplate created (ExternalExecutionTaskProperties).

handler: Synapse's launch, POSTed to the function URL: {"subjectToken", "input"}, with no Synapse
    ID, since a Cirro launch's parameters pass through the Cirro SaaS. It verifies the subject
    token as Invoke does (invoke.accept), may_act included, takes the run from the verified
    token's synapse_task_id and synapse_run_id, and exchanges it. Then, within the invocation,
    it reads the run context, which must name the run whose output it checks (inputTaskId,
    inputRunId), reports its progress, and completes the run SUCCEEDED. The tokens stay in this
    process's memory: no secret, no state machine. Its span is the child of the span in Synapse's
    traceparent header, as Invoke's is, and its calls to Synapse carry the run's trace.
"""

import invoke
import task_run
import telemetry


@telemetry.traced("cirro-qc-stub")
def handler(event, _context):
    return invoke.accept(event, _check, ids_in_body=False)


def _check(request: dict, _executor_id: str, tokens: dict) -> dict:
    token, task_id, run_id = tokens["access_token"], request["taskId"], request["runId"]
    context = task_run.synapse(token, "GET", task_run.path(task_id, run_id))
    properties = context["task"]["taskProperties"]
    if not (properties.get("inputTaskId") and properties.get("inputRunId")):
        raise ValueError(f"task {task_id} names no run to check")
    task_run.status(
        token,
        task_id,
        run_id,
        50,
        f"checking {request.get('input')} of run {properties['inputRunId']} of task "
        f"{properties['inputTaskId']}",
    )
    task_run.complete(token, task_id, run_id, "SUCCEEDED")
    return {"outcome": "SUCCEEDED"}
