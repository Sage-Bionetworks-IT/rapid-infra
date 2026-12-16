"""
The Synapse requests the pipeline makes, as synapseclient sends them: report.publish and
indexer.index_file run on a real synapseclient.Synapse whose HTTP goes to SynapseServer, an
in-memory Synapse REST API that records each request and answers in the shapes of
https://rest-docs.synapse.org.
"""

import hashlib
import json
import re
from urllib.parse import parse_qs

import httpx
import pytest
import requests
import synapseclient

import indexer
import report

REPO = "https://repo-prod.prod.sagebase.org/repo/v1"
FILE = "https://file-prod.prod.sagebase.org/file/v1"
S3 = "https://s3.amazonaws.com"
FOLDER = "org.sagebionetworks.repo.model.Folder"
RECORD_SET = "org.sagebionetworks.repo.model.RecordSet"


class SynapseServer:
    """
    An in-memory Synapse REST API: entities, file handles (each upload's) and messages. Each
    request is kept in requests as (method, path, query, body), the body parsed from JSON except
    an S3 part's bytes.

    resume_uploads: answer a multipart upload request identical to a completed one with that
    upload's status and file handle, rather than start a new upload.
    """

    def __init__(self):
        self.resume_uploads = False
        self.requests = []
        self.entities = {}  # ID -> the entity's JSON
        self.uploads = {}  # upload ID -> {"request", "bytes", "fileHandleId" once complete}
        self.file_handles = {}  # ID -> S3FileHandle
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
            case ("POST", "message"):
                return 201, {**body, "id": str(self.new_id()), "createdBy": "1234567"}
            case ("POST", "externalFileHandle", "s3"):
                handle = {**body, "id": str(self.new_id())}
                self.file_handles[handle["id"]] = handle
                return 201, handle
            case ("PUT", "entity", entity_id, "annotations2"):
                entity = self.entities[entity_id]
                entity.update(annotations=body["annotations"], etag=f"etag-{self.new_id()}")
                return 200, self._annotations2(entity_id)
            # Provenance of the entity's current version
            case ("PUT", "entity", entity_id, "generatedBy"):
                entity = self.entities[entity_id]
                entity.setdefault("generatedBy", {})[entity["versionNumber"]] = query["generatedBy"]
                return 200, {"id": query["generatedBy"]}
            case ("GET", "entity", entity_id, "generatedBy"):
                entity = self.entities[entity_id]
                activity_id = entity.get("generatedBy", {}).get(entity["versionNumber"])
                if activity_id is None:
                    return 404, {"reason": "No activity"}
                return 200, {"id": activity_id}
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
            "annotations": self.entities[entity_id].get("annotations", {}),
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
    """Make a report folder in the server; a run whose reports go there."""
    report_folder = server.create(name="intake-reports", parentId=PROJECT_ID)
    return {
        "runId": "run-1",
        "bucket": "provider-a",
        "prefix": "src-01/fx-01/",
        "sourceId": "src-01",
        "batchId": "fx-01",
        "rejected": False,
        "notify": {"contributors": [], "failure": [], "success": []},
        "storage": {"projectId": PROJECT_ID, "reportFolderId": report_folder},
        **run,
    }


def _row(path, status="REGISTERED"):
    return {
        **dict.fromkeys(report.COLUMNS),
        "batchId": "fx-01",
        "relativePath": path,
        "status": status,
        "checksumVerification": "UNVERIFIED",
        "annotations": {},
    }


def test_publish_stores_the_csv_in_synapse_storage_as_the_record_sets_file(server, syn):
    run = _batch(server)
    rows = [_row("a.csv"), _row("b.csv", "MISSING")]
    report.publish(syn, run, rows, "SUCCEEDED")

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


def test_publish_messages_the_outcome_lists_a_body_without_a_path(server, syn):
    run = _batch(server, notify={"contributors": ["11"], "failure": ["21", "11"]})
    report.publish(syn, run, [_row("participant-0001/visits.csv", "MISSING")], "FAILED")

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
    run = _batch(server)
    rows = [_row("a.csv", "MISSING")]
    report.publish(syn, run, rows, "FAILED")
    first = len(server.requests)

    published = report.publish(syn, {**run, "runId": "run-2"}, rows, "FAILED")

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


def test_a_file_indexed_again_is_unchanged_then_updated_in_place_then_versioned(server, syn):
    # The same key four times, as runs of one batch index it: created; resumed (unchanged);
    # its annotations corrected (the same version); its object replaced (a new version)
    data = server.create(name="data", parentId=PROJECT_ID)

    def index(md5="0" * 32, modality="clinical_tabular"):
        start = len(server.requests)
        result = indexer.index_file(
            syn,
            bucket="provider-a",
            key="src-01/fx-01/a.csv",
            size=10,
            md5=md5,
            content_type="text/csv",
            annotations={"modality": modality},
            owned={"modality"},
            set_once=set(),
            data_folder_id=data,
            storage_location_id=9,
            activity_id="act-1",
        )
        updates = [
            q
            for m, p, q, _ in server.requests[start:]
            if m == "PUT" and re.fullmatch(r"/entity/syn\d+", p)
        ]
        return result["message"], updates

    assert index()[0] == "created"
    assert index() == ("unchanged", [])
    message, updates = index(modality="fhir")
    assert message == "annotations updated"
    assert all(q.get("newVersion") != "true" for q in updates)
    assert index(md5="1" * 32, modality="fhir")[0] == "new version"
    (file,) = [e for e in server.entities.values() if e.get("name") == "a.csv"]
    assert file["versionNumber"] == 2
    assert file["annotations"]["modality"]["value"] == ["fhir"]
    assert server.file_handles[file["dataFileHandleId"]]["contentMd5"] == "1" * 32
