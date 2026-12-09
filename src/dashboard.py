"""
The pipeline's CloudWatch dashboard (add_dashboard): every run together, then the run explorer.

Runs: Step Functions' executions; the run metrics (finalize.run_metrics) by outcome and status;
the run_finalized log lines; the failed, aborted and timed-out executions and each state's
durations, from Step Functions' events; files indexed per minute from the file_sync log lines.
Lambdas, Synapse and queues: each Lambda's invocations, errors, duration and throttles, and its
cold starts, memory and timeouts from its REPORT lines; the Sync function's concurrency;
synapseclient's HTTP status codes; WaitForSubmitter's duration, which is how long a run waited
for its uploader's record; both DLQs and each rule's failed invocations; and the stack's alarms.

The run explorer (src/lambda_explorer/) is a custom widget: it lists every run in the dashboard's
time range, then shows any one of them, then any one of its files.

Each log widget shows a few named columns, its long values cut to fit the widget (a row's
expansion in Logs Insights has the whole line), and never a whole log line (@message).
"""

import aws_cdk as cdk
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_events as events
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_stepfunctions as sfn
from constructs import Construct

from src.alarms import error_alarm_name

OUTCOMES = ("SUCCEEDED", "SUCCEEDED_WITH_FINDINGS", "FAILED")
# The report's statuses (README "The report"), each a run metric
STATUSES = (
    "REGISTERED",
    "MISSING",
    "SIZE_MISMATCH",
    "CHECKSUM_MISSING",
    "UNEXPECTED",
    "METADATA_MISSING",
    "ERROR",
    "ORPHANED",
)


def _short(value: str, chars: int) -> str:
    """value's first chars characters on one line, as a column that fits its widget."""
    return f'substr(replace({value}, "\\n", " "), 0, {chars})'


# Each status's count of data files in the run_finalized line, then the sidecar's own row's
# status, as "9998 REGISTERED 2 ERROR" or "3 REGISTERED + sidecar METADATA_MISSING"
_FILES_BY_STATUS = (
    "trim(concat("
    + ", ".join(f'if(ispresent({s}), concat({s}, " {s} "), "")' for s in STATUSES)
    + ', if(ispresent(sidecarStatus), concat("+ sidecar ", sidecarStatus), "")))'
)
RECENT_RUNS = [
    'filter event = "run_finalized"',
    "fields @timestamp as time, batchId as batch, concat(Outcome,"
    ' if(BatchesFailed > 0, concat(" (", BatchesFailed, " Map batches failed)"), "")) as outcome,'
    f" {_FILES_BY_STATUS} as files, round(DurationSeconds) as seconds, runId as `run ID`",
    "display time, batch, outcome, files, seconds, `run ID`",
    "sort @timestamp desc",
    "limit 100",
]
FILES_PER_MINUTE = ['filter event = "file_sync"', "stats count(*) as files by bin(1m)"]
# synapseclient's (httpx's) line per call: HTTP Request: GET <url> "HTTP/1.1 200 OK"
SYNAPSE_STATUSES = [
    'filter @message like "HTTP Request:"',
    r'parse @message /HTTP Request: \S+ \S+ "HTTP\/[0-9.]+ (?<code>\d{3})/',
    'stats count(*) as requests, sum(strcontains(code, "429")) as throttled,'
    ' sum(startsWith(code, "5")) as server_errors by bin(5m)',
]
# Lambda's REPORT line of each invocation: only a cold start's has @initDuration. Each function's
# log group is named for its construct, <Label>FunctionLogs
LAMBDA_HEALTH = [
    'filter @type = "REPORT"',
    "parse @log /-(?<lambda>[A-Za-z]+)FunctionLogs/",
    "stats count(*) as invocations, sum(ispresent(@initDuration)) as `cold starts`,"
    " round(avg(@initDuration)) as `init ms`, round(pct(@duration, 95)) as `p95 ms`,"
    " round(max(@duration)) as `max ms`,"
    " round(100 * max(@maxMemoryUsed / @memorySize)) as `max memory %`,"
    ' sum(strcontains(@message, "Status: timeout")) as timeouts by lambda',
]
# When a run's Map failed, Finalize's cause starts with the Map's error, always the same: cut it
_CAUSE = (
    'replace(details.cause, "States.ExceedToleratedFailureThreshold: The specified tolerated'
    ' failure threshold was exceeded; ", "")'
)
# Step Functions' events (every one, without inputs or outputs) name their execution. A Map
# batch is a child execution, <state machine>/<Map label>:<ID>, whose last event names its
# parent (parent_execution_arn)
FAILED_RUNS = [
    'filter type in ["ExecutionFailed", "ExecutionAborted", "ExecutionTimedOut"]'
    r" and execution_arn like /execution:[^\/:]+:[^:\/]+$/",
    "parse execution_arn /:(?<run>[^:]+)$/",
    'fields @timestamp as time, replace(type, "Execution", "") as outcome, details.error as error,'
    f" run as `run ID`, {_short(_CAUSE, 220)} as cause",
    "display time, outcome, error, `run ID`, cause",
    "sort @timestamp desc",
    "limit 100",
]
# A Map batch's states are its child execution's. A Choice, Succeed or Fail state takes no time
STAGE_DURATIONS = [
    "filter type like /^(Task|Map)State(Entered|Exited)$/",
    "fields details.name as state",
    "stats (max(@timestamp) - min(@timestamp)) / 1000 as seconds by state, execution_arn",
    "stats count(*) as times, round(pct(seconds, 50), 1) as `p50 s`,"
    " round(pct(seconds, 95), 1) as `p95 s`, round(max(seconds), 1) as `max s` by state",
    "sort `p95 s` desc",
]

ONE_RUN = """## One run
The run explorer below lists every run in the dashboard's time range: open a run by its run ID, \
then a file by its path, and go back by the links at the top. Hover over a column, label or \
badge for what it shows, and over a **?** for more."""


def add_dashboard(
    scope: Construct,
    *,
    functions: dict[str, lambda_.Function],
    state_machine: sfn.StateMachine,
    state_machine_logs: logs.ILogGroup,
    queues: dict[str, sqs.Queue],
    rules: dict[str, events.IRule],
    alarms: list[cw.IAlarm],
    metrics_namespace: str,
    environment: str,
    wait_seconds: int,
    max_concurrency: int,
    explorer: lambda_.IFunction,
) -> cw.Dashboard:
    """
    The dashboard, named for the stack. functions are the stack's Lambdas by label; alarms are
    the stack's own, to which each function's Errors alarm (LambdaErrorAlarms, added at synth)
    is added by name. wait_seconds and max_concurrency are SYNC's settings, drawn on their
    graphs. explorer is the run explorer's function.
    """
    groups = {label: fn.log_group.log_group_name for label, fn in functions.items()}
    errors_alarms = [
        cw.Alarm.from_alarm_name(
            scope, f"{label}ErrorsAlarm", error_alarm_name(fn.node.default_child)
        )
        for label, fn in functions.items()
    ]

    def run_metric(name, statistic="Sum", **dimensions):
        return cw.Metric(
            namespace=metrics_namespace,
            metric_name=name,
            dimensions_map={"Environment": environment, **dimensions},
            statistic=statistic,
            label=dimensions.get("Outcome", name),
        )

    def per_lambda(title, metric, **options):
        return cw.GraphWidget(
            title=title,
            left=[getattr(fn, metric)(label=label, **options) for label, fn in functions.items()],
            width=6,
        )

    def query(title, log_group_names, lines, width, height=6, **options):
        return cw.LogQueryWidget(
            title=title,
            log_group_names=log_group_names,
            query_lines=lines,
            width=width,
            height=height,
            **options,
        )

    state_logs = [state_machine_logs.log_group_name]

    return cw.Dashboard(
        scope,
        "Dashboard",
        dashboard_name=cdk.Stack.of(scope).stack_name,
        widgets=[
            [cw.TextWidget(markdown="## Runs", width=24, height=1)],
            [
                cw.GraphWidget(
                    title="Executions",
                    left=[
                        state_machine.metric_started(label="started"),
                        state_machine.metric_succeeded(label="succeeded"),
                        state_machine.metric_failed(label="failed"),
                        state_machine.metric_aborted(label="aborted"),
                        state_machine.metric_timed_out(label="timed out"),
                    ],
                    width=8,
                ),
                cw.GraphWidget(
                    title="Runs by outcome, and the longest run (s)",
                    left=[run_metric("Runs", Outcome=outcome) for outcome in OUTCOMES],
                    right=[run_metric("DurationSeconds", "Maximum")],
                    width=8,
                ),
                cw.AlarmStatusWidget(
                    title="Alarms", alarms=[*alarms, *errors_alarms], width=8, height=6
                ),
            ],
            [
                query(
                    "Recent runs: how each ended, its files by status and seconds",
                    [groups["Finalize"]],
                    RECENT_RUNS,
                    24,
                    9,
                )
            ],
            # From Step Functions' events, so it also lists runs that never reached Finalize
            [
                query(
                    "Failed, aborted and timed-out runs: why each stopped",
                    state_logs,
                    FAILED_RUNS,
                    24,
                    7,
                )
            ],
            [
                query(
                    "Files indexed per minute",
                    [groups["Sync"]],
                    FILES_PER_MINUTE,
                    8,
                    view=cw.LogQueryVisualizationType.LINE,
                ),
                cw.GraphWidget(
                    title="Files by status, all runs per period",
                    left=[run_metric(status) for status in STATUSES],
                    width=8,
                ),
                query(
                    "Stage durations, all runs: which stage is slow", state_logs, STAGE_DURATIONS, 8
                ),
            ],
            [cw.TextWidget(markdown="## Lambdas, Synapse and queues", width=24, height=1)],
            [
                per_lambda("Invocations", "metric_invocations"),
                per_lambda("Errors", "metric_errors"),
                per_lambda("Duration (max)", "metric_duration", statistic="Maximum"),
                per_lambda("Throttles", "metric_throttles"),
            ],
            [
                query(
                    "Cold starts, memory and timeouts: each Lambda's health",
                    list(groups.values()),
                    LAMBDA_HEALTH,
                    18,
                ),
                cw.GraphWidget(
                    title="Sync concurrency",
                    left=[
                        functions["Sync"].metric(
                            "ConcurrentExecutions", statistic=statistic, label=statistic
                        )
                        for statistic in ("Maximum", "Average")
                    ],
                    # The limit is per run: concurrent runs add up past it
                    left_annotations=[
                        cw.HorizontalAnnotation(value=max_concurrency, label="SYNC.max_concurrency")
                    ],
                    width=6,
                ),
            ],
            [
                query(
                    "Synapse HTTP status codes",
                    [groups[label] for label in ("ResolveStorage", "Sync", "Finalize")],
                    SYNAPSE_STATUSES,
                    8,
                    view=cw.LogQueryVisualizationType.LINE,
                ),
                cw.GraphWidget(
                    title="Uploader-record wait (WaitForSubmitter's duration)",
                    left=[
                        functions["WaitForSubmitter"].metric_duration(
                            statistic=statistic, label=statistic
                        )
                        for statistic in ("Average", "Maximum")
                    ],
                    left_annotations=[
                        cw.HorizontalAnnotation(
                            value=wait_seconds * 1000, label="SYNC.submitter_wait_seconds"
                        )
                    ],
                    width=8,
                ),
                cw.GraphWidget(
                    title="Rule failures and DLQ depth, and the oldest DLQ message's age (s)",
                    left=[
                        *(
                            queue.metric_approximate_number_of_messages_visible(label=label)
                            for label, queue in queues.items()
                        ),
                        # Each rule's FailedInvocations: a run start or uploader record
                        # that failed its retries, or a lost failure email
                        *(
                            cw.Metric(
                                namespace="AWS/Events",
                                metric_name="FailedInvocations",
                                dimensions_map={"RuleName": rule.rule_name},
                                statistic="Sum",
                                label=f"{label} failed",
                            )
                            for label, rule in rules.items()
                        ),
                    ],
                    right=[
                        queue.metric_approximate_age_of_oldest_message(
                            statistic="Maximum", label=f"{label} age"
                        )
                        for label, queue in queues.items()
                    ],
                    width=8,
                ),
            ],
            [cw.TextWidget(markdown=ONE_RUN, width=24, height=2)],
            [
                cw.CustomWidget(
                    function_arn=explorer.function_arn,
                    title="Run explorer: every run, then one run, then one of its files",
                    width=24,
                    height=20,
                    update_on_refresh=True,
                    update_on_resize=False,
                    update_on_time_range_change=True,
                )
            ],
        ],
    )
