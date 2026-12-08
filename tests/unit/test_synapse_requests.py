"""
The Synapse requests the pipeline makes, as synapseclient sends them: report.publish and the
setup script's ensure_upload_task run on a real synapseclient.Synapse whose HTTP goes to
SynapseServer, an in-memory Synapse REST API that records each request and answers in the
shapes of https://rest-docs.synapse.org.
"""

import hashlib
import json
import re
from urllib.parse import parse_qs

import httpx
import pytest
import requests
import synapseclient

import report
from tests.unit.test_setup_synapse_projects import setup

REPO = "https://repo-prod.prod.sagebase.org/repo/v1"
FILE = "https://file-prod.prod.sagebase.org/file/v1"
S3 = "https://s3.amazonaws.com"
FOLDER = "org.sagebionetworks.repo.model.Folder"
RECORD_SET = "org.sagebionetworks.repo.model.RecordSet"
ENTITY_VIEW = "org.sagebionetworks.repo.model.table.EntityView"
FILE_BASED_TASK = "org.sagebionetworks.repo.model.curation.metadata.FileBasedMetadataTaskProperties"
TABLE = "org.sagebionetworks.repo.model.table."
# Two of a file view's default columns, as GET /column/tableview/defaults gives them
DEFAULT_COLUMNS = [
    {"id": "1", "name": "id", "columnType": "ENTITYID"},
    {"id": "2", "name": "name", "columnType": "STRING", "maximumSize": 256},
]


class SynapseServer:
    """
    An in-memory Synapse REST API: entities, their annotations, column models, file handles
    (each upload's), curation tasks and messages. Each request is kept in requests as (method,
    path, query, body), the body parsed from JSON except an S3 part's bytes.

    resume_uploads: answer a multipart upload request identical to a completed one with that
    upload's status and file handle, rather than start a new upload.
    """

    def __init__(self):
        self.resume_uploads = False
        self.requests = []
        self.entities = {}  # ID -> the entity's JSON
        self.annotations = {}  # entity ID -> its Annotations2's annotations
        self.columns = {c["id"]: c for c in DEFAULT_COLUMNS}  # ID -> ColumnModel
        self.uploads = {}  # upload ID -> {"request", "bytes", "fileHandleId" once complete}
        self.file_handles = {}  # ID -> S3FileHandle
        self.jobs = {}  # async job token -> its response body
        self.tasks = []  # each CurationTask
        self._next = 100

    def new_id(self):
        self._next += 1
        return self._next

    def create(self, **entity):
        """A new entity, a folder unless entity has a concreteType; its ID."""
        entity_id = f"syn{self.new_id()}"
        self.entities[entity_id] = {
            "concreteType": FOLDER,
            **entity,
            "id": entity_id,
            "etag": f"etag-{self.new_id()}",
        }
        return entity_id

    def sent(self, method, path):
        """The bodies of the requests to method and path (a regex), in order."""
        return [b for m, p, _, b in self.requests if m == method and re.fullmatch(path, p)]

    def of_type(self, concrete_type):
        return [e for e in self.entities.values() if e["concreteType"] == concrete_type]

    def content(self, file_handle_id):
        """The bytes uploaded to the file handle, as text."""
        (upload,) = [u for u in self.uploads.values() if u.get("fileHandleId") == file_handle_id]
        return upload["bytes"].decode()

    def view_columns(self, view):
        """The view's columns in order, {name: its ColumnModel without the ID}."""
        return {
            self.columns[c]["name"]: {k: v for k, v in self.columns[c].items() if k != "id"}
            for c in view["columnIds"]
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url.copy_with(query=None))
        query = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        body = request.content
        if not url.startswith(S3):
            body = json.loads(body) if body else None
        path = url
        for base in (REPO, FILE, S3):
            path = path.removeprefix(base)
        self.requests.append((request.method, path, query, body))
        status, answer = self.answer(request.method, path, query, body)
        return httpx.Response(status, json=answer)

    def answer(self, method, path, query, body):
        match (method, *path.strip("/").split("/")):
            # A multipart upload: start it, presign each part, PUT each to S3, add each, complete
            case ("POST", "file", "multipart"):
                return 201, self._start_upload(body)
            case ("POST", "file", "multipart", upload_id, "presigned", "url", "batch"):
                return 201, {
                    "partPresignedUrls": [
                        {
                            "partNumber": n,
                            "uploadPresignedUrl": f"{S3}/proddata.sagebase.org/{upload_id}/{n}",
                        }
                        for n in body["partNumbers"]
                    ]
                }
            case ("PUT", "proddata.sagebase.org", upload_id, _):
                self.uploads[upload_id]["bytes"] += body
                return 200, None
            case ("PUT", "file", "multipart", upload_id, "add", part):
                return 200, {
                    "uploadId": upload_id,
                    "partNumber": int(part),
                    "addPartState": "ADD_SUCCESS",
                }
            case ("PUT", "file", "multipart", upload_id, "complete"):
                return 200, self._complete_upload(upload_id)
            case ("POST", "entity", "child"):
                for entity in self.entities.values():
                    if (entity["parentId"], entity["name"]) == (
                        body["parentId"],
                        body["entityName"],
                    ):
                        return 200, {"id": entity["id"]}
                return 404, {"reason": "The entity does not exist"}
            case ("POST", "entity"):
                entity_id = self.create(**body, versionNumber=1, isLatestVersion=True)
                return 201, self.entities[entity_id]
            case ("POST", "entity", "bundle2", "create"):
                entity_id = self.create(**body["entity"], versionNumber=1, isLatestVersion=True)
                return 201, {"entity": self.entities[entity_id]}
            # Only an entity's latest version is ever read
            case ("POST", "entity", entity_id, "bundle2") | (
                "POST",
                "entity",
                entity_id,
                "version",
                _,
                "bundle2",
            ):
                return 200, self._bundle(entity_id)
            case ("PUT", "entity", entity_id):
                entity = self.entities[entity_id]
                version = entity["versionNumber"] + (query.get("newVersion") == "true")
                entity.update(body, versionNumber=version, etag=f"etag-{self.new_id()}")
                return 200, entity
            case ("PUT", "entity", entity_id, "annotations2"):
                self.entities[entity_id]["etag"] = f"etag-{self.new_id()}"
                self.annotations[entity_id] = body["annotations"]
                return 200, self._annotations2(entity_id)
            case ("GET", "column", "tableview", "defaults"):
                return 200, {
                    "concreteType": "org.sagebionetworks.repo.model.ListWrapper",
                    "list": DEFAULT_COLUMNS,
                }
            case ("POST", "column", "batch"):
                return 201, {**body, "list": [self._column(c) for c in body["list"]]}
            case ("POST", "entity", entity_id, "table", "transaction", "async", "start"):
                return 201, {"token": self._change_schema(entity_id, body)}
            case ("GET", "entity", _, "table", "transaction", "async", "get", token):
                return 200, self.jobs[token]
            case ("POST", "curation", "task", "list"):
                return 200, {"page": [t for t in self.tasks if t["projectId"] == body["projectId"]]}
            case ("POST", "curation", "task"):
                self.tasks.append(
                    {
                        **body,
                        "taskId": self.new_id(),
                        "etag": f"etag-{self.new_id()}",
                        "createdOn": "2026-12-10T00:00:00.000Z",
                        "createdBy": "1234567",
                    }
                )
                return 201, self.tasks[-1]
            case ("POST", "message"):
                return 201, {**body, "id": str(self.new_id()), "createdBy": "1234567"}
        raise AssertionError(f"Not a request this server answers: {method} {path} {body}")

    def _start_upload(self, request):
        """The MultipartUploadStatus of a MultipartUploadRequest."""
        for upload_id, upload in self.uploads.items():
            if self.resume_uploads and upload["request"] == request and "fileHandleId" in upload:
                return self._completed(upload_id)
        upload_id = str(self.new_id())
        self.uploads[upload_id] = {"request": request, "bytes": b""}
        return {"uploadId": upload_id, "state": "UPLOADING", "partsState": "0"}

    def _complete_upload(self, upload_id):
        upload = self.uploads[upload_id]
        upload["fileHandleId"] = str(self.new_id())
        request = upload["request"]
        self.file_handles[upload["fileHandleId"]] = {
            "id": upload["fileHandleId"],
            "concreteType": "org.sagebionetworks.repo.model.file.S3FileHandle",
            "fileName": request["fileName"],
            "contentType": request["contentType"],
            "contentMd5": request["contentMD5Hex"],
            "contentSize": len(upload["bytes"]),
            "storageLocationId": request["storageLocationId"] or 1,
        }
        return self._completed(upload_id)

    def _completed(self, upload_id):
        return {
            "uploadId": upload_id,
            "state": "COMPLETED",
            "partsState": "1",
            "resultFileHandleId": self.uploads[upload_id]["fileHandleId"],
        }

    def _annotations2(self, entity_id):
        return {
            "id": entity_id,
            "etag": self.entities[entity_id]["etag"],
            "annotations": self.annotations.get(entity_id, {}),
        }

    def _bundle(self, entity_id):
        entity = self.entities[entity_id]
        handle = self.file_handles.get(entity.get("dataFileHandleId"))
        return {
            "entity": entity,
            "entityType": entity["concreteType"].rpartition(".")[2].lower(),
            "annotations": self._annotations2(entity_id),
            "fileHandles": [handle] if handle else [],
            "restrictionInformation": {
                "objectId": int(entity_id.removeprefix("syn")),
                "restrictionLevel": "OPEN",
                "hasUnmetAccessRequirement": False,
            },
        }

    def _column(self, model):
        """The ColumnModel with model's fields, created if new: the same fields, the same ID."""
        fields = {k: v for k, v in model.items() if k not in ("id", "concreteType")}
        for column in self.columns.values():
            if {k: v for k, v in column.items() if k != "id"} == fields:
                return column
        column = {"id": str(self.new_id()), **fields}
        self.columns[column["id"]] = column
        return column

    def _change_schema(self, entity_id, transaction):
        """Run a TableUpdateTransactionRequest of one TableSchemaChangeRequest; its job token."""
        (change,) = transaction["changes"]
        assert change["concreteType"] == TABLE + "TableSchemaChangeRequest"
        self.entities[entity_id]["columnIds"] = change["orderedColumnIds"]
        token = str(self.new_id())
        self.jobs[token] = {
            "concreteType": TABLE + "TableUpdateTransactionResponse",
            "results": [
                {
                    "concreteType": TABLE + "TableSchemaChangeResponse",
                    "schema": [self.columns[c] for c in change["orderedColumnIds"]],
                }
            ],
        }
        return token


class NoNetwork(requests.Session):
    """Fails any request synapseclient would make outside the mock transport."""

    def request(self, method, url, *args, **kwargs):
        raise AssertionError(f"A request outside the mock transport: {method} {url}")


@pytest.fixture
def server():
    return SynapseServer()


@pytest.fixture
def syn(server, tmp_path):
    """A real Synapse client whose every request goes to the server."""
    client = synapseclient.Synapse(
        skip_checks=True,
        silent=True,
        cache_client=False,
        configPath=str(tmp_path / "no-synapse-config"),
        cache_root_dir=str(tmp_path / "cache"),
        requests_session=NoNetwork(),
        requests_session_storage=httpx.Client(transport=httpx.MockTransport(server)),
    )
    # The same client in every event loop: wrap_async_to_sync runs each call in a new one
    async_client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    client._get_requests_session_async_synapse = lambda asyncio_event_loop: async_client
    return client


PROJECT_ID = "syn1"


def _batch(server, **run):
    """Make a batch folder and a report folder in the server; the batch folder's ID and a run."""
    report_folder = server.create(name="intake-reports", parentId=PROJECT_ID)
    source_folder = server.create(name="src-01", parentId=PROJECT_ID)
    folder_id = server.create(name="fx-01", parentId=source_folder)
    return folder_id, {
        "runId": "run-1",
        "bucket": "provider-a",
        "prefix": "src-01/fx-01/",
        "sourceId": "src-01",
        "batchId": "fx-01",
        "rejected": False,
        "filesAssigneeId": "3629182",
        "reportSchema": None,
        "notify": {"contributors": [], "failure": [], "success": []},
        "storage": {"projectId": PROJECT_ID, "reportFolderId": report_folder},
        **run,
    }


def _row(path, status="REGISTERED", **annotations):
    return {
        **dict.fromkeys(report.COLUMNS),
        "batchId": "fx-01",
        "relativePath": path,
        "status": status,
        "checksumVerification": "UNVERIFIED",
        "missingMetadata": [],
        "annotations": annotations,
    }


def test_publish_creates_the_files_task_as_a_file_based_task_on_the_batch_folder(server, syn):
    folder_id, run = _batch(server)
    report.publish(syn, run, [_row("a.csv")], folder_id, "SUCCEEDED")

    (view,) = server.of_type(ENTITY_VIEW)
    assert server.sent("POST", "/curation/task") == [
        {
            "dataType": "files:src-01:fx-01",
            "projectId": PROJECT_ID,
            "instructions": report.FILES_INSTRUCTIONS,
            "assigneePrincipalId": "3629182",
            "taskProperties": {
                "concreteType": FILE_BASED_TASK,
                "uploadFolderId": folder_id,
                "fileViewId": view["id"],
            },
        }
    ]
    # publish's lookup, then CurationTask.store()'s
    assert server.sent("POST", "/curation/task/list") == [{"projectId": PROJECT_ID}] * 2


def test_a_files_task_without_an_assignee_is_sent_without_one(server, syn):
    folder_id, run = _batch(server, filesAssigneeId=None)
    report.publish(syn, run, [_row("a.csv")], folder_id, "SUCCEEDED")
    (task,) = server.sent("POST", "/curation/task")
    assert "assigneePrincipalId" not in task


def test_a_second_publish_finds_the_files_task_in_synapses_list(server, syn):
    folder_id, run = _batch(server)
    first = report.publish(syn, run, [_row("a.csv")], folder_id, "SUCCEEDED")
    second = report.publish(syn, {**run, "runId": "run-2"}, [_row("a.csv")], folder_id, "SUCCEEDED")

    assert len(server.sent("POST", "/curation/task")) == 1
    assert len(server.of_type(ENTITY_VIEW)) == 1
    assert second["filesTaskId"] == first["filesTaskId"] == server.tasks[0]["taskId"]
    assert second["fileViewId"] == first["fileViewId"]


def test_publish_stores_the_csv_in_synapse_storage_as_the_record_sets_file(server, syn):
    folder_id, run = _batch(server)
    rows = [_row("a.csv"), _row("b.csv", "MISSING")]
    report.publish(syn, run, rows, folder_id, "SUCCEEDED")

    text = report.csv_text(rows)
    csv_upload = server.sent("POST", "/file/multipart")[0]
    del csv_upload["partSizeBytes"]  # synapseclient's choice
    assert csv_upload == {
        "concreteType": "org.sagebionetworks.repo.model.file.MultipartUploadRequest",
        "contentType": "text/csv",
        "contentMD5Hex": hashlib.md5(text.encode()).hexdigest(),
        "fileName": "intake-report src-01 fx-01.csv",
        "fileSizeBytes": len(text.encode()),
        "generatePreview": False,
        # Synapse's own S3, not the provider bucket that is the project's upload destination
        "storageLocationId": 1,
    }
    (record_set,) = server.sent("POST", "/entity")
    assert server.content(record_set["dataFileHandleId"]) == text
    assert record_set == {
        "concreteType": RECORD_SET,
        "name": "intake-report src-01 fx-01",
        "parentId": run["storage"]["reportFolderId"],
        "dataFileHandleId": record_set["dataFileHandleId"],
        "upsertKey": ["batchId", "relativePath"],
        "csvDescriptor": {
            "separator": ",",
            "quoteCharacter": '"',
            "escapeCharacter": "\\",
            "lineEnd": "\n",
            "isFirstLineHeader": True,
        },
    }
    # The RecordSet has no annotations
    assert server.sent("PUT", r"/entity/syn\d+/annotations2") == []


def test_publish_creates_a_file_view_of_the_batch_folder_with_a_column_per_annotation(server, syn):
    folder_id, run = _batch(server)
    rows = [
        _row("a.csv", modality="clinical_tabular", recordCount=3, synthetic=True, fileSetId="s"),
        _row("b.csv", samplingRate=250.0, fileSetId=["s", "t"]),
    ]
    report.publish(syn, run, rows, folder_id, "SUCCEEDED")

    (create,) = server.sent("POST", "/entity/bundle2/create")
    assert create == {
        "entity": {
            "concreteType": ENTITY_VIEW,
            "name": "files src-01 fx-01",
            "parentId": run["storage"]["reportFolderId"],
            # The batch folder's files, its subfolders' included; synapseclient drops the "syn"
            "scopeIds": [folder_id.removeprefix("syn")],
            "viewTypeMask": 1,  # files
            # The columns are set next, by a schema change
            "columnIds": [],
        }
    }
    (view,) = server.of_type(ENTITY_VIEW)
    assert server.view_columns(view) == {
        "fileSetId": {"name": "fileSetId", "columnType": "STRING_LIST", "maximumSize": 256},
        "modality": {"name": "modality", "columnType": "STRING", "maximumSize": 256},
        "recordCount": {"name": "recordCount", "columnType": "INTEGER"},
        "samplingRate": {"name": "samplingRate", "columnType": "DOUBLE"},
        "synthetic": {"name": "synthetic", "columnType": "BOOLEAN"},
        # Synapse's default columns of a file view
        "id": {"name": "id", "columnType": "ENTITYID"},
        "name": {"name": "name", "columnType": "STRING", "maximumSize": 256},
    }


def test_publish_messages_the_outcome_lists_a_body_without_a_path(server, syn):
    folder_id, run = _batch(server, notify={"contributors": ["11"], "failure": ["21", "11"]})
    report.publish(syn, run, [_row("participant-0001/visits.csv", "MISSING")], folder_id, "FAILED")

    (record_set,) = server.of_type(RECORD_SET)
    (message,) = server.sent("POST", "/message")
    assert message == {
        "recipients": ["21", "11"],
        "subject": "RAPID intake: failed",
        "fileHandleId": message["fileHandleId"],
    }
    body = server.content(message["fileHandleId"])
    assert body == (
        f"{report.NOTICES['FAILED']}\nhttps://www.synapse.org/Synapse:{record_set['id']}\n"
        "Run ID: run-1\n"
    )
    for text in (body, message["subject"]):
        assert "participant-0001" not in text
        assert "fx-01" not in text
    # The body is a text file in Synapse's default storage, like any message's
    assert server.file_handles[message["fileHandleId"]]["contentType"] == "text/plain"
    assert server.sent("POST", "/file/multipart")[-1]["storageLocationId"] is None


@pytest.mark.parametrize(
    "resume_uploads, reuploaded, version",
    [
        # Synapse starts a new upload of the same CSV: a new file handle, so a new version
        (False, True, 2),
        # Synapse answers with the earlier upload's file handle: the RecordSet is unchanged
        (True, False, 1),
    ],
)
def test_the_same_report_is_a_new_version_only_if_its_upload_gives_a_new_file_handle(
    server, syn, resume_uploads, reuploaded, version
):
    server.resume_uploads = resume_uploads
    folder_id, run = _batch(server)
    rows = [_row("a.csv", "MISSING")]
    report.publish(syn, run, rows, folder_id, "FAILED")
    first = len(server.requests)

    published = report.publish(syn, {**run, "runId": "run-2"}, rows, folder_id, "FAILED")

    # The same upload request both times: the same name, size, MD5 and storage location
    first_upload, second_upload = server.sent("POST", "/file/multipart")
    assert first_upload == second_upload
    second = server.requests[first:]
    s3_puts = [p for m, p, _, _ in second if m == "PUT" and p.startswith("/proddata.sagebase.org/")]
    assert bool(s3_puts) == reuploaded
    updates = [
        (query, body)
        for method, path, query, body in second
        if method == "PUT" and re.fullmatch(r"/entity/syn\d+", path)
    ]
    if reuploaded:
        ((query, body),) = updates
        assert query == {"newVersion": "true"}
        assert body["versionLabel"] == "2"
    else:
        assert updates == []
    assert published["recordSetVersion"] == version


# The bucket stack's outputs, as setup reads them from cdk deploy --outputs-file
BUCKET = {"BucketName": "rapid-test-a", "SourceId": "src-01", "ContributorId": "org-01"}


def test_setup_creates_the_upload_task_on_the_sts_folder_and_a_view_of_the_project(server, syn):
    report_folder = server.create(name="intake-reports", parentId=PROJECT_ID)
    sts_folder = server.create(name="sts", parentId=PROJECT_ID)
    project = {"name": "RAPID A", "assignees": {"upload": {"team_id": 3629180}}}

    def ensure_upload_task():
        return setup.ensure_upload_task(syn, PROJECT_ID, project, sts_folder, report_folder, BUCKET)

    task_id = ensure_upload_task()

    (create,) = server.sent("POST", "/entity/bundle2/create")
    assert create == {
        "entity": {
            "concreteType": ENTITY_VIEW,
            "name": "files",
            "parentId": report_folder,
            "scopeIds": [PROJECT_ID.removeprefix("syn")],
            "viewTypeMask": 1,
            "columnIds": [],
        }
    }
    (view,) = server.of_type(ENTITY_VIEW)
    assert list(server.view_columns(view)) == ["id", "name"]  # the defaults only
    assert server.sent("POST", "/curation/task") == [
        {
            "dataType": "upload",
            "projectId": PROJECT_ID,
            "instructions": setup._upload_instructions(sts_folder, BUCKET),
            "assigneePrincipalId": "3629180",
            "taskProperties": {
                "concreteType": FILE_BASED_TASK,
                "uploadFolderId": sts_folder,
                "fileViewId": view["id"],
            },
        }
    ]
    assert task_id == server.tasks[0]["taskId"]
    # A second run finds the task in Synapse's list
    assert ensure_upload_task() == task_id
    assert len(server.sent("POST", "/curation/task")) == 1
