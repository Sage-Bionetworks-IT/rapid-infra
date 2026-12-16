"""
The executors' CloudWatch dashboard: every intake run together, then the apply runs and the
token secrets' lifecycle, then the functions, then the run explorer.

Intake runs: the state machine's executions; the run metrics (finalize.run_metrics) by outcome
and status; the run_finalized log lines; the failed, aborted and timed-out executions and each
state's durations, from Step Functions' events; files indexed per minute from the file_sync lines.
Apply runs and tokens: the apply executions; each apply's outcome and the resources it changed
(apply_finished lines); each Invoke and Cleanup (run_invoked, secret_deleted lines), so every
token secret written is seen deleted. Traces: every span in aws/spans by service. Functions: each
Lambda's invocations, errors, duration and throttles, cold starts, memory and timeouts; the Sync
function's concurrency; synapseclient's HTTP status codes; the cleanup DLQ; and every alarm.

The run explorer (src/lambda_explorer/) is a custom widget: it lists every intake run in the
dashboard's time range, then shows any one of them, then any one of its files.

Each log widget shows a few named columns, never a whole log line (@message).
"""

import json

import pulumi
import pulumi_aws as aws

from functions import ROOT, Context, bundle, function

SRC = ROOT / "src"

OUTCOMES = ("SUCCEEDED", "SUCCEEDED_WITH_FINDINGS", "FAILED")
# The report's statuses (docs/contribute/after-the-run.md#statuses), each a run metric
STATUSES = (
    "REGISTERED",
    "MISSING",
    "SIZE_MISMATCH",
    "CHECKSUM_MISSING",
    "UNEXPECTED",
    "ERROR",
    "ORPHANED",
)


def _short(value: str, chars: int) -> str:
    """value's first chars characters on one line, as a column that fits its widget."""
    return f'substr(replace({value}, "\\n", " "), 0, {chars})'


# Each status's count of data files in the run_finalized line, then the sidecar's own row's
# status, as "9998 REGISTERED 2 ERROR" or "0 + sidecar ERROR"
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
# log group is /aws/lambda/<function name>
LAMBDA_HEALTH = [
    'filter @type = "REPORT"',
    r"parse @log /\/aws\/lambda\/(?<lambda>[^:]+)$/",
    "stats count(*) as invocations, sum(ispresent(@initDuration)) as `cold starts`,"
    " round(avg(@initDuration)) as `init ms`, round(pct(@duration, 95)) as `p95 ms`,"
    " round(max(@duration)) as `max ms`,"
    " round(100 * max(@maxMemoryUsed / @memorySize)) as `max memory %`,"
    ' sum(strcontains(@message, "Status: timeout")) as timeouts by lambda',
]
_CAUSE = (
    'replace(details.cause, "States.ExceedToleratedFailureThreshold: The specified tolerated'
    ' failure threshold was exceeded; ", "")'
)
# Step Functions' events (every one, without inputs or outputs) name their execution. A Map
# batch is a child execution, <state machine>/<Map label>:<ID>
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
STAGE_DURATIONS = [
    "filter type like /^(Task|Map)State(Entered|Exited)$/",
    "fields details.name as state",
    "stats (max(@timestamp) - min(@timestamp)) / 1000 as seconds by state, execution_arn",
    "stats count(*) as times, round(pct(seconds, 50), 1) as `p50 s`,"
    " round(pct(seconds, 95), 1) as `p95 s`, round(max(seconds), 1) as `max s` by state",
    "sort `p95 s` desc",
]
APPLY_RUNS = [
    'filter event = "apply_finished"',
    "fields @timestamp as time, taskId as task, outcome, projectId as project,"
    " changes as changed, round(seconds) as seconds, runId as `run ID`,"
    f" {_short('cause', 120)} as cause",
    "display time, task, outcome, project, changed, seconds, `run ID`, cause",
    "sort @timestamp desc",
    "limit 50",
]
# Every token secret Invoke wrote, and whether Cleanup deleted it: one row per run
TOKEN_LIFECYCLE = [
    'filter event in ["run_invoked", "secret_deleted", "invoke_refused"]',
    "stats min(@timestamp) as first, max(@timestamp) as last,"
    ' sum(event = "run_invoked") as written, sum(event = "secret_deleted") as deleted,'
    ' sum(event = "invoke_refused") as refused, latest(taskId) as task by runId',
    "sort first desc",
    "limit 50",
]
# Every span OpenTelemetry exported (aws/spans), by the stage's service
SPANS_BY_SERVICE = [
    "stats count(*) as spans, count_distinct(traceId) as traces,"
    ' sum(status.code = "ERROR") as errors by resource.attributes.service.name as service',
    "sort spans desc",
]

ONE_RUN = """## One intake run
The run explorer below lists every intake run in the dashboard's time range: open a run by its \
run ID, then a file by its path, and go back by the links at the top. Hover over a column, label \
or badge for what it shows, and over a **?** for more."""


class _Layout:
    """Widgets in rows of 24 columns, each row as tall as its height."""

    def __init__(self):
        self.widgets, self.y = [], 0

    def row(self, *cells, height=6):
        x = 0
        for cell in cells:
            width = cell.pop("width")
            self.widgets.append(
                {"x": x, "y": self.y, "width": width, "height": cell.pop("height", height), **cell}
            )
            x += width
        self.y += height

    def text(self, markdown, height=1):
        self.row({"type": "text", "width": 24, "properties": {"markdown": markdown}}, height=height)


def _graph(region, title, metrics, width, right=(), annotations=None):
    right = [[*m[:-1], {**m[-1], "yAxis": "right"}] for m in right]
    props = {
        "view": "timeSeries",
        "title": title,
        "region": region,
        "period": 300,
        "metrics": [*metrics, *right],
    }
    if annotations:
        props["annotations"] = {"horizontal": annotations}
    return {"type": "metric", "width": width, "properties": props}


def _query(region, title, log_groups, lines, width, view="table"):
    sources = " | ".join(f"SOURCE '{g}'" for g in log_groups)
    properties = {
        "view": view,
        "title": title,
        "region": region,
        "query": f"{sources} | " + "\n| ".join(lines),
    }
    if view != "table":
        properties["stacked"] = False
    return {"type": "log", "width": width, "properties": properties}


def _executions(arn):
    return [
        ["AWS/States", f"Executions{m}", "StateMachineArn", arn, {"label": label, "stat": "Sum"}]
        for m, label in (
            ("Started", "started"),
            ("Succeeded", "succeeded"),
            ("Failed", "failed"),
            ("Aborted", "aborted"),
            ("TimedOut", "timed out"),
        )
    ]


def _body(settings: dict, fn, lg, sm, smg, alarm_list, qn, explorer_arn) -> str:
    region = settings["region"]
    layout = _Layout()

    def run_metric(metric, stat="Sum", **dims):
        dims = {"Environment": settings["environment"], **dims}
        return [
            settings["metrics_namespace"],
            metric,
            *[x for kv in dims.items() for x in kv],
            {"label": dims.get("Outcome", metric), "stat": stat},
        ]

    def per_lambda(title, metric, stat="Sum"):
        return _graph(
            region,
            title,
            [
                ["AWS/Lambda", metric, "FunctionName", name, {"label": label, "stat": stat}]
                for label, name in fn.items()
            ],
            6,
        )

    layout.text("## Intake runs (rapid-intake)")
    layout.row(
        _graph(region, "Executions", _executions(sm["intake"]), 8),
        _graph(
            region,
            "Runs by outcome, and the longest run (s)",
            [run_metric("Runs", Outcome=o) for o in OUTCOMES],
            8,
            right=[run_metric("DurationSeconds", "Maximum")],
        ),
        {"type": "alarm", "width": 8, "properties": {"title": "Alarms", "alarms": alarm_list}},
    )
    layout.row(
        _query(
            region,
            "Recent runs: how each ended, its files by status and seconds",
            [lg["finalize"]],
            RECENT_RUNS,
            24,
        ),
        height=9,
    )
    layout.row(
        _query(
            region,
            "Failed, aborted and timed-out runs: why each stopped",
            list(smg.values()),
            FAILED_RUNS,
            24,
        ),
        height=7,
    )
    layout.row(
        _query(
            region, "Files indexed per minute", [lg["sync"]], FILES_PER_MINUTE, 8, view="timeSeries"
        ),
        _graph(
            region, "Files by status, all runs per period", [run_metric(s) for s in STATUSES], 8
        ),
        _query(
            region,
            "Stage durations, all runs: which stage is slow",
            [smg["intake"]],
            STAGE_DURATIONS,
            8,
        ),
    )
    if "apply" in sm:
        layout.text("## Apply runs (rapid-infra-apply), tokens and traces")
        layout.row(
            _graph(region, "Apply executions", _executions(sm["apply"]), 8),
            _query(
                region, "Apply runs: outcome and resources changed", [lg["apply"]], APPLY_RUNS, 16
            ),
        )
    queues = [(label, q) for label, q in qn.items()]
    layout.row(
        _query(
            region,
            "Token secrets: each run's written by Invoke and deleted by Cleanup",
            [lg["invoke"], lg["cleanup"]],
            TOKEN_LIFECYCLE,
            16,
        ),
        _graph(
            region,
            "Cleanup DLQ: stopped runs whose secret was not deleted",
            [
                [
                    "AWS/SQS",
                    "ApproximateNumberOfMessagesVisible",
                    "QueueName",
                    q,
                    {"label": label, "stat": "Maximum"},
                ]
                for label, q in queues
            ],
            8,
            right=[
                [
                    "AWS/SQS",
                    "ApproximateAgeOfOldestMessage",
                    "QueueName",
                    q,
                    {"label": f"{label} age", "stat": "Maximum"},
                ]
                for label, q in queues
            ],
        ),
    )
    if settings["spans"]:
        layout.row(
            _query(
                region,
                "OpenTelemetry spans by service (aws/spans)",
                ["aws/spans"],
                SPANS_BY_SERVICE,
                24,
            ),
            height=5,
        )
    layout.text("## Functions, Synapse and queues")
    layout.row(
        per_lambda("Invocations", "Invocations"),
        per_lambda("Errors", "Errors"),
        per_lambda("Duration (max)", "Duration", "Maximum"),
        per_lambda("Throttles", "Throttles"),
    )
    layout.row(
        _query(
            region,
            "Cold starts, memory and timeouts: each Lambda's health",
            list(lg.values()),
            LAMBDA_HEALTH,
            16,
        ),
        _graph(
            region,
            "Sync concurrency",
            [
                [
                    "AWS/Lambda",
                    "ConcurrentExecutions",
                    "FunctionName",
                    fn["sync"],
                    {"label": s, "stat": s},
                ]
                for s in ("Maximum", "Average")
            ],
            8,
            # Sync's reserved concurrency: every run's Map batches share it
            annotations=[{"value": settings["max_concurrency"], "label": "SYNC.max_concurrency"}],
        ),
    )
    synapse_callers = [
        k for k in ("prepare", "resolve-storage", "sync", "finalize", "apply") if k in lg
    ]
    layout.row(
        _query(
            region,
            "Synapse HTTP status codes",
            [lg[k] for k in synapse_callers],
            SYNAPSE_STATUSES,
            24,
            view="timeSeries",
        )
    )
    layout.text(ONE_RUN, height=2)
    layout.row(
        {
            "type": "custom",
            "width": 24,
            "properties": {
                "endpoint": explorer_arn,
                "title": "Run explorer: every run, then one run, then one of its files",
                "updateOn": {"refresh": True, "resize": False, "timeRange": True},
            },
        },
        height=20,
    )
    return json.dumps({"widgets": layout.widgets})


def dashboard(
    *,
    name: str,
    region: str,
    functions: dict,
    state_machines: dict,
    state_machine_logs: dict,
    queues: dict,
    alarms: list,
    metrics_namespace: str,
    environment: str,
    max_concurrency: int,
    explorer: aws.lambda_.Function,
    spans: bool,
) -> aws.cloudwatch.Dashboard:
    """functions: {label: (function, log group, Errors alarm)} of every function."""
    settings = {
        "region": region,
        "environment": environment,
        "spans": spans,
        "metrics_namespace": metrics_namespace,
        "max_concurrency": max_concurrency,
    }
    return aws.cloudwatch.Dashboard(
        "dashboard",
        dashboard_name=name,
        dashboard_body=pulumi.Output.all(
            pulumi.Output.all(**{label: f[0].name for label, f in functions.items()}),
            pulumi.Output.all(**{label: f[1].name for label, f in functions.items()}),
            pulumi.Output.all(**{kind: sm.arn for kind, sm in state_machines.items()}),
            pulumi.Output.all(**{kind: g.name for kind, g in state_machine_logs.items()}),
            pulumi.Output.all(*[a.arn for a in alarms], *[f[2].arn for f in functions.values()]),
            pulumi.Output.all(**{label: q.name for label, q in queues.items()}),
            explorer.arn,
        ).apply(lambda args: _body(settings, *args)),
    )


def explorer(
    ctx: Context,
    *,
    intake: aws.sfn.StateMachine,
    intake_logs: aws.cloudwatch.LogGroup,
    stages: tuple,
    results_bucket: aws.s3.Bucket,
    synapse_web_url: str,
) -> aws.lambda_.Function:
    """
    The run explorer's function (src/lambda_explorer/), the dashboard's custom widget. Read-only:
    the intake executions and their histories, runs/ in the results bucket, and Logs Insights
    queries of the log groups of the intake machine and of its functions, labelled stages.
    """
    p, region, account = ctx.prefix, ctx.region, ctx.account
    groups = ctx.functions
    run_logs = [groups[label][1].name for label in stages]
    spans = bool(ctx.telemetry.get("enabled"))
    queried = [*run_logs, intake_logs.name, *(["aws/spans"] if spans else [])]
    log_arn = f"arn:aws:logs:{region}:{account}:log-group:"
    runs = results_bucket.arn.apply(lambda a: f"{a}/runs/*")
    code = bundle(
        "explorer",
        None,
        [
            *sorted((SRC / "lambda_explorer").glob("*.py")),
            ROOT / "schema/rapid-config.schema.json",
            SRC / "web",
        ],
    )
    return function(
        ctx,
        "explorer",
        name=f"customWidget-{p}-explorer",
        handler="explorer.handler",
        code=code,
        stage=None,
        timeout=60,
        memory=512,
        environment={
            "STATE_MACHINE_ARN": intake.arn,
            "RESULTS_BUCKET": results_bucket.bucket,
            "FINALIZE_LOG_GROUP": groups["finalize"][1].name,
            "SYNC_LOG_GROUP": groups["sync"][1].name,
            "RUN_LOG_GROUPS": pulumi.Output.all(*run_logs).apply(",".join),
            "STATE_MACHINE_LOG_GROUP": intake_logs.name,
            "SPANS_LOG_GROUP": "aws/spans" if spans else "",
            "SYNAPSE_WEB_URL": synapse_web_url,
        },
        statements=[
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": runs},
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": results_bucket.arn},
            {
                "Effect": "Allow",
                "Action": "states:ListExecutions",
                "Resource": f"arn:aws:states:{region}:{account}:stateMachine:{p}-intake",
            },
            {
                "Effect": "Allow",
                "Action": ["states:DescribeExecution", "states:GetExecutionHistory"],
                "Resource": f"arn:aws:states:{region}:{account}:execution:{p}-intake:*",
            },
            {
                "Effect": "Allow",
                "Action": ["logs:StartQuery", "logs:GetQueryResults"],
                "Resource": [
                    pulumi.Output.concat(log_arn, g, end) for g in queried for end in ("", ":*")
                ],
            },
            # StopQuery has no resource type: only its query's ID, which StartQuery returned
            {"Effect": "Allow", "Action": "logs:StopQuery", "Resource": "*"},
        ],
    )
