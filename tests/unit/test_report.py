import csv
import io
import json
from types import SimpleNamespace

import pytest

import report

FILE = "org.sagebionetworks.repo.model.FileEntity"
FOLDER = "org.sagebionetworks.repo.model.Folder"


class FakeSynapse:
    """
    In-memory Synapse behind fakes of the synapseclient calls report.py makes (patched in
    below): entities by parent and name, uploads, each RecordSet's versions, curation tasks,
    views and messages.
    """

    def __init__(self):
        self.entities = {}  # (parent ID, name) → {"id", "type", "version"}
        self.uploads = []  # (text, kwargs) of each file handle uploaded
        self.record_sets = {}  # ID → the kwargs each version was stored with
        self.tasks = []  # each FakeCurationTask stored
        self.views = {}  # ID → the kwargs it was created with
        self.messages = []  # (body, retry_policy) of each POST /message
        self.bindings = {}  # entity ID → the JSON Schema $id bound to it
        self._next = 100

    def rest_post_async(self, uri, *, body, retry_policy):
        assert uri == "/message"
        self.messages.append((json.loads(body), retry_policy))
        return {"id": str(len(self.messages))}

    def new_id(self):
        self._next += 1
        return f"syn{self._next}"

    def put(self, path, parent="syn1", kind=FILE, version=1):
        """Folders down to path's, then path itself (a file by default); its ID."""
        *folders, name = path.split("/")
        for folder in folders:
            parent = self.put(folder, parent, FOLDER) if folder else parent
        key = (parent, name)
        if key not in self.entities:
            self.entities[key] = {"id": self.new_id(), "type": kind, "version": version}
        return self.entities[key]["id"]


def fake_find_entity_id(name, parent, *, synapse_client):
    entity = synapse_client.entities.get((parent, name))
    return entity and entity["id"]


class FakeFolder:
    def __init__(self, *, id, name):
        assert name, "a name, so that the walk need not get the folder"
        self.id, self.name = id, name

    def walk(self, *, include_types, synapse_client):
        assert include_types == ["folder", "file"]
        yield from _walk(synapse_client, self.name, self.id)


def _walk(syn, path, folder_id):
    """os.walk's order, with EntityHeader-like children, as Folder.walk()."""
    children = [
        SimpleNamespace(name=name, id=e["id"], type=e["type"], version_number=e["version"])
        for (parent, name), e in syn.entities.items()
        if parent == folder_id
    ]
    folders = [c for c in children if c.type == FOLDER]
    yield (path, folder_id), folders, [c for c in children if c.type != FOLDER]
    for folder in folders:
        yield from _walk(syn, f"{path}/{folder.name}", folder.id)


def fake_upload(syn, text, **kwargs):
    syn.uploads.append((text, kwargs))
    return f"fh{len(syn.uploads)}"


class FakeRecordSet:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def store(self, *, synapse_client):
        # Like RecordSet.store() with create_or_update: found by parent and name, then a version
        syn, kwargs = synapse_client, self.kwargs
        key = (kwargs["parent_id"], kwargs["name"])
        if key not in syn.entities:
            syn.entities[key] = {"id": syn.new_id(), "type": "RecordSet", "version": 0}
        entity = syn.entities[key]
        entity["version"] += 1
        syn.record_sets.setdefault(entity["id"], []).append(kwargs)
        self.id, self.version_number = entity["id"], entity["version"]
        return self

    def bind_schema(self, *, json_schema_uri, synapse_client):
        synapse_client.bindings[self.id] = json_schema_uri


class FakeCurationTask:
    def __init__(self, **kwargs):
        self.kwargs, self.data_type = kwargs, kwargs["data_type"]
        self.task_properties = kwargs["task_properties"]

    @classmethod
    def list(cls, *, project_id, synapse_client):
        return (t for t in synapse_client.tasks if t.kwargs["project_id"] == project_id)

    def store(self, *, synapse_client):
        # Only ever created: an update would clear the task's due date
        assert self.data_type not in {t.data_type for t in synapse_client.tasks}
        self.task_id = 10 + len(synapse_client.tasks)
        synapse_client.tasks.append(self)
        return self


class FakeEntityView:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def store(self, *, synapse_client):
        syn = synapse_client
        self.id = syn.put(self.kwargs["name"], self.kwargs["parent_id"], kind="EntityView")
        syn.views[self.id] = self.kwargs
        return self


@pytest.fixture
def syn(monkeypatch):
    monkeypatch.setattr(report, "find_entity_id", fake_find_entity_id)
    monkeypatch.setattr(report, "Folder", FakeFolder)
    monkeypatch.setattr(report, "multipart_upload_string_async", fake_upload)
    # The fakes return their results, not coroutines
    monkeypatch.setattr(report, "wrap_async_to_sync", lambda value: value)
    monkeypatch.setattr(report, "RecordSet", FakeRecordSet)
    monkeypatch.setattr(report, "CurationTask", FakeCurationTask)
    monkeypatch.setattr(report, "EntityView", FakeEntityView)
    world = FakeSynapse()
    world.put("intake-reports", kind=FOLDER)
    return world


RUN = {
    "runId": "run-1",
    "bucket": "provider-a",
    "prefix": "src-01/fx-01/",
    "sourceId": "src-01",
    "batchId": "fx-01",
    "rejected": False,
    "filesAssigneeId": None,
    "reportSchema": None,
    "notify": {"contributors": [], "failure": [], "success": []},
    "storage": {"projectId": "syn1", "reportFolderId": "syn101"},
}
FINDINGS = "SUCCEEDED_WITH_FINDINGS"


def _row(path, status="REGISTERED", **fields):
    """A report row as Finalize has it: every column, and the file's annotations."""
    return {
        **dict.fromkeys(report.COLUMNS),
        "batchId": "fx-01",
        "relativePath": path,
        "status": status,
        "checksumVerification": "UNVERIFIED",
        "missingMetadata": [],
        "annotations": {},
        **fields,
    }


def _csv(text):
    return list(csv.reader(io.StringIO(text), escapechar="\\", doublequote=False))


def test_csv_has_the_columns_in_order_then_each_annotation_key_sorted():
    rows = [
        _row("a.csv", annotations={"modality": "clinical_tabular", "recordCount": 3}),
        _row("b.ndjson", annotations={"resourceType": "Patient", "modality": "fhir"}),
    ]
    header, a, b = _csv(report.csv_text(rows))
    assert header == [*report.COLUMNS, "modality", "recordCount", "resourceType"]
    assert header[:12] == [
        "batchId",
        "relativePath",
        "status",
        "expectedSize",
        "observedSize",
        "expectedMd5",
        "checksumVerification",
        "missingMetadata",
        "s3VersionId",
        "fileHandleId",
        "entityId",
        "message",
    ]
    # A key a row does not have is empty
    assert a[12:] == ["clinical_tabular", "3", ""]
    assert b[12:] == ["fhir", "", "Patient"]


def test_csv_encodes_lists_as_json_booleans_lowercase_and_none_empty():
    row = _row(
        "a.csv",
        expectedSize=5,
        missingMetadata=["recordCount", "submittedBy"],
        annotations={"fileSetId": ["set-1", "set-2"], "synthetic": False, "containsDates": True},
    )
    header, line = _csv(report.csv_text([row]))
    cells = dict(zip(header, line))
    assert cells["missingMetadata"] == '["recordCount", "submittedBy"]'
    assert json.loads(cells["fileSetId"]) == ["set-1", "set-2"]
    assert (cells["synthetic"], cells["containsDates"]) == ("false", "true")
    assert cells["expectedSize"] == "5"
    assert cells["observedSize"] == cells["entityId"] == ""


def test_csv_escapes_quotes_backslashes_commas_and_newlines():
    message = "schema: $.x: 'a' does not match \"^\\d+$\", or\na, b"
    text = report.csv_text([_row("a.csv", message=message)])
    # Synapse reads a lone backslash as an escape (CsvTableDescriptor's default)
    assert "\\\\d" in text
    assert _csv(text)[1][11] == message


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_cells_a_spreadsheet_would_run_as_formulas_start_with_a_quote(start):
    value = f'{start}HYPERLINK("https://example.org")'
    row = _row(
        f"{start}a.csv", batchId=f"{start}fx-01", message=value, annotations={"resourceType": value}
    )

    header, line = _csv(report.csv_text([row]))

    cells = dict(zip(header, line))
    assert cells["message"] == cells["resourceType"] == "'" + value
    # The upsert key's columns keep a leading + or -
    quote = "" if start in "+-" else "'"
    assert cells["relativePath"] == f"{quote}{start}a.csv"
    assert cells["batchId"] == f"{quote}{start}fx-01"


def test_csv_of_no_rows_is_the_header():
    assert report.csv_text([]) == ",".join(report.COLUMNS) + "\n"


def test_batch_folder_is_the_folder_at_the_prefix(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    assert report.batch_folder(syn, "syn1", "src-01/fx-01/") == folder_id


@pytest.mark.parametrize("prefix", ["src-01/fx-02/", "src-02/fx-01/", ""])
def test_no_batch_folder(syn, prefix):
    # Nothing was indexed there, or the sidecar was at the bucket's root
    syn.put("src-01/fx-01", kind=FOLDER)
    assert report.batch_folder(syn, "syn1", prefix) is None


def test_orphaned_rows_are_the_files_no_row_names(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    syn.put("src-01/fx-01/a.csv")
    syn.put("src-01/fx-01/sub/deep/b.csv")
    gone = syn.put("src-01/fx-01/sub/gone.csv", version=3)
    syn.put("src-01/fx-01/old.csv")
    # Another batch's file
    syn.put("src-01/fx-02/c.csv")
    rows = [_row("a.csv"), _row("sub/deep/b.csv", "MISSING"), _row("old.csv", "UNEXPECTED")]

    assert report.orphaned_rows(syn, RUN, folder_id, rows) == [
        _row(
            "sub/gone.csv",
            "ORPHANED",
            entityId=f"{gone}.3",
            message="in Synapse, but neither in the sidecar nor in S3",
        )
    ]


def test_no_orphaned_rows_without_a_batch_folder(syn):
    assert report.orphaned_rows(syn, RUN, None, [_row("a.csv")]) == []


def test_publish_uploads_the_csv_to_synapse_storage(syn):
    rows = [_row("a.csv", "MISSING")]
    report.publish(syn, RUN, rows, None, FINDINGS)
    ((text, kwargs),) = syn.uploads
    assert text == report.csv_text(rows)
    assert kwargs == {
        "dest_file_name": "intake-report src-01 fx-01.csv",
        "content_type": "text/csv",
        # Synapse's own S3, not the provider bucket (the project's upload destination)
        "storage_location_id": 1,
        "preview": False,
    }


def test_each_run_stores_a_new_version_of_the_batchs_record_set(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    report.publish(syn, RUN, [_row("a.csv")], folder_id, "SUCCEEDED")
    report.publish(
        syn, {**RUN, "runId": "run-2"}, [_row("a.csv"), _row("b.csv")], folder_id, "SUCCEEDED"
    )

    record_set_id = syn.entities[("syn101", "intake-report src-01 fx-01")]["id"]
    first, second = syn.record_sets[record_set_id]
    assert syn.entities[("syn101", "intake-report src-01 fx-01")]["version"] == 2
    assert (first["data_file_handle_id"], second["data_file_handle_id"]) == ("fh1", "fh2")
    for stored in (first, second):
        assert stored["parent_id"] == "syn101"  # the intake-reports folder
        assert stored["upsert_keys"] == ["batchId", "relativePath"]
        assert stored["csv_descriptor"].is_first_line_header is True
        assert stored["csv_descriptor"].escape_character == "\\"
        assert stored["csv_descriptor"].line_end == "\n"
        # The folder that holds this batchId, which ResolveStorage compares
        assert stored["annotations"] == {"batchFolder": ["s3://provider-a/src-01/fx-01/"]}


@pytest.mark.parametrize("schema_id", ["org.example-intake.report-0.1.0", None])
def test_the_report_schema_is_bound_to_the_record_set(syn, schema_id):
    report.publish(syn, {**RUN, "reportSchema": schema_id}, [_row("a.csv")], None, FINDINGS)
    record_set_id = syn.entities[("syn101", "intake-report src-01 fx-01")]["id"]
    assert syn.bindings == ({record_set_id: schema_id} if schema_id else {})


FILES_TASK = "files:src-01:fx-01"


def _tasks(syn):
    """{dataType: the kwargs the task was created with}"""
    return {task.data_type: task.kwargs for task in syn.tasks}


def test_a_task_without_a_team_is_unassigned(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    report.publish(syn, RUN, [_row("a.csv")], folder_id, "SUCCEEDED")
    assert _tasks(syn)[FILES_TASK]["assignee_principal_id"] is None


def test_a_registered_file_gets_the_batch_a_file_view_and_a_files_task(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    run = {**RUN, "filesAssigneeId": "3629182"}
    a = _row(
        "a.csv",
        annotations={
            "modality": "clinical_tabular",
            "recordCount": 3,
            "samplingRate": 250.0,
            "synthetic": True,
            "fileSetId": "set-1",
            "ext.ta2_fdna.cohort": "a",
        },
    )
    b = _row("b.csv", "MISSING", annotations={"recordCount": 4, "fileSetId": ["set-1", "set-2"]})
    report.publish(syn, run, [a, b], folder_id, FINDINGS)
    report.publish(syn, {**run, "runId": "run-2"}, [a, _row("b.csv")], folder_id, "SUCCEEDED")

    # Each made once
    ((view_id, view),) = syn.views.items()
    assert syn.entities[("syn101", "files src-01 fx-01")]["id"] == view_id
    assert view["scope_ids"] == {folder_id}  # the batch folder, subfolders included
    assert view["view_type_mask"] == report.ViewTypeMask.FILE
    assert view["include_default_columns"] is True
    # A column per annotation key the rows have, of its values' type: a list in any row makes
    # a list column
    assert {c.name: c.column_type for c in view["columns"]} == {
        "modality": report.ColumnType.STRING,
        "recordCount": report.ColumnType.INTEGER,
        "samplingRate": report.ColumnType.DOUBLE,
        "synthetic": report.ColumnType.BOOLEAN,
        "fileSetId": report.ColumnType.STRING_LIST,
        "ext.ta2_fdna.cohort": report.ColumnType.STRING,
    }
    assert list(_tasks(syn)) == [FILES_TASK]
    task = _tasks(syn)[FILES_TASK]
    assert task["project_id"] == "syn1"
    assert task["assignee_principal_id"] == "3629182"  # the data managers' team
    # The sample-sheet generator takes only a file-based task
    assert task["task_properties"] == report.FileBasedMetadataTaskProperties(
        upload_folder_id=folder_id, file_view_id=view_id
    )


def test_no_file_view_until_a_file_is_registered(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    report.publish(
        syn, RUN, [_row("a.csv", "MISSING"), _row("b.csv", "ERROR")], folder_id, "FAILED"
    )
    assert syn.views == {}
    assert syn.tasks == []


def test_publish_returns_the_record_set_the_files_task_and_the_view(syn):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    first = report.publish(syn, RUN, [_row("a.csv", "MISSING")], folder_id, FINDINGS)
    # The files task made once a file is registered
    run = {**RUN, "runId": "run-2"}
    second = report.publish(syn, run, [_row("a.csv")], folder_id, "SUCCEEDED")

    record_set_id = syn.entities[("syn101", "intake-report src-01 fx-01")]["id"]
    view_id = syn.entities[("syn101", "files src-01 fx-01")]["id"]
    (files_task,) = syn.tasks
    assert first == {
        "recordSetId": record_set_id,
        "recordSetVersion": 1,
        "filesTaskId": None,
        "fileViewId": None,
    }
    assert second == {
        **first,
        "recordSetVersion": 2,
        "filesTaskId": files_task.task_id,
        "fileViewId": view_id,
    }


def test_a_files_task_takes_the_view_a_failed_run_made(syn):
    # The view was made, then the run failed before its task
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    view_id = syn.put("files src-01 fx-01", "syn101", kind="EntityView")
    report.publish(syn, RUN, [_row("a.csv")], folder_id, "SUCCEEDED")
    assert syn.views == {}
    assert _tasks(syn)[FILES_TASK]["task_properties"].file_view_id == view_id


def test_a_rejected_run_writes_only_its_report_and_a_message(syn):
    # A batch that was indexed before, then rejected
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    syn.put("src-01/fx-01/a.csv")
    rows = [
        _row("_sidecar.json", "ERROR", message="unsupported sidecar version 9.9.9"),
        _row("a.csv", "ERROR", message="not registered: the sidecar was rejected"),
    ]
    report.publish(syn, {**RUN, "rejected": True, "notify": NOTIFY}, rows, folder_id, FINDINGS)

    # The CSV and the message's body
    assert [kwargs.get("content_type") for _, kwargs in syn.uploads] == ["text/csv", "text/plain"]
    record_set_id = syn.entities[("syn101", "intake-report src-01 fx-01")]["id"]
    assert len(syn.record_sets[record_set_id]) == 1
    assert syn.tasks == []
    assert len(syn.messages) == 1
    assert syn.views == {}


NOTIFY = {"contributors": ["11", "12"], "failure": ["21", "11"], "success": ["31"]}


@pytest.mark.parametrize(
    "outcome, recipients",
    [
        ("SUCCEEDED", ["31"]),
        # A finding, a rejection included, is the contributors' to fix: every list, each user once
        (FINDINGS, ["11", "12", "21", "31"]),
        ("FAILED", ["21", "11"]),
    ],
)
def test_one_message_per_run_to_the_outcomes_lists(syn, outcome, recipients):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    report.publish(syn, {**RUN, "notify": NOTIFY}, [_row("a.csv")], folder_id, outcome)

    ((message, retry_policy),) = syn.messages
    assert message["recipients"] == recipients
    assert (
        message["subject"]
        == {
            "SUCCEEDED": "RAPID intake: succeeded",
            FINDINGS: "RAPID intake: succeeded with findings",
            "FAILED": "RAPID intake: failed",
        }[outcome]
    )
    # The 429 retries end well inside the Lambda's 15 minutes
    assert retry_policy == {"retry_max_wait_before_failure": 120}
    body, kwargs = syn.uploads[-1]
    assert message["fileHandleId"] == f"fh{len(syn.uploads)}"
    assert kwargs == {"content_type": "text/plain"}
    record_set_id = syn.entities[("syn101", "intake-report src-01 fx-01")]["id"]
    notice, link, run_id = body.splitlines()
    assert notice == report.NOTICES[outcome]
    assert link == f"https://www.synapse.org/Synapse:{record_set_id}"
    assert run_id == "Run ID: run-1"


def test_the_message_has_no_path_or_finding(syn):
    rows = [_row("participant-0001/visits.csv", "MISSING", message="not in S3")]
    report.publish(syn, {**RUN, "notify": NOTIFY}, rows, None, FINDINGS)
    body, _ = syn.uploads[-1]
    ((message, _),) = syn.messages
    for text in (body, message["subject"]):
        assert "participant-0001" not in text
        assert "not in S3" not in text
        assert "fx-01" not in text


@pytest.mark.parametrize(
    "notify",
    [
        {"contributors": [], "failure": [], "success": []},
        # Only lists this outcome does not message
        {"contributors": ["11"], "failure": ["21"], "success": []},
    ],
)
def test_no_message_without_recipients(syn, notify):
    folder_id = syn.put("src-01/fx-01", kind=FOLDER)
    report.publish(syn, {**RUN, "notify": notify}, [_row("a.csv")], folder_id, "SUCCEEDED")
    assert syn.messages == []
    assert len(syn.uploads) == 1  # the CSV only
