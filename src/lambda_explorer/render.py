"""
The run explorer's HTML (explorer.py). CloudWatch runs no script in a custom widget, so a link is
an element followed by a cwdb-action call to this function (action="call", display="widget")
with the next view's params, and each element's help is its title attribute.

Input:  level 1's runs, or level 2's run, as explorer.py finds them
Output: the widget's HTML

Every value from a sidecar, a log line, S3 or Synapse is escaped (esc), and a message's backtick
pairs become <code> only after the message is escaped (_doc). Each call's params are JSON with
<, > and & as \\u escapes (params), so the params can neither open a tag nor end the action.
Synapse's theme (web/synapse-theme.css, from synapse-web-monorepo under Apache-2.0: web/NOTICE)
and logo are inlined, so the widget makes no other request, and the theme's rules are scoped to
the widget (.rx), so that none reaches the console around it. A long value is cut, and its
cell's title holds the whole value.
"""

import html
import json
import re
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
# web/ is beside this file in the Lambda's bundle, and in src/web/ in the repo
WEB = HERE / "web" if (HERE / "web").is_dir() else HERE.parent / "web"

# Each outcome's label and help (finalize.outcome)
OUTCOMES = {
    "SUCCEEDED": ("Succeeded", "Every file is registered."),
    "SUCCEEDED_WITH_FINDINGS": ("With findings", "The batch is rejected, or a row has a finding."),
    "FAILED": ("Failed", "A step or a file failed, or the report could not be published."),
}
# The label and help of each state of a run that has no outcome, from its execution
STATES = {
    "RUNNING": ("Running", "The execution is still running."),
    "BUSY": ("Busy", "Another run held the batch's lock, so this run ended at once (BatchBusy)."),
    "ABORTED": ("Aborted", "The execution was stopped before Finalize: it has no outcome record."),
    "TIMED_OUT": ("Timed out", "The execution ran past its 24-hour timeout before Finalize."),
}
# Each row status's help (prepare.file_rows, finalize.report_rows)
STATUSES = {
    "REGISTERED": "Sync made the file a Synapse file, or found it there already.",
    "UNEXPECTED": "The batch folder holds the file, and the sidecar does not list it.",
    "MISSING": "The sidecar lists the file, and the batch folder does not hold it.",
    "SIZE_MISMATCH": "The file's size in S3 differs from the sidecar's contentSize.",
    "ERROR": "Sync failed on the file, its Map batch never ran, or the sidecar was rejected.",
    "UPLOADER_UNKNOWN": "The sidecar's own row: CloudTrail names no Synapse user as its uploader.",
}
# What clears each finding
STATUS_STEP = {
    "UNEXPECTED": "List the file in the sidecar, or take it out of the batch folder.",
    "MISSING": "Upload the file at its path in the sidecar, or take it out of the sidecar.",
    "SIZE_MISMATCH": "Set contentSize to the file's size in S3 (<n> B), or upload the right file.",
    "ERROR": "Fix the cause that the file's error, or the run's failures, give.",
    "UPLOADER_UNKNOWN": "A sidecar uploaded through a Synapse upload session names its uploader.",
}
# The label and help of each way the run's uploader was decided (finalize.uploader)
UPLOADERS = {
    "SYNAPSE_STS": ("known", "A Synapse upload session wrote the sidecar."),
    "OTHER_CREDENTIALS": ("other credentials", "CloudTrail names no Synapse upload session."),
    "NO_RECORD": ("unknown", "CloudTrail's record of the upload did not come in time."),
    "NOT_CHECKED": (
        "not checked",
        "WaitForSubmitter gave no result: the batch is rejected, or a step failed.",
    ),
}
NEW_BATCH = "upload the corrected batch under a new batchId."
# What to do next, by outcome or state, or for a rejected batch
NEXT_STEP = {
    "SUCCEEDED": "Nothing to do: every file is registered.",
    "SUCCEEDED_WITH_FINDINGS": f"Fix each finding, then {NEW_BATCH}",
    "REJECTED": f"Fix every issue, then {NEW_BATCH} No file is registered from a rejected sidecar.",
    **dict.fromkeys(("FAILED", "ABORTED", "TIMED_OUT"), f"Once the cause is fixed, {NEW_BATCH}"),
    "BUSY": f"Another run of the batch was running, so this run read nothing: {NEW_BATCH}",
    "RUNNING": "Wait for the run to end.",
}
# A report row's columns, each with its help, as level 2's tables of files show them
ROW_COLUMNS = [
    ("File", "The file's path in the batch folder (relativePath)"),
    ("Sidecar size", "The file's size in bytes from the sidecar (expectedSize)"),
    ("S3 size", "The file's size in bytes in S3 (observedSize)"),
    ("MD5", "The file's MD5 from the sidecar (expectedMd5)"),
    ("Entity", "The file's Synapse ID and version (entityId)"),
    ("Message", "What the run found, or what Sync did (message)"),
    ("Error", "The exception Sync raised for the file: its type and message (error)"),
]
FILTERS = ("folder", "batch", "outcome")
PENDING = (
    "Not known yet: a run's details come from its run_finalized line or its outcome record, which"
    " Finalize writes as the run ends, and log delivery to Logs Insights can take a few minutes."
)
# The pipeline's lines that say a step failed
FAILURE_EVENTS = {"batch_failed", "report_failed"}
REJECTED_FILE = "not registered: the sidecar was rejected"
RUN_ID_HELP = "The run ID: the run's Step Functions execution name"
ARRIVING = "Logs still arriving: counts on this page may grow for a few minutes"
REJECTED_TAG = ' <span class="who" title="The sidecar was rejected">rejected</span>'
RUN_COLUMNS = [
    ("Started", "When the execution started"),
    ("Batch folder", "The bucket and the sidecar's folder"),
    ("batch_id", "The sidecar's batchId; none when the sidecar is rejected"),
    ("Outcome", "The run's outcome, or its execution's state"),
    ("Registered", STATUSES["REGISTERED"]),
    ("With findings", "The data files that are UNEXPECTED, MISSING or SIZE_MISMATCH"),
    ("With errors", STATUSES["ERROR"]),
    ("Duration", "From the execution's start to its stop"),
    ("Uploader", "How the run decided who uploaded the sidecar"),
    ("Run ID", RUN_ID_HELP),
]
STAGE_COLUMNS = [
    ("Stage", "A state of the execution; Choice states are left out"),
    ("Entered", "When the execution entered the state"),
    ("Took", "From entering the state to leaving it"),
    ("Attempts", "The state's Lambda invocations: each retry adds one"),
    ("Ended", "How the state ended: DONE, FAILED, ABORTED, TIMED_OUT, SUCCEED or FAIL"),
]
# The most rows a table of files lists; the report has every row
MAX_ROWS = 100
# The most runs level 1 lists
MAX_RUNS = 200


def esc(value) -> str:
    """Text for HTML, an attribute's value included."""
    return html.escape("" if value is None else str(value), quote=True)


def params(values: dict) -> str:
    """A call's params as JSON that cannot open a tag or end its cwdb-action."""
    text = json.dumps(values, ensure_ascii=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _doc(text: str) -> str:
    """Text as HTML: escaped first, then each pair of backticks' text as <code>."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(text))


def _scoped(css: str) -> str:
    """css with each rule's selectors under .rx; :root and body are .rx itself."""
    scoped, css = [], re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        names = [s.strip() for s in selectors.split(",")]
        names = [".rx" if s in (":root", "body") else f".rx {s}" for s in names]
        scoped.append(f"{', '.join(names)} {{{body}}}")
    return "\n".join(scoped)


THEME = _scoped((WEB / "synapse-theme.css").read_text())
LOGO = (WEB / "icons" / "synapse-logo.svg").read_text().strip()
STYLE = """
.rx { font-size: 13px; line-height: 18px; background: #fff; padding: 4px 8px; }
.rx header { padding: 2px 0 6px; gap: 8px; } .rx header svg { height: 18px; }
.rx h1 { font-size: 17px; line-height: 22px; } .rx h2 { font-size: 15px; line-height: 20px; }
.rx section { margin: 8px 0; padding: 8px 12px; }
.rx table { table-layout: fixed; font-size: 13px; line-height: 18px; margin: 4px 0; }
.rx th, .rx td { padding: 3px 6px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rx td.wrap, .rx li, .rx dd { white-space: normal; overflow-wrap: anywhere; }
.rx th, .rx dt, .rx label, .rx .badge { cursor: help; }
.rx .badge { display: inline-block; padding: 0 6px; border-radius: 3px; color: #fff;
  background: var(--synapse-grey-700); font-size: 12px; font-weight: 700; }
.rx .SUCCEEDED, .rx .REGISTERED { background: var(--synapse-success-main); }
.rx .SUCCEEDED_WITH_FINDINGS, .rx .finding { background: var(--synapse-warning-main); }
.rx .FAILED, .rx .ERROR, .rx .TIMED_OUT { background: var(--synapse-error-main); }
.rx .RUNNING { background: var(--synapse-info-main); }
.rx .who, .rx dt { color: var(--synapse-text-secondary); } .rx .who { font-size: 12px; }
.rx .bad { color: var(--synapse-error-main); font-weight: 700; }
.rx dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 4px 0; }
.rx dd { margin: 0; } .rx a.go { cursor: pointer; }
.rx a.btn { display: inline-block; padding: 2px 12px; border-radius: 3px; color: #fff;
  background: var(--synapse-primary-main); text-decoration: none; cursor: pointer; }
"""


def when(value: datetime | None, tz) -> str:
    return value.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S") if value else "–"


def duration(seconds) -> str:
    """A duration: 3.2 s, 1 m 05 s, 2 h 03 m."""
    if seconds is None:
        return "–"
    minutes, rest = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{seconds:.1f} s" if seconds < 60 else f"{minutes} m {rest:02d} s"
    return f"{minutes // 60} h {minutes % 60:02d} m"


def count(value) -> str:
    return "–" if value is None else f"{value:,}" if isinstance(value, int) else str(value)


def some(n: int, thing: str) -> str:
    """1 file, 2 files."""
    return f"{n:,} {thing if n == 1 else thing + 's'}"


def cell(value, help_text=None, cls: str = "", code: bool = False, after: str = "") -> str:
    """
    A table cell: value cut to 300 characters (with code, each backtick pair's text as <code>),
    then the HTML after. The cell's title is help_text, else the whole value.
    """
    text = "–" if value is None or value == "" else str(value)
    shown = (_doc if code else esc)(text if len(text) <= 300 else text[:300] + "…")
    title = esc(text if help_text is None else help_text)
    return f'<td class="{cls}" title="{title}">{shown}{after}</td>'


def synapse_link(entity_id, help_text: str) -> str:
    """A link to a Synapse entity, syn123 or syn123.4 (that version); else the text."""
    if not (isinstance(entity_id, str) and re.fullmatch(r"syn[0-9]+(\.[0-9]+)?", entity_id)):
        return esc(entity_id or "–")
    url = f"https://www.synapse.org/Synapse:{entity_id}"
    return (
        f'<a href="{url}" target="_blank" rel="noopener" title="{esc(help_text)}">{entity_id}</a>'
    )


def error_message(cause) -> str:
    """A Lambda error's errorMessage, from its Cause (JSON text); else the Cause itself."""
    try:
        return json.loads(cause)["errorMessage"]
    except (TypeError, ValueError, KeyError):
        return "" if cause is None else str(cause)


def error_text(details: dict) -> str:
    """An error and its cause's errorMessage, as a failed event or execution has them."""
    return ": ".join(filter(None, (details.get("error"), error_message(details.get("cause")))))


def event_text(line: dict) -> str:
    """A few words on one of the pipeline's lines that level 2 shows; else the line's fields."""
    event, get = line.get("event"), line.get
    if event == "batch_failed":
        return f"{get('files')} files from {get('first_key')}: {error_text(line)}"
    if event == "file_sync":
        return f"{get('key')}: {get('error') or get('message')}"
    if event == "lock_taken_over":
        return f"took over the lock from {get('holder')}"
    if event == "report_failed":
        return "report not published: its traceback is in Finalize's log"
    if event == "batch_busy":
        return "another run held it"
    return json.dumps({k: v for k, v in line.items() if k != "time"}, default=str)


def badge(state) -> str:
    """An outcome's or a run state's colored badge, its help in its title."""
    label, help_text = OUTCOMES.get(state) or STATES.get(state) or (state, "")
    kind = state if state in OUTCOMES or state in STATES else ""
    return f'<span class="badge {kind}" title="{esc(help_text)}">{esc(label)}</span>'


def status_badge(status) -> str:
    """A row status's badge, its help in its title."""
    kind = status if status in ("REGISTERED", "ERROR") else "finding"
    return f'<span class="badge {kind}" title="{esc(STATUSES.get(status))}">{esc(status)}</span>'


def table(columns: list, rows: list, widths: list) -> str:
    """columns: (header, help); rows: each a list of <td> cells; widths: each column's %."""
    cols = "".join(f'<col style="width:{w}%">' for w in widths)
    head = "".join(f'<th title="{esc(h)}">{esc(c)}</th>' for c, h in columns)
    body = "".join(f"<tr>{''.join(row)}</tr>" for row in rows)
    return f"<table><colgroup>{cols}</colgroup><tr>{head}</tr>{body}</table>"


def section(heading: str, pairs: list, after: str = "") -> str:
    """A section: its heading, its (label, help, HTML value) pairs, then the HTML after."""
    items = "".join(f'<dt title="{esc(h)}">{esc(k)}</dt><dd>{v}</dd>' for k, h, v in pairs)
    return f"<section><h2>{esc(heading)}</h2><dl>{items}</dl>{after}</section>"


def files(rows: list) -> str:
    """A table of report rows, the first MAX_ROWS, each cell's title its whole value."""
    cells = [
        [cell(row["relativePath"]), cell(count(row.get("expectedSize")))]
        + [cell(count(row.get("observedSize"))), cell(row.get("expectedMd5"))]
        + [f"<td>{synapse_link(row.get('entityId'), ROW_COLUMNS[4][1])}</td>"]
        + [cell(row.get("message"), cls="wrap", code=True), cell(row.get("error"), cls="wrap")]
        for row in rows[:MAX_ROWS]
    ]
    more = len(rows) - MAX_ROWS
    more = f'<p class="who">and {more:,} more: the report has each</p>' if more > 0 else ""
    return table(ROW_COLUMNS, cells, [22, 8, 8, 14, 10, 20, 18]) + more


def reason(run: dict) -> str:
    """A run's one-line reason: its cause, its rejection's first issue, or its findings."""
    record, state, counts, own = run["record"], run["state"], run["counts"], run["sidecar"]
    if state in ("RUNNING", "BUSY"):
        return "running" if state == "RUNNING" else "another run held the batch's lock"
    if record.get("rejected"):
        return f"rejected: {run['issues'][0]}" if run["issues"] else "rejected"
    if state == "FAILED" or run["status"] != "SUCCEEDED":
        return record.get("cause") or error_text(run) or state.lower()
    listed = [f"{n} {s}" for s, n in counts.most_common() if s != "REGISTERED"]
    listed += [f"the sidecar's {own['status']}"] if own else []
    if listed:
        return f"with findings: {', '.join(listed)}"
    return f"every file registered: {counts['REGISTERED']:,}"


class Page:
    """One render of the widget: its endpoint (this function's ARN) and the dashboard's settings."""

    def __init__(self, endpoint: str, tz, filters: dict):
        self.endpoint, self.tz, self.filters = endpoint, tz, filters

    def go(self, label: str, values: dict, help_text: str) -> str:
        """A link that calls this function again with values, and the filters, as its params."""
        call = {**{k: v for k, v in self.filters.items() if v}, **values}
        return (
            f'<a class="go" title="{esc(help_text)}">{esc(label)}</a>'
            f'<cwdb-action action="call" endpoint="{esc(self.endpoint)}" display="widget">'
            f"{params(call)}</cwdb-action>"
        )

    @staticmethod
    def html(body: str) -> str:
        return (
            f'<div class="cwdb-no-default-styles"></div><style>{THEME}\n{STYLE}</style>'
            f'<div class="rx"><header>{LOGO}<h1>RAPID intake runs</h1></header>{body}</div>'
        )

    def message(self, heading: str, text: str) -> str:
        back = self.go("← All runs", {"view": "runs"}, "Back to every run")
        return f"{back}<section><h2>{esc(heading)}</h2><p>{esc(text)}</p></section>"

    def runs(self, runs: list, total: int, start: datetime, end: datetime, pending: list) -> str:
        """Level 1: runs pass the filters, and pending runs may, once their details arrive."""
        choices = {"": "Any outcome", **{k: label for k, (label, _) in OUTCOMES.items()}}
        choices |= {"REJECTED": "Rejected", **{k: label for k, (label, _) in STATES.items()}}
        selected = {value: " selected" * (self.filters["outcome"] == value) for value in choices}
        options = "".join(
            f'<option value="{v}"{selected[v]}>{c}</option>' for v, c in choices.items()
        )
        form = (
            '<form><label title="Part of the bucket and batch folder, in any case">Batch folder'
            f' <input name="folder" size="28" value="{esc(self.filters["folder"])}"></label>'
            ' <label title="Part of the batch_id, in any case">batch_id'
            f' <input name="batch" size="16" value="{esc(self.filters["batch"])}"></label>'
            ' <label title="The run&#x27;s outcome, or its execution&#x27;s state">Outcome'
            f' <select name="outcome">{options}</select></label></form>'
            '<a class="btn btn-primary" title="Show the runs that pass every filter">Apply</a>'
            f'<cwdb-action action="call" endpoint="{esc(self.endpoint)}" display="widget">'
            f'{params({"view": "runs"})}</cwdb-action>'
        )
        shown = f"{len(runs)} of {total} runs"
        shown += f", the newest {MAX_RUNS} listed" if len(runs) > MAX_RUNS else ""
        shown += f", {len(pending)} with details pending" if pending else ""
        window = f"{when(start, self.tz)} to {when(end, self.tz)}: {shown}"
        body = f'<h2>All runs</h2><p class="who">{esc(window)}</p>{form}{self._run_table(runs)}'
        if pending:
            note = (
                f"{some(len(pending), 'run')} that may pass the filters once their details arrive"
            )
            body += f'<h2>Details pending</h2><p class="who">{note}</p>{self._run_table(pending)}'
        return body

    def _run_table(self, runs: list) -> str:
        """Level 1's table of the first MAX_RUNS runs."""
        waiting = cell("details pending", PENDING, cls="who")
        rows = []
        for run in runs[:MAX_RUNS]:
            # The sidecar's own row's finding, beside the count it is not in
            own, mark = run["sidecar_status"], ["", ""]
            if own in STATUSES:
                help_text = esc(f"The sidecar's own row, not a file: {own}: {STATUSES[own]}")
                mark[own == "ERROR"] = f' <span class="who" title="{help_text}">+ sidecar</span>'
            label, help_text = UPLOADERS.get(run["uploader"], (None, "Not known"))
            details = [
                cell(run["bucket"] and f"{run['bucket']}/{run['prefix']}"),
                cell(run["batch_id"]),
                cell(count(run["registered"])),
                cell(count(run["findings"]), after=mark[0]),
                cell(count(run["errors"]), cls="bad" * bool(run["errors"]), after=mark[1]),
                cell(label, help_text),
            ]
            details = [waiting] * len(details) if run["pending"] else details
            state = badge(run["state"]) + REJECTED_TAG * bool(run["rejected"])
            state = f"<td>{state}</td>" if run["state"] else waiting
            link = self.go(run["run_id"], {"view": "run", "run_id": run["run_id"]}, "Open the run")
            took = cell(duration(run["seconds"]))
            rows.append([cell(when(run["started"], self.tz)), *details[:2], state, *details[2:5]])
            rows[-1] += [took, details[5], f"<td>{link}</td>"]
        return table(RUN_COLUMNS, rows, [12, 20, 10, 13, 7, 7, 6, 7, 7, 11])

    def run(self, run: dict) -> str:
        """Level 2: one run's outcome and reason, then a section per question about it."""
        if run.get("missing"):
            return self.message("No such run", f"No execution is named {run['run_id']}.")
        notes = [ARRIVING] if run["arriving"] else []
        if not run["record"] and run["state"] not in ("RUNNING", "BUSY"):
            notes.append("No outcome record: the run stopped before Finalize wrote one.")
        if run["incomplete"]:
            notes.append(f"The {', '.join(run['incomplete'])} query stopped before it finished.")
        return (
            self.go("← All runs", {"view": "runs"}, "Back to every run")
            + f' <span title="{esc(RUN_ID_HELP)}">Run ID</span> <code>{esc(run["run_id"])}</code>'
            + f'<p>{badge(run["state"])} {_doc(reason(run))}</p>'
            + "".join(f'<p class="who">{esc(note)}</p>' for note in notes)
            + self._why(run)
            + self._in_synapse(run)
            + self._who(run)
            + self._how(run)
        )

    @staticmethod
    def _why(run: dict) -> str:
        """The first section: the next step, every rejection issue, and the files by finding."""
        record, own, issues = run["record"], run["sidecar"], run["issues"]
        rejected = record.get("rejected")
        body = (
            f"<p><b>Next step:</b> {esc(NEXT_STEP['REJECTED' if rejected else run['state']])}</p>"
        )
        if issues:
            items = "".join(f"<li>{_doc(issue)}</li>" for issue in issues)
            body += f"<p>Every issue that rejected the batch:</p><ol>{items}</ol>"
        # A rejected sidecar's own row holds its issues; any other finding of it is listed apart
        groups = {} if not own or rejected else {own["status"]: [own]}
        for row in run["rows"]:
            if row["status"] != "REGISTERED" and row.get("message") != REJECTED_FILE:
                groups.setdefault(row["status"], []).append(row)
        for status, rows in groups.items():
            what = "the sidecar's own row" if rows[0] is own else some(len(rows), "file")
            step = esc(STATUS_STEP.get(status, ""))
            body += f"<p>{status_badge(status)} {what}: {step}</p>{files(rows)}"
        if rejected:
            others = sum(row.get("message") == REJECTED_FILE for row in run["rows"])
            body += f"<p>{some(others, 'file')} not registered: the sidecar was rejected.</p>"
        if not groups and not issues:
            body += "<p>No file needs action.</p>" if record else "<p>No outcome record.</p>"
        if not record:
            heading = "Where it is now" if run["state"] == "RUNNING" else "Where it stopped"
        elif rejected:
            heading = "Why it wasn't accepted"
        else:
            headings = {"SUCCEEDED": "Accepted", "FAILED": "Why it failed"}
            heading = headings.get(run["state"], "What needs fixing")
        return f"<section><h2>{esc(heading)}</h2>{body}</section>"

    @staticmethod
    def _in_synapse(run: dict) -> str:
        record = run["record"]
        published, registered = record.get("published"), run["counts"]["REGISTERED"]
        report = "no outcome record" if not record else '<span class="bad">not published</span>'
        if published:
            version = f"{published['record_set_id']}.{published['record_set_version']}"
            report = synapse_link(version, "The run's report, at the version the run stored")
        pairs = [
            ("Registered files", STATUSES["REGISTERED"], count(registered if record else None)),
            ("Report", "The run's RecordSet in the project's intake-reports folder", report),
        ]
        rows = [row for row in run["rows"] if row["status"] == "REGISTERED"]
        return section("What's now in Synapse", pairs, files(rows) if rows else "")

    @staticmethod
    def _who(run: dict) -> str:
        uploader, submitted_by = run["record"].get("uploader"), run["record"].get("submitted_by")
        label, help_text = UPLOADERS.get(uploader, ("not known", "The run has no outcome record."))
        who = esc(submitted_by) if submitted_by else f"unknown: {esc(help_text)}"
        locks = [e for e in run["events"] if e["event"] in ("lock_taken_over", "batch_busy")]
        lock = esc(event_text(locks[0]) if locks else "taken; no other run held it")
        pairs = [
            ("submitted_by", "The Synapse user whose upload session wrote the sidecar", who),
            ("Uploader", help_text, esc(label)),
            ("Lock", "The batch folder's lock: one run of a batch at a time", lock),
        ]
        return section("Who sent it", pairs)

    def _how(self, run: dict) -> str:
        trace = "none recorded"
        if run["trace_url"]:
            url = esc(run["trace_url"])
            trace = f'<a href="{url}" target="_blank" rel="noopener">in CloudWatch</a>'
        pairs = [
            ("Execution", "The execution's Step Functions status", esc(run["status"])),
            ("Retries", "Failed Lambda attempts that were retried", run["retries"]),
            ("Map batches failed", "Map batches that failed every attempt", run["batches_failed"]),
            ("Lambda timeouts", "Lambda attempts that ran out of time", run["timeouts"]),
            ("Synapse 429s", "Throttled Synapse calls in the run's requests", run["throttled"]),
            ("Synapse 5xx", "Synapse server errors in the run's requests", run["server_errors"]),
            ("Trace", "The run's trace: each stage, file and AWS and Synapse call", trace),
        ]
        stages = [
            [cell(s["name"]), cell(when(s["entered"], self.tz)), cell(duration(s["seconds"]))]
            + [cell(s["attempts"] or "–"), cell(s["ended"] or "running")]
            for s in run["stages"]
        ]
        body = table(STAGE_COLUMNS, stages, [25, 25, 15, 15, 20])
        if run["failures"]:
            failures = [
                [cell(when(at, self.tz)), cell(what), cell(error, cls="wrap", code=True)]
                for at, what, error in run["failures"][:MAX_ROWS]
            ]
            columns = [("Time", "When it failed"), ("What", "The event"), ("Error", "Its error")]
            body += f"<p>{some(len(run['failures']), 'failure')}:</p>"
            body += table(columns, failures, [16, 18, 66])
        return section("How it ran", pairs, body)
