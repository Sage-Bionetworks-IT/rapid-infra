"""
The run explorer's HTML (explorer.py). CloudWatch runs no script in a custom widget, so its only
interactivity is cwdb-action: a link is an element followed by a call to this function
(action="call", display="widget") with the next level's params, and longer help is a popup
(action="html", event="mouseenter"). Short help is each element's title attribute.

The help comes from the bundled schema (rapid-config.schema.json): the title and description of
a column's or label's field, or of a status's, outcome's or uploader's oneOf value.

Every value that came from a contributor, from Synapse or from a log line is escaped (esc), and
a message's backtick pairs become <code> only after the message is escaped (_doc). Each call's
params are JSON with <, > and & as \\u escapes (params), so the params can neither open a tag
nor end the action. The theme (web/synapse-theme.css, from synapse-web-monorepo under
Apache-2.0: web/NOTICE) and the logo are inlined, so the widget makes no other request, and the
theme's rules are scoped to the widget (.rx), so that none reaches the console around it. A long
value is cut, and its cell's title holds the whole value.
"""

import html
import json
import re
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
# The schema and web/ are beside this file in the Lambda's bundle (src/sync_pipeline_stack.py);
# in the repo, they are in schema/ and src/web/
BUNDLED = (HERE / "web").is_dir()
WEB = HERE / "web" if BUNDLED else HERE.parent / "web"
SCHEMA = HERE if BUNDLED else HERE.parents[1] / "schema"
DEFINITIONS = json.loads((SCHEMA / "rapid-config.schema.json").read_text())["definitions"]

OUTCOMES = [value["const"] for value in DEFINITIONS["Outcome"]["oneOf"]]
STATUSES = [value["const"] for value in DEFINITIONS["FileStatus"]["oneOf"] if value["const"]]
# What a run without an outcome is, from its execution: (label, help)
STATES = {
    "RUNNING": ("Running", "The execution is still running."),
    "BUSY": (
        "Busy",
        "Another run held the batch folder's lock, so this execution ended at once (BatchBusy)"
        " and did nothing else.",
    ),
    "ABORTED": (
        "Aborted",
        "The execution was stopped before Finalize: it has no report and no outcome record.",
    ),
    "TIMED_OUT": (
        "Timed out",
        "The execution ran past SYNC.run_timeout_hours: it has no report and no outcome record.",
    ),
}
FILTERS = ("folder", "batch", "outcome")
# A level 1 run's details while it has no run_finalized line or outcome record to read
PENDING = (
    "Not known yet: a run's details come from its run_finalized line or its outcome record, which"
    " Finalize writes as the run ends, and log delivery to Logs Insights can take a few minutes."
)
# Level 2's note while a run runs, and for a few minutes after it stops
ARRIVING = "Logs still arriving: counts on this page may grow for a few minutes"
# The pipeline's lines that say a stage failed
FAILURE_EVENTS = {
    "stage_failed",
    "stage_timeout",
    "batch_failed",
    "report_failed",
    "activity_delete_failed",
}
SENSITIVITY = [
    "directIdentifiersRemoved",
    "synthetic",
    "containsDates",
    "containsSubStateGeography",
    "containsFreeText",
    "containsBiometricIdentifiers",
]
REJECTED_FILE = "not registered: the sidecar was rejected"
# What a contributor does next, by outcome or state
NEXT_STEP = {
    "SUCCEEDED": "Nothing to do: every file is registered.",
    "SUCCEEDED_WITH_FINDINGS": (
        "Fix each finding below in the batch folder or its sidecar, then upload the sidecar"
        " again, which runs intake again."
    ),
    "REJECTED": (
        "Fix every issue below, then upload the sidecar again: no file is registered until the"
        " sidecar passes every check."
    ),
    "FAILED": (
        "Once the cause is fixed, upload the same sidecar again to resume the run: what it"
        " registered is kept."
    ),
    "ABORTED": "Upload the same sidecar again to run the batch again: what it registered is kept.",
    "TIMED_OUT": (
        "Upload the same sidecar again to run the batch again: what it registered is kept."
    ),
    "BUSY": (
        "Another run of the batch held its lock: once that run ends, upload the sidecar again if"
        " it did not have your changes."
    ),
    "RUNNING": "Wait for the run to end.",
}
# What clears a file's finding
STATUS_STEP = {
    "MISSING": "Upload the file to the batch folder, or take it out of the sidecar.",
    "SIZE_MISMATCH": "Give the file its size in bytes in the sidecar (<n> B), or upload the right file.",
    "CHECKSUM_MISSING": "Give the file its md5 in the sidecar: 32 lowercase hex digits.",
    "UNEXPECTED": "Add the file to the sidecar, or take it out of the batch folder.",
    "ERROR": "Once the cause is fixed, upload the same sidecar again.",
    "ORPHANED": "Neither S3 nor the sidecar has the file: it stays in Synapse until removed there.",
}
# What clears a finding on the sidecar's own row
SIDECAR_STEP = {
    "METADATA_MISSING": "Upload the sidecar again, through a Synapse upload session.",
    "ERROR": "Fix every issue in the sidecar row's message.",
}
# The most rows a table lists; the report has every row
MAX_ROWS = 100
MAX_RUNS = 200

DESCRIBE = """## RAPID intake run explorer

Every run of the intake pipeline in the dashboard's time range, then one run, then one of its
files: from Step Functions, each run's `runs/<runId>/outcome.json` in the results bucket, and
the pipeline's logs. Each level links to the next and back; no parameter is needed.

``` yaml
view: runs
```
"""


def esc(value) -> str:
    """Text for HTML, an attribute's value included."""
    return html.escape("" if value is None else str(value), quote=True)


def params(values: dict) -> str:
    """A call's params as JSON that cannot open a tag or end its cwdb-action."""
    text = json.dumps(values, ensure_ascii=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _plain(text: str) -> str:
    return text.replace("`", "")


def _doc(text: str) -> str:
    """Text as HTML: escaped first, then each pair of backticks' text as <code>."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(text))


def schema(name: str, field: str | None = None) -> dict:
    """A schema object, or one of its fields (a.b: a nested one)."""
    found = DEFINITIONS[name]
    for part in field.split(".") if field else []:
        found = found["properties"][part]
    return found


def title(name: str, field: str | None = None) -> str:
    return schema(name, field)["title"]


def tip(name: str, field: str | None = None) -> str:
    """A schema object's or field's title and description, for a title attribute."""
    found = schema(name, field)
    return _plain(f"{found['title']}: {found['description']}")


def value_tip(name: str, value, field: str | None = None) -> str:
    """An enumeration value's title and description, for a title attribute."""
    found = next(v for v in schema(name, field)["oneOf"] if v["const"] == value)
    return _plain(f"{found['title']}: {found['description']}")


def _values(name: str, field: str | None = None) -> str:
    """An enumeration's values, each with its title and description, for a popup."""
    rows = "".join(
        f"<tr><td><code>{esc(v['const'])}</code></td>"
        f"<td><b>{esc(v['title'])}.</b> {_doc(v['description'])}</td></tr>"
        for v in schema(name, field)["oneOf"]
        if v["const"] is not None
    )
    return f"<table>{rows}</table>"


def _fields(name: str, keys, field: str | None = None) -> str:
    """Some of an object's fields, each with its title and description, for a popup."""
    properties = schema(name, field)["properties"]
    return "".join(
        f"<p><b>{esc(properties[k]['title'])}:</b> {_doc(properties[k]['description'])}</p>"
        for k in keys
    )


def _scoped(css: str) -> str:
    """css with each rule's selectors under .rx; :root and body are .rx itself."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        scoped = [
            ".rx" if s.strip() in (":root", "body") else f".rx {s.strip()}"
            for s in selectors.split(",")
        ]
        rules.append(f"{', '.join(scoped)} {{{body}}}")
    return "\n".join(rules)


THEME = _scoped((WEB / "synapse-theme.css").read_text())
LOGO = (WEB / "icons" / "synapse-logo.svg").read_text().strip()
STYLE = """
.rx { font-size: 13px; line-height: 18px; background: #fff; padding: 4px 8px; }
.rx header { padding: 2px 0 6px; gap: 8px; }
.rx header svg { height: 18px; }
.rx h1 { font-size: 17px; line-height: 22px; }
.rx h2 { font-size: 15px; line-height: 20px; }
.rx section { margin: 8px 0; padding: 8px 12px; }
.rx table { table-layout: fixed; font-size: 13px; line-height: 18px; margin: 4px 0; }
.rx th, .rx td { padding: 3px 6px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rx td.wrap { white-space: normal; overflow-wrap: anywhere; }
.rx th, .rx dt, .rx label, .rx .badge { cursor: help; }
.rx .badge { display: inline-block; padding: 0 6px; border-radius: 3px; color: #fff;
  background: var(--synapse-grey-700); font-size: 12px; font-weight: 700; }
.rx .SUCCEEDED, .rx .REGISTERED { background: var(--synapse-success-main); }
.rx .SUCCEEDED_WITH_FINDINGS, .rx .finding { background: var(--synapse-warning-main); }
.rx .FAILED, .rx .ERROR, .rx .TIMED_OUT { background: var(--synapse-error-main); }
.rx .RUNNING { background: var(--synapse-info-main); }
.rx .copy { user-select: all; cursor: text; }
.rx .who { color: var(--synapse-text-secondary); font-size: 12px; }
.rx .help { display: inline-block; width: 16px; height: 16px; border-radius: 50%;
  background: var(--synapse-grey-300); text-align: center; font-size: 11px; line-height: 16px;
  font-weight: 700; cursor: help; }
.rx .q { display: flex; align-items: baseline; gap: 8px; }
.rx .reason { font-size: 14px; margin: 4px 0; overflow-wrap: anywhere; }
.rx .bad { color: var(--synapse-error-main); font-weight: 700; }
.rx dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 4px 0; }
.rx dt { color: var(--synapse-text-secondary); }
.rx dd { margin: 0; overflow-wrap: anywhere; }
.rx .filters { display: inline-flex; align-items: center; gap: 8px; margin: 4px 8px 4px 0; }
.rx .foot { color: var(--synapse-text-secondary); font-size: 12px; }
.rx a.go { cursor: pointer; }
.rx a.btn { display: inline-block; padding: 2px 12px; border-radius: 3px; color: #fff;
  background: var(--synapse-primary-main); text-decoration: none; cursor: pointer; }
.rx .nav { display: flex; gap: 16px; align-items: baseline; flex-wrap: wrap; margin: 2px 0; }
"""


def when(value: datetime | None, tz) -> str:
    return value.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S") if value else "–"


def duration(seconds) -> str:
    """A duration: 3.2 s, 1 m 05 s, 2 h 03 m."""
    if seconds is None:
        return "–"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes} m {rest:02d} s"
    return f"{minutes // 60} h {minutes % 60:02d} m"


def count(value) -> str:
    return "–" if value is None else f"{value:,}" if isinstance(value, int) else str(value)


def some(n: int, thing: str, things: str | None = None) -> str:
    """1 file, 2 files."""
    return f"{n:,} {thing if n == 1 else things or thing + 's'}"


def cell(
    value, help_text=None, chars: int = 300, cls: str = "", code: bool = False, after: str = ""
) -> str:
    """
    A table cell: value cut to chars characters (with code, each backtick pair's text as
    <code>), then the HTML after; the cell's title is help_text, else the whole value.
    """
    text = "–" if value is None or value == "" else str(value)
    shown = text if len(text) <= chars else text[:chars] + "…"
    help_text = text if help_text is None else help_text
    return (
        f'<td class="{cls}" title="{esc(help_text)}">{(_doc if code else esc)(shown)}{after}</td>'
    )


def synapse_link(entity_id, help_text: str) -> str:
    """A link to a Synapse entity, syn123 or syn123.4 (that version); else the text."""
    if not (isinstance(entity_id, str) and re.fullmatch(r"syn[0-9]+(\.[0-9]+)?", entity_id)):
        return esc(entity_id or "–")
    return (
        f'<a href="https://www.synapse.org/Synapse:{entity_id}" target="_blank" rel="noopener"'
        f' title="{esc(help_text)}">{entity_id}</a>'
    )


def error_message(cause) -> str:
    """A Lambda error's errorMessage, from its Cause (JSON text); else the Cause itself."""
    try:
        return json.loads(cause)["errorMessage"]
    except (TypeError, ValueError, KeyError):
        return "" if cause is None else str(cause)


# What each of the pipeline's lines says, in a few words (README "Dashboard")
_EVENT_TEXT = {
    "batch_prepared": lambda e: f"{e.get('itemCount')} files to register, {e.get('issues')} issues"
    + (f"; rejected: {e['issueText'][0]}" if e.get("issueText") else ""),
    "storage_location": lambda e: f"project {e.get('projectId')}, activity {e.get('activityId')}",
    "submitter_found": lambda e: f"waited {e.get('waitedSeconds')} s"
    + ("" if e.get("known") else ", not uploaded with Synapse STS credentials"),
    "submitter_unknown": lambda e: "no CloudTrail record of the upload came in time",
    "batch_busy": lambda e: f"held by {e.get('holder')}",
    "lock_taken_over": lambda e: f"took over the lock from {e.get('holder')}",
    "stage_failed": lambda e: f"{e.get('stage')}: {e.get('error')}",
    "stage_timeout": lambda e: f"{e.get('stage')} about to time out"
    + (f" on {e['key']}" if e.get("key") else ""),
    "batch_failed": lambda e: f"{e.get('files')} files from {e.get('firstKey')}: {e.get('error')}:"
    f" {error_message(e.get('cause'))}",
    "report_published": lambda e: f"{e.get('rows')} rows in {e.get('recordSetId')},"
    f" sent to {e.get('recipients')}",
    "run_finalized": lambda e: f"{e.get('Outcome')}, {e.get('Files')} files",
    "activity_delete_failed": lambda e: f"activity {e.get('activityId')} not deleted",
    "report_failed": lambda e: "report not published: its traceback is in Finalize's log",
    "file_sync": lambda e: f"{e.get('key')}: {e.get('error') or e.get('message')}",
}


def event_text(line: dict) -> str:
    """A few words on one of the pipeline's known lines; any other line's fields, as JSON."""
    if line.get("event") in _EVENT_TEXT:
        return _EVENT_TEXT[line["event"]](line)
    rest = {k: v for k, v in line.items() if k not in ("event", "runId", "time", "level")}
    return json.dumps(rest, default=str)


class Page:
    """One render of the widget: its endpoint (this function's ARN) and the dashboard's settings."""

    def __init__(self, *, endpoint: str, tz, filters: dict, region: str):
        self.endpoint, self.tz, self.filters, self.region = endpoint, tz, filters, region

    # ------------------------------------------------------------ pieces

    def go(self, label: str, values: dict, help_text: str) -> str:
        """A link that calls this function again with values, and the filters, as its params."""
        call = {**{k: v for k, v in self.filters.items() if v}, **values}
        return (
            f'<a class="go" title="{esc(help_text)}">{esc(label)}</a>'
            f'<cwdb-action action="call" endpoint="{esc(self.endpoint)}" display="widget">'
            f"{params(call)}</cwdb-action>"
        )

    @staticmethod
    def popup(body: str) -> str:
        """A ? that shows body (help, never a value) while the pointer is on it."""
        return (
            '<span class="help" title="More help">?</span>'
            f'<cwdb-action action="html" display="popup" event="mouseenter">{body}</cwdb-action>'
        )

    @staticmethod
    def badge(state: str) -> str:
        """An outcome's or a run state's colored badge, its help in its title."""
        if state in OUTCOMES:
            label = DEFINITIONS["Outcome"]["oneOf"][OUTCOMES.index(state)]["title"]
            help_text = value_tip("Outcome", state)
        else:
            label, help_text = STATES.get(state, (str(state), ""))
        kind = state if state in OUTCOMES or state in STATES else ""
        return f'<span class="badge {kind}" title="{esc(help_text)}">{esc(label)}</span>'

    @staticmethod
    def status(status) -> str:
        """A file status's badge, its help the FileStatus value's."""
        if status not in STATUSES:
            return f'<span class="badge" title="{esc(value_tip("FileStatus", None))}">–</span>'
        kind = status if status in ("REGISTERED", "ERROR") else "finding"
        if status == "ORPHANED":
            kind = ""
        help_text = esc(value_tip("FileStatus", status))
        return f'<span class="badge {kind}" title="{help_text}">{status}</span>'

    @staticmethod
    def copy(label: str, value: str, help_text: str) -> str:
        """A value to copy: one click selects all of it."""
        return (
            f'<span><span title="{esc(help_text)}">{esc(label)}</span>'
            f' <code class="copy">{esc(value)}</code></span>'
        )

    @staticmethod
    def table(columns: list, rows: list, widths: list) -> str:
        """columns: (header, help); rows: each a list of <td> cells; widths: each column's %."""
        cols = "".join(f'<col style="width:{w}%">' for w in widths)
        head = "".join(f'<th title="{esc(h)}">{esc(c)}</th>' for c, h in columns)
        body = "".join(f"<tr>{''.join(row)}</tr>" for row in rows)
        return f"<table><colgroup>{cols}</colgroup><tr>{head}</tr>{body}</table>"

    @staticmethod
    def facts(pairs: list) -> str:
        """(label, help, HTML value) pairs."""
        items = "".join(f'<dt title="{esc(h)}">{esc(k)}</dt><dd>{v}</dd>' for k, h, v in pairs)
        return f"<dl>{items}</dl>"

    def section(self, question: str, asked_by: str, help_body: str, body: str) -> str:
        return (
            f'<section><div class="q"><h2>{esc(question)}</h2>'
            f'<span class="who">asked by {esc(asked_by)}</span>{self.popup(help_body)}</div>'
            f"{body}</section>"
        )

    def html(self, body: str, reads: dict) -> str:
        pages, objects = some(reads["aws"], "Step Functions page"), some(reads["s3"], "object")
        queries = some(reads["queries"], "Logs Insights query", "Logs Insights queries")
        foot = (
            f'<p class="foot">Read {pages}, {objects} of the results bucket and {queries}'
            f' ({reads["scanned"] / 1e6:.1f} MB scanned) in {reads.get("seconds", 0)} s.</p>'
        )
        return (
            '<div class="cwdb-no-default-styles"></div>'
            f"<style>{THEME}\n{STYLE}</style>"
            f'<div class="rx"><header>{LOGO}<h1>RAPID intake runs</h1></header>{body}{foot}</div>'
        )

    def back(self, run_id: str | None = None) -> str:
        """The back links, and the run ID to copy."""
        links = self.go("← All runs", {"view": "runs"}, "Back to every run")
        if run_id:
            links += self.go("← The run", {"view": "run", "runId": run_id}, "Back to the run")
            links += self.copy("Run ID", run_id, tip("RunContext", "runId"))
        return f'<div class="nav">{links}</div>'

    def message(self, heading: str, text: str) -> str:
        return f"{self.back()}<section><h2>{esc(heading)}</h2><p>{esc(text)}</p></section>"

    def file_link(self, run: dict, path: str) -> str:
        values = {"view": "file", "runId": run["runId"], "path": path}
        if run.get("traceId"):
            values["traceId"] = run["traceId"]
        return self.go(path, values, f"Open this file: {path}")

    def trace_link(self, trace_id: str | None, telemetry: bool) -> str:
        if not trace_id:
            return "–" if telemetry else "telemetry is off"
        url = (
            f"https://{self.region}.console.aws.amazon.com/cloudwatch/home?region={self.region}"
            f"#xray:traces/1-{trace_id[:8]}-{trace_id[8:]}"
        )
        return f'<a href="{esc(url)}" target="_blank" rel="noopener">{trace_id}</a>'

    # ------------------------------------------------------------ level 1

    def runs(self, runs: list, total: int, start: datetime, end: datetime, pending: list) -> str:
        """runs: those that pass the filters; pending: those that may, once their details arrive."""
        choices = [
            ("", "Any outcome"),
            *((o, DEFINITIONS["Outcome"]["oneOf"][i]["title"]) for i, o in enumerate(OUTCOMES)),
            ("REJECTED", "Rejected"),
            *((state, label) for state, (label, _) in STATES.items()),
        ]
        options = "".join(
            f'<option value="{value}"{" selected" if self.filters["outcome"] == value else ""}>'
            f"{esc(label)}</option>"
            for value, label in choices
        )
        form = (
            '<form class="filters">'
            f'<label title="{esc(tip("RunContext", "prefix"))}">Batch folder'
            f' <input name="folder" size="28" value="{esc(self.filters["folder"])}"></label>'
            f'<label title="{esc(tip("RunContext", "batchId"))}">batchId'
            f' <input name="batch" size="16" value="{esc(self.filters["batch"])}"></label>'
            f'<label title="{esc(tip("Outcome"))}">Outcome'
            f' <select name="outcome">{options}</select></label></form>'
            '<a class="btn btn-primary" title="Show the runs that pass every filter">Apply</a>'
            f'<cwdb-action action="call" endpoint="{esc(self.endpoint)}" display="widget">'
            f'{params({"view": "runs"})}</cwdb-action>'
        )
        findings = ", ".join(
            s for s in STATUSES if s not in ("REGISTERED", "METADATA_MISSING", "ERROR")
        )
        columns = [
            ("Started", tip("RunContext", "startTime")),
            ("Batch folder", tip("RunOutcome", "prefix")),
            ("batchId", tip("RunOutcome", "batchId")),
            ("Outcome", tip("RunOutcome", "outcome")),
            ("Registered", value_tip("FileStatus", "REGISTERED")),
            ("With findings", f"The run's data files with a finding: {findings}"),
            ("With errors", value_tip("FileStatus", "ERROR")),
            ("Duration", "From the execution's start to its stop"),
            ("Uploader", tip("RunOutcome", "submitter")),
            ("Run ID", tip("RunContext", "runId")),
        ]
        widths = [12, 20, 10, 13, 7, 7, 6, 7, 7, 11]
        shown = f"{len(runs)} of {total} runs" + (
            f", the newest {MAX_RUNS} listed" if len(runs) > MAX_RUNS else ""
        )
        if pending:
            shown += f", {len(pending)} with details pending"
        help_body = (
            "<p>Every execution that started in the dashboard's time range, newest first, from"
            " Step Functions. A run that reached Finalize has its outcome and data file counts"
            " from its <code>run_finalized</code> line, or its outcome record until that line"
            " reaches Logs Insights; a run that did not shows its execution's status. A run that"
            f" has neither yet says <i>details pending</i>: {esc(PENDING)} With a filter, such a"
            " run is listed under <i>Details pending</i>, since it may pass once its details"
            " arrive. The sidecar's own row is not a file: <i>+ sidecar</i> beside a count says"
            " that row has that finding.</p>"
            + _values("Outcome")
            + "".join(f"<p><b>{esc(label)}:</b> {esc(text)}</p>" for label, text in STATES.values())
        )
        window = f"{when(start, self.tz)} to {when(end, self.tz)}"
        body = (
            f'<div class="q"><h2>All runs</h2><span class="who">{esc(window)}: {esc(shown)}</span>'
            f"{self.popup(help_body)}</div>{form}"
            + self.table(columns, self._run_rows(runs), widths)
        )
        if pending:
            body += (
                '<div class="q"><h2>Details pending</h2><span class="who">'
                f"{esc(some(len(pending), 'run'))} that may pass the filters once their details"
                f" arrive</span></div>{self.table(columns, self._run_rows(pending), widths)}"
            )
        return body

    def _run_rows(self, runs: list) -> list:
        """Level 1's rows: the first MAX_RUNS runs."""
        uploader = {
            "SYNAPSE_STS": "known",
            "OTHER_CREDENTIALS": "other credentials",
            "NO_RECORD": "unknown",
            "NOT_CHECKED": "not checked",
        }
        waiting = cell("details pending", PENDING, cls="who")
        rows = []
        for run in runs[:MAX_RUNS]:
            folder = f"{run['bucket']}/{run['prefix']}" if run["bucket"] else None
            rejected = (
                f' <span class="who" title="{esc(tip("RunOutcome", "rejected"))}">rejected</span>'
                if run["rejected"]
                else ""
            )
            known = run["submitter"] in uploader
            open_run = {"view": "run", "runId": run["runId"]}
            # The sidecar's own row's finding, beside the count it is not in
            own, mark = run["sidecarStatus"], ""
            if own in STATUSES:
                help_text = f"The sidecar's own row, not a file: {value_tip('FileStatus', own)}"
                mark = f' <span class="who" title="{esc(help_text)}">+ sidecar</span>'
            details = [
                cell(folder, folder or "Not known: the run has no run_finalized line"),
                cell(run["batchId"]),
                cell(count(run["registered"])),
                cell(count(run["findings"]), after="" if own == "ERROR" else mark),
                cell(
                    count(run["errors"]),
                    cls="bad" if run["errors"] else "",
                    after=mark if own == "ERROR" else "",
                ),
                cell(
                    uploader.get(run["submitter"]),
                    (
                        value_tip("RunOutcome", run["submitter"], "submitter")
                        if known
                        else "Not known: no run_finalized line of the run names the uploader"
                    ),
                ),
            ]
            if run["pending"]:
                details = [waiting] * len(details)
            folder_cell, batch_cell, registered, findings, errors, uploader_cell = details
            rows.append(
                [
                    cell(when(run["started"], self.tz)),
                    folder_cell,
                    batch_cell,
                    f"<td>{self.badge(run['state'])}{rejected}</td>" if run["state"] else waiting,
                    registered,
                    findings,
                    errors,
                    cell(duration(run["seconds"])),
                    uploader_cell,
                    f"<td>{self.go(run['runId'], open_run, 'Open this run')}</td>",
                ]
            )
        return rows

    # ------------------------------------------------------------ level 2

    def run(self, run: dict) -> str:
        if run.get("missing"):
            return self.message("No such run", f"No execution is named {run['runId']}.")
        stopped = f'<p class="who">{ARRIVING}</p>' if run["arriving"] else ""
        stopped += f'<p class="who">{esc(run["note"])}</p>' if run["note"] else ""
        if run["incomplete"]:
            stopped += (
                f'<p class="who">The {esc(", ".join(run["incomplete"]))} query stopped before it'
                " finished: this page shows what it had found.</p>"
            )
        return (
            self.back()
            + self.copy("Run ID", run["runId"], tip("RunContext", "runId"))
            + f'<p class="reason">{self.badge(run["state"])} {_doc(run["reason"])}</p>{stopped}'
            + self._why(run)
            + self._in_synapse(run)
            + self._data(run)
            + self._who(run)
            + self._how(run)
        )

    def _files(self, run: dict, rows: list, columns: list, widths: list, more: str) -> str:
        """A table of rows (the first MAX_ROWS), each file linked to level 3."""
        cells = [
            [
                f"<td>{self.file_link(run, row['relativePath'])}</td>",
                *(f(row) for _, _, f in columns),
            ]
            for row in rows[:MAX_ROWS]
        ]
        table = self.table(
            [("File", tip("ReportRow", "relativePath")), *((c, h) for c, h, _ in columns)],
            cells,
            widths,
        )
        if len(rows) > MAX_ROWS:
            table += f'<p class="who">and {len(rows) - MAX_ROWS:,} more: {esc(more)}</p>'
        return table

    def _why(self, run: dict) -> str:
        record, rejected = run["record"], run["rejected"]
        step = NEXT_STEP.get("REJECTED" if rejected else run["state"], "")
        body = f"<p><b>Next step:</b> {esc(step)}</p>"
        if run["issues"]:
            items = "".join(f'<li class="wrap">{_doc(issue)}</li>' for issue in run["issues"])
            body += f"<p>Every issue that rejected the batch:</p><ol>{items}</ol>"
            if not record:
                body += (
                    '<p class="who">From the batch_prepared line: the first 5 issues, each cut'
                    " to 200 characters.</p>"
                )
        findings = self._findings(run)
        body += findings
        if rejected and record:
            others = sum(row.get("message") == REJECTED_FILE for row in record["rows"])
            body += f"<p>{some(others, 'file')} not registered: the sidecar was rejected.</p>"
        if not findings and not run["issues"]:
            nothing = (
                "No file needs action." if record else "No log line of the run names a file to fix."
            )
            body += f"<p>{nothing}</p>"
        help_body = (
            f"<p>{_doc(DEFINITIONS['Outcome']['description'])}</p>"
            + _values("Outcome")
            + _values("FileStatus")
        )
        if not record:
            heading = "Where it stopped"
        elif run["state"] == "SUCCEEDED_WITH_FINDINGS":
            heading = "Why it wasn't accepted" if rejected else "What needs fixing"
        else:
            heading = {"SUCCEEDED": "Accepted", "FAILED": "Why it failed"}[run["state"]]
        return self.section(heading, "a contributor", help_body, body)

    def _findings(self, run: dict) -> str:
        """
        The sidecar's own row's finding, then each status but REGISTERED that a file's row has:
        how many files, what clears it, and its files. Without an outcome record, the
        run_finalized line's counts, and the files that Sync's lines name.
        """
        record, rejected, own = run["record"], run["rejected"], run["sidecarRow"]
        groups = {}
        for row in run["rows"]:
            if row.get("status") in STATUSES and row["status"] != "REGISTERED":
                if not (rejected and row.get("message") == REJECTED_FILE):
                    groups.setdefault(row["status"], []).append(row)
        columns = [
            (
                "Missing metadata",
                tip("ReportRow", "missingMetadata"),
                lambda r: cell(", ".join(r.get("missingMetadata") or [])),
            ),
            (
                "Message",
                tip("ReportRow", "message"),
                lambda r: cell(r.get("message"), cls="wrap", code=True),
            ),
        ]
        body = ""
        if own and own["status"] in SIDECAR_STEP:
            body += (
                f"<p>{self.status(own['status'])} the sidecar's own row:"
                f" {esc(SIDECAR_STEP[own['status']])}</p>"
                + self._files(run, [own], columns, [35, 15, 50], "")
            )
        for status in [s for s in STATUSES if s != "REGISTERED"]:
            rows = groups.get(status, [])
            files = len(rows) if record else max(run["counts"].get(status, 0), len(rows))
            if not files:
                continue
            step = STATUS_STEP[status]
            if rejected and status == "ERROR" and not record:
                step = "Not registered: the sidecar was rejected."
            body += f"<p>{self.status(status)} {some(files, 'file')}: {esc(step)}</p>"
            if rows:
                # A data file's missingMetadata is always empty: only the sidecar's row has keys
                body += self._files(run, rows, columns[1:], [40, 60], "the report has every one")
            elif not record:
                body += (
                    '<p class="who">These files are listed only in an outcome record, and this run'
                    " has none.</p>"
                )
        return body

    def _in_synapse(self, run: dict) -> str:
        published = run["published"] or {}

        def fact(key, value):
            return (
                title("RunOutcome", f"published.{key}"),
                tip("RunOutcome", f"published.{key}"),
                value,
            )

        def link(key, entity_id=None):
            return synapse_link(
                entity_id or published.get(key), tip("RunOutcome", f"published.{key}")
            )

        report, version = published.get("recordSetId"), published.get("recordSetVersion")
        report_link = link("recordSetId", f"{report}.{version}" if report and version else report)
        pairs = [
            (
                "Registered files",
                value_tip("FileStatus", "REGISTERED"),
                esc(count(run["counts"].get("REGISTERED", 0))),
            ),
            fact("batchFolderId", link("batchFolderId")),
            fact("recordSetId", report_link),
        ]
        if not run["record"]:
            pairs.append(
                (
                    "Published",
                    tip("RunOutcome", "published"),
                    "not recorded: no outcome record"
                    + ("; the report from its report_published line" if report else ""),
                )
            )
        elif not published:
            pairs.append(
                ("Published", tip("RunOutcome", "published"), '<span class="bad">nothing</span>')
            )
        body = self.facts(pairs)
        registered = [row for row in run["rows"] if row.get("status") == "REGISTERED"]
        entity = ("Entity", tip("ReportRow", "entityId"))
        if registered:
            body += self._files(
                run,
                registered,
                [
                    (
                        *entity,
                        lambda r: f"<td>{synapse_link(r.get('entityId'), tip('ReportRow', 'entityId'))}</td>",
                    ),
                    (
                        "Message",
                        value_tip("FileStatus", "REGISTERED"),
                        lambda r: cell(r.get("message")),
                    ),
                ],
                [55, 20, 25],
                "the report has every one",
            )
        elif not run["record"] and run["counts"].get("REGISTERED"):
            body += (
                '<p class="who">Without an outcome record, registered files are counted, not'
                " listed: by the run_finalized line, else by their file_sync lines (a retried"
                " batch logs a file again).</p>"
            )
        help_body = f"<p>{_doc(tip('RunOutcome', 'published'))}</p>" + _fields(
            "RunOutcome", schema("RunOutcome", "published")["properties"], "published"
        )
        return self.section("What's now in Synapse", "a data manager", help_body, body)

    def _data(self, run: dict) -> str:
        registered = {
            row["relativePath"] for row in run["rows"] if row.get("status") == "REGISTERED"
        }
        body = ""
        for key in ("modality", "resourceType", "rddcClass"):
            counts = {}
            for path, annotations in run["annotations"].items():
                if annotations.get(key) is not None:
                    files, done = counts.get(annotations[key], (0, 0))
                    counts[annotations[key]] = (files + 1, done + (path in registered))
            if counts:
                largest = sorted(counts.items(), key=lambda c: -c[1][0])[:30]
                body += self.table(
                    [
                        (title("FileAnnotations", key), tip("FileAnnotations", key)),
                        ("Files", "Files with this value"),
                        ("Registered", value_tip("FileStatus", "REGISTERED")),
                    ],
                    [
                        [cell(value), cell(count(n)), cell(count(d) if run["record"] else None)]
                        for value, (n, d) in largest
                    ],
                    [60, 20, 20],
                )
        if not body:
            body = "<p>No file has annotations: none was listed for registering.</p>"
        source = (
            "its outcome record's rows" if run["record"] else "its items.json (no outcome record)"
        )
        help_body = f"<p>Each file's annotations, from {esc(source)}.</p>" + _fields(
            "FileAnnotations", ("modality", "resourceType", "rddcClass")
        )
        return self.section("What data it holds", "a data scientist", help_body, body)

    def _who(self, run: dict) -> str:
        submitter, submitted_by = run["submitter"], run["submittedBy"]
        if submitted_by:
            who = esc(submitted_by)
        elif submitter == "SYNAPSE_STS":
            who = "known, but recorded only in an outcome record: this run has none"
        elif submitter:
            who = f"unknown: {esc(value_tip('RunOutcome', submitter, 'submitter'))}"
        else:
            who = "not known: no outcome record"
        lock = next(
            (e for e in run["events"] if e["event"] in ("lock_taken_over", "batch_busy")), None
        )
        session = {None: "–", "SYNAPSE_STS": "yes"}.get(submitter, "no")
        body = self.facts(
            [
                (title("RunOutcome", "submittedBy"), tip("RunOutcome", "submittedBy"), who),
                ("Synapse upload session", tip("RunOutcome", "submitter"), session),
                (
                    "Lock",
                    "The batch folder's lock: one run of a batch at a time",
                    esc(event_text(lock)) if lock else "taken; no other run held it",
                ),
            ]
        )
        counts = {flag: [0, 0, 0] for flag in SENSITIVITY}
        for annotations in run["annotations"].values():
            for flag in SENSITIVITY:
                counts[flag][{True: 0, False: 1}.get(annotations.get(flag), 2)] += 1
        if run["annotations"]:
            body += self.table(
                [
                    ("Sensitivity flag", "The flag's file annotation"),
                    ("true", "Files with the flag true"),
                    ("false", "Files with the flag false"),
                    ("not set", "Files without the flag"),
                ],
                [
                    [
                        cell(title("FileAnnotations", f), tip("FileAnnotations", f)),
                        *map(cell, map(count, n)),
                    ]
                    for f, n in counts.items()
                ],
                [55, 15, 15, 15],
            )
        help_body = (
            f"<p>{_doc(tip('RunOutcome', 'submitter'))}</p>"
            + _values("RunOutcome", "submitter")
            + _fields("FileAnnotations", SENSITIVITY)
        )
        return self.section(
            "Who sent it, and how sensitive it is",
            "security, governance and the Access and Compliance Team (ACT)",
            help_body,
            body,
        )

    def _how(self, run: dict) -> str:
        calls = run["calls"]
        console = (
            f"https://{self.region}.console.aws.amazon.com/states/home?region={self.region}"
            f"#/v2/executions/details/{run['arn']}"
        )
        took = duration(
            (run["stopped"] - run["started"]).total_seconds() if run["stopped"] else None
        )
        body = self.facts(
            [
                (
                    "Execution",
                    "The execution's Step Functions status",
                    f'{esc(run["status"])}, <a href="{esc(console)}" target="_blank"'
                    ' rel="noopener">in the Step Functions console</a>',
                ),
                (
                    "Ran",
                    "When the run started, and how long it ran until it stopped",
                    f"{esc(when(run['started'], self.tz))}, {esc(took)}",
                ),
                (
                    "Retries",
                    "Failed Lambda attempts that were retried, in the run's stages and Map batches",
                    esc(run["retries"]),
                ),
                (
                    "Map batches failed",
                    "Map batches that failed every attempt",
                    esc(run["batchesFailed"]),
                ),
                (
                    "Lambda timeouts",
                    "Attempts that ran out of time (Sandbox.Timedout)",
                    esc(run["timeouts"]),
                ),
                (
                    "Synapse 429s",
                    "Throttled Synapse calls in the run's Lambda invocations; synapseclient retries them",
                    esc(calls["throttled"]),
                ),
                (
                    "Synapse 5xx",
                    "Synapse calls in the run's Lambda invocations that failed on the server",
                    esc(calls["failed"]),
                ),
                (
                    "Lambda invocations",
                    "Invocations with a line that names the run",
                    esc(calls["invocations"]),
                ),
                (
                    "Trace",
                    "The run's trace in CloudWatch: each stage, file and Synapse call (TELEMETRY.enabled)",
                    self.trace_link(run["traceId"], run["telemetry"]),
                ),
            ]
        )
        body += self.table(
            [
                ("Stage", "A state of the execution; Choice states are left out"),
                ("Entered", "When the execution entered the state"),
                ("Took", "From entering the state to exiting it"),
                ("Attempts", "The state's Lambda invocations: each retry adds one"),
                (
                    "Ended",
                    "How the state ended: DONE, FAILED, ABORTED, TIMED_OUT, SUCCEED or FAIL;"
                    " running if it has not ended",
                ),
            ],
            [
                [
                    cell(s["name"]),
                    cell(when(s["entered"], self.tz)),
                    cell(duration(s["seconds"])),
                    cell(s["attempts"] or "–"),
                    cell(s["ended"] or "running"),
                ]
                for s in run["stages"]
            ],
            [25, 25, 15, 15, 20],
        )
        if run["failures"]:
            body += f"<p>{some(len(run['failures']), 'failure')}:</p>" + self.table(
                [
                    ("Time", "When the failure happened"),
                    ("What", "The pipeline's event, or the Step Functions event"),
                    ("Error", "The failure's error and cause"),
                ],
                [
                    [cell(when(t, self.tz)), cell(w), cell(e, cls="wrap", code=True)]
                    for t, w, e in run["failures"][:MAX_ROWS]
                ],
                [16, 18, 66],
            )
        warnings = [
            e
            for e in run["events"]
            if e.get("level") == "WARNING" and e["event"] not in FAILURE_EVENTS
        ]
        if warnings:
            body += self.table(
                [
                    ("Time", "When the warning was logged"),
                    ("Warning", "The event of one of the pipeline's WARNING lines"),
                    ("Detail", "What the line says"),
                ],
                [
                    [
                        cell(when(e["time"], self.tz)),
                        cell(e["event"]),
                        cell(event_text(e), cls="wrap", code=True),
                    ]
                    for e in warnings[:MAX_ROWS]
                ],
                [16, 18, 66],
            )
        help_body = (
            "<p>The execution's history from Step Functions; then, between the run's start and"
            " its stop only, the pipeline's log lines that name the run, its Map batches' failed"
            " attempts, and synapseclient's <code>HTTP Request:</code> lines of the run's Lambda"
            " invocations.</p>"
        )
        return self.section("How it ran", "IT", help_body, body)

    # ------------------------------------------------------------ level 3

    def file(self, found: dict) -> str:
        if found.get("missing"):
            return self.message("No such run", f"No execution is named {found['runId']}.")
        nav = self.back(found["runId"]) + (
            '<div class="nav">'
            + self.copy(
                "File key", found["key"], "The file's S3 key: the batch folder, then its path"
            )
            + "</div>"
        )
        row, item, lines = found["row"], found["item"], found["lines"]
        if row is None and item is None and not lines:
            return nav + "<section><p>The run has no such file.</p></section>"
        logged = lines[-1] if lines else {}
        status = row["status"] if row else logged.get("status")
        message = row.get("message") if row else logged.get("message")
        annotations = (row or {}).get("annotations") or (item or {}).get("annotations") or {}
        declared = row.get("expectedSize") if row else (item or {}).get("size")
        actual = row.get("observedSize") if row else (item or {}).get("size")
        mismatch = None not in (declared, actual) and declared != actual
        entity = (row or {}).get("entityId") or logged.get("entityId")
        activity = "–"
        if found["record"] and status == "REGISTERED":
            activity = (
                "the file's earlier activity: the run left the file unchanged"
                if message == "unchanged"
                else f"the run's own, {esc(found['record'].get('activityId'))}"
            )
        error = next((line["error"] for line in reversed(lines) if line.get("error")), None)
        pairs = [
            (title("ReportRow", "status"), tip("ReportRow", "status"), self.status(status)),
            (title("ReportRow", "message"), tip("ReportRow", "message"), _doc(message or "–")),
            ("Declared size", tip("ReportRow", "expectedSize"), esc(count(declared))),
            (
                "Actual size",
                tip("ReportRow", "observedSize"),
                f'<span class="{"bad" if mismatch else ""}">{esc(count(actual))}</span>',
            ),
            (
                "MD5",
                tip("ReportRow", "expectedMd5"),
                esc((row or {}).get("expectedMd5") or (item or {}).get("md5") or "–"),
            ),
            (
                title("ReportRow", "s3VersionId"),
                tip("ReportRow", "s3VersionId"),
                esc((row or {}).get("s3VersionId") or "–"),
            ),
            (
                "Synapse entity",
                tip("ReportRow", "entityId"),
                synapse_link(entity, tip("ReportRow", "entityId")),
            ),
            (
                title("ReportRow", "fileHandleId"),
                tip("ReportRow", "fileHandleId"),
                esc((row or {}).get("fileHandleId") or "–"),
            ),
            (title("RunOutcome", "activityId"), tip("RunOutcome", "activityId"), activity),
            ("Error", "The exception the file's file_sync line logged", esc(error or "–")),
            (
                "Trace",
                "The run's trace, not the file's: its spans can have file names redacted",
                self.trace_link(found["traceId"], found["telemetry"]),
            ),
        ]
        if not found["complete"]:
            pairs.append(
                ("Log lines", "The file's file_sync lines", "the query stopped before it finished")
            )
        if row is None:
            pairs.insert(
                0,
                (
                    "From",
                    "Where this page's details come from",
                    "no outcome record: items.json and the file's log lines",
                ),
            )
        properties = schema("FileAnnotations")["properties"]
        values = [
            [
                cell(
                    key,
                    (
                        tip("FileAnnotations", key)
                        if key in properties
                        else "The sidecar field of this name; ext.<namespace>.<key> is the"
                        " sidecar's extension ext:<namespace>:<key>"
                    ),
                ),
                cell(value if isinstance(value, str) else json.dumps(value), cls="wrap"),
            ]
            for key, value in sorted(annotations.items())
        ]
        body = self.facts(pairs)
        if values:
            body += self.table(
                [("Annotation", tip("FileAnnotations")), ("Value", "The annotation's value")],
                values,
                [30, 70],
            )
        return nav + f"<section><h2>{esc(found['path'])}</h2>{body}</section>"
