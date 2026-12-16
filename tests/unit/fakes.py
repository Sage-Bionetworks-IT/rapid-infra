"""
Fakes that several test modules share: a versioned S3 with conditional writes, an in-memory
Synapse behind fake synapseclient.models classes, and Synapse's OAuth server and run API as the
executors' front doors call them over HTTP.
"""

import base64
import copy
import inspect
import hashlib
import io
import itertools
import json
import os
import time
import urllib.error
import urllib.parse
from types import SimpleNamespace

import jwt
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric import rsa
from synapseclient.core.exceptions import SynapseHTTPError
from synapseclient.models import RecordSet

UPLOAD_TASK = "org.sagebionetworks.repo.model.curation.execution.UploadTaskProperties"


def client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def traceparents(request) -> list:
    """Every traceparent header of a urllib request, whatever its case."""
    return [v for k, v in request.header_items() if k.lower() == "traceparent"]


class FakeS3:
    """Versioned S3 objects with conditional writes, listing each key's versions newest first."""

    def __init__(self):
        self.objects = (
            {}
        )  # (bucket, key) → the current version: {"body", "size", "etag", "version"}
        # (bucket, key, the version, as in objects), oldest first, including keys behind a delete
        # marker
        self.noncurrent = []
        self.listed = []  # (operation, prefix)
        self._versions = itertools.count(1)

    def put(self, bucket, key, body):
        old = self.objects.get((bucket, key))
        if old:
            self.noncurrent.append((bucket, key, old))
        self.objects[(bucket, key)] = {
            "body": body,
            "size": len(body),
            "etag": f'"{hashlib.md5(body).hexdigest()}"',
            "version": f"v{next(self._versions)}",
        }

    def delete(self, bucket, key):
        self.noncurrent.append((bucket, key, self.objects.pop((bucket, key))))

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None, ContentType=None):
        current = self.objects.get((Bucket, Key))
        if IfNoneMatch == "*" and current:
            raise client_error("PreconditionFailed", "PutObject")
        if IfMatch is not None and current is None:
            raise client_error("NoSuchKey", "PutObject")
        if IfMatch is not None and current["etag"] != IfMatch:
            raise client_error("PreconditionFailed", "PutObject")
        self.put(Bucket, Key, Body if isinstance(Body, bytes) else Body.encode())

    def get_object(self, Bucket, Key, VersionId=None):
        current = self.objects.get((Bucket, Key))
        if VersionId is not None:
            versions = [o for b, k, o in self.noncurrent if (b, k) == (Bucket, Key)] + [current]
            current = next((o for o in versions if o and o["version"] == VersionId), None)
        if current is None:
            raise client_error("NoSuchKey", "GetObject")
        body = current["body"]
        return {
            "Body": body if hasattr(body, "read") else io.BytesIO(body),
            "ContentLength": current["size"],
            "ETag": current["etag"],
            "VersionId": current["version"],
        }

    def get_paginator(self, operation):
        s3 = self

        class Paginator:
            def paginate(self, **kwargs):
                s3.listed.append((operation, kwargs["Prefix"]))
                return [getattr(s3, operation)(**kwargs)]

        return Paginator()

    def list_object_versions(self, Bucket, Prefix):
        versions = [
            {"Key": k, "VersionId": o["version"], "IsLatest": True, "Size": o["size"]}
            for (b, k), o in self.objects.items()
            if b == Bucket and k.startswith(Prefix)
        ]
        versions += [
            {"Key": k, "VersionId": o["version"], "IsLatest": False, "Size": o["size"]}
            for b, k, o in reversed(self.noncurrent)
            if b == Bucket and k.startswith(Prefix)
        ]
        # As S3 does: by key, and each key's versions newest first (sorted() is stable)
        return {"Versions": sorted(versions, key=lambda v: v["Key"])}

    def list_objects_v2(self, Bucket, Prefix):
        keys = [k for b, k in sorted(self.objects) if b == Bucket and k.startswith(Prefix)]
        # As S3 does, no Contents when nothing matches
        return {"Contents": [{"Key": k} for k in keys]} if keys else {}

    def delete_object(self, Bucket, Key):
        if (Bucket, Key) in self.objects:
            self.delete(Bucket, Key)


def _http_error(status):
    return SynapseHTTPError(f"{status} error", response=SimpleNamespace(status_code=status))


class FakeSynapse:
    """
    In-memory Synapse behind the fake synapseclient.models classes below, which tests patch in:
    entities by (parent, name), file handles, the project's upload setting and storage locations,
    and the files users submit (submit()), each version with its bytes and uploader.
    The fakes' methods are keyword-only, like the real ones (whose tracing wrapper rejects
    positional arguments). FakeSynapse is also the `syn` passed to indexer, for its REST calls.
    Projects and storage locations can only be read: the indexer must never create them.
    """

    fileHandleEndpoint = "https://file.example"

    def __init__(self):
        self.entities = {}  # (parent_id, name) -> {"id", "type", "handle_id", "versions"}
        self.handles = {}
        self.upload_locations = None  # None: no project setting
        self.locations = {}  # id -> {"bucket", "type"}
        self.readable = set()  # location ids this user created (the only ones it can get)
        self.folder_stores = []  # (name, create_or_update)
        self.file_stores = 0
        self.annotation_stores = 0
        self.activities = {}
        self._activity_ids = itertools.count(1)
        self.links = []  # (entity ID, activity ID): PUT generatedBy
        self.generated_by = {}  # (entity ID, version) -> activity ID
        self.logins = []  # each login's auth token
        self.submissions = []  # each submit()'s {"sidecarEntityId", "versionNumber"}
        self.submitters = []  # each submit()'s user
        self.runs = {}  # "/curation/task/<taskId>/run/<runId>" → {"run", "task"}
        self._next = 100

    def login(self, authToken, silent):
        self.logins.append(authToken)
        self.credentials = SimpleNamespace(secret=authToken)

    def submit(self, parent_id, name, body, user):
        """
        The user's File(path=<name>, parent_id=parent_id).store() of body, as Synapse keeps it: a
        new version unless body has the current version's MD5, whose version and uploader stay
        as they were. Returns the submission, {"sidecarEntityId", "versionNumber"}.
        """
        md5 = hashlib.md5(body).hexdigest()
        entity = self.entities.get((parent_id, name))
        if entity is None or self.handles[entity["handle_id"]]["contentMd5"] != md5:
            handle_id = str(len(self.handles) + 1)
            self.handles[handle_id] = {
                "contentMd5": md5,
                "contentSize": len(body),
                "contentType": "application/json",
                "body": body,
            }
            if entity is None:
                entity = {"id": self.new_id(), "type": "file", "versions": 0, "history": {}}
                self.entities[(parent_id, name)] = entity
            entity["versions"] += 1
            entity["handle_id"] = handle_id
            entity["history"][entity["versions"]] = {"handle_id": handle_id, "modified_by": user}
        submission = {"sidecarEntityId": entity["id"], "versionNumber": entity["versions"]}
        self.submissions.append(submission)
        self.submitters.append(user)
        return submission

    def new_id(self):
        self._next += 1
        return f"syn{self._next}"

    def task_run(self, task: dict, submission: dict, user: str) -> tuple:
        """
        A run of the task for the submission the user made, as the run context reads once the
        token exchange has started it: (taskId, runId), whose run context restGET answers.
        """
        run_id = len(self.runs) + 1
        self.runs[f"/curation/task/{task['taskId']}/run/{run_id}"] = {
            "run": {
                "runId": run_id,
                "taskId": task["taskId"],
                "trigger": "SUBMISSION",
                "submittedBy": user,
                "runAs": str(task["taskProperties"]["runAsPrincipalId"]),
                "executorId": task["taskProperties"]["executorId"],
                "state": "RUNNING",
                "submissionEntityId": submission["sidecarEntityId"],
                "submissionVersionNumber": submission["versionNumber"],
            },
            "task": task,
        }
        return task["taskId"], run_id

    def restGET(self, uri):
        if uri.endswith("/generatedBy"):
            return self._generated_by(uri)
        return copy.deepcopy(self.runs[uri])

    def by_id(self, entity_id):
        return next(e for e in self.entities.values() if e["id"] == entity_id)

    async def rest_post_async(self, uri, body=None, endpoint=None):
        if uri == "/activity":
            activity = {**json.loads(body), "id": f"act-{next(self._activity_ids)}"}
            self.activities[activity["id"]] = activity
            return activity
        assert uri == "/externalFileHandle/s3" and endpoint == self.fileHandleEndpoint
        handle = {**json.loads(body), "id": str(len(self.handles) + 1)}
        # As Synapse does for a handle created without a content type
        handle["contentType"] = handle.get("contentType") or "NOT_SET"
        self.handles[handle["id"]] = handle
        return handle

    async def rest_put_async(self, uri, body=None):
        path, _, query = uri.partition("?generatedBy=")
        entity_id = path.removeprefix("/entity/").removesuffix("/generatedBy")
        assert path == f"/entity/{entity_id}/generatedBy" and query
        self.links.append((entity_id, query))
        self.generated_by[(entity_id, self.by_id(entity_id)["versions"])] = query

    async def rest_get_async(self, uri):
        return self._generated_by(uri)

    def _generated_by(self, uri):
        """The activity the entity's current version was generated by, as Synapse returns it."""
        entity_id = uri.removeprefix("/entity/").removesuffix("/generatedBy")
        assert uri == f"/entity/{entity_id}/generatedBy"
        activity_id = self.generated_by.get((entity_id, self.by_id(entity_id)["versions"]))
        if activity_id is None:
            raise _http_error(404)
        return copy.deepcopy(self.activities.get(activity_id, {"id": activity_id}))


class _World:
    current = None  # the FakeSynapse of the running test, set by its fixture


def client(synapse_client):
    assert synapse_client is _World.current, "every model call must pass synapse_client"
    return synapse_client


def fake_find_entity_id(name, parent, *, synapse_client):
    entity = client(synapse_client).entities.get((parent, name))
    return entity["id"] if entity else None


class FakeProject:
    def __init__(self, id):
        self.id = id

    def get(self, *, synapse_client):
        self.created_by = client(synapse_client).by_id(self.id)["created_by"]
        return self

    def get_project_setting(self, *, setting_type, synapse_client):
        w = client(synapse_client)
        return None if w.upload_locations is None else SimpleNamespace(locations=w.upload_locations)


class FakeStorageLocation:
    def __init__(self, storage_location_id=None, storage_type=None, bucket=None):
        self.storage_location_id, self.storage_type, self.bucket = (
            storage_location_id,
            storage_type,
            bucket,
        )
        self.sts_enabled = None

    def get(self, *, synapse_client):
        w = client(synapse_client)
        if self.storage_location_id not in w.readable:
            raise _http_error(403)
        loc = w.locations[self.storage_location_id]
        self.storage_type, self.bucket = loc["type"], loc["bucket"]
        self.sts_enabled = loc.get("sts")
        return self


class FakeFolder:
    def __init__(self, name, parent_id=None, create_or_update=True, id=None):
        self.name, self.parent_id, self.create_or_update, self.id = (
            name,
            parent_id,
            create_or_update,
            id,
        )

    def store(self, *, synapse_client):
        w = client(synapse_client)
        w.folder_stores.append((self.name, self.create_or_update))
        existing = w.entities.get((self.parent_id, self.name))
        if existing and not self.create_or_update:
            raise _http_error(409)
        if not existing:
            existing = {"id": w.new_id(), "type": "folder"}
            w.entities[(self.parent_id, self.name)] = existing
        self.id = existing["id"]
        return self

    def walk(self, *, include_types, synapse_client):
        """Folder.walk()'s output: os.walk's order, with EntityHeader-like children."""
        assert include_types == ["folder", "file"]
        yield from _walk(client(synapse_client), self.name, self.id)


def _walk(world, path, folder_id):
    children = [
        SimpleNamespace(name=name, id=e["id"], type=e["type"], version_number=e.get("versions"))
        for (parent, name), e in world.entities.items()
        if parent == folder_id and e["type"] in ("folder", "file")
    ]
    folders = [c for c in children if c.type == "folder"]
    yield (path, folder_id), folders, [c for c in children if c.type == "file"]
    for folder in folders:
        yield from _walk(world, f"{path}/{folder.name}", folder.id)


class FakeFile:
    def __init__(
        self,
        id=None,
        parent_id=None,
        name=None,
        data_file_handle_id=None,
        synapse_store=True,
        create_or_update=True,
        download_file=True,
        annotations=None,
        version_number=None,
        path=None,
    ):
        # Only Prepare downloads (the sidecar), into the directory it names
        assert download_file is False or id is None or path, "indexer must never download"
        self.id, self.parent_id, self.name = id, parent_id, name
        self.data_file_handle_id, self.synapse_store = data_file_handle_id, synapse_store
        self.create_or_update, self.file_handle = create_or_update, None
        self.version_number, self.download_file, self.path = version_number, download_file, path
        self.annotations, self.force_version = annotations or {}, True

    def get(self, *, synapse_client):
        w = client(synapse_client)
        entity = w.by_id(self.id)
        ((self.parent_id, self.name),) = [k for k, e in w.entities.items() if e is entity]
        if entity["type"] != "file":
            # As synapseclient's File.get() of another entity type: no file handle
            self.data_file_handle_id = self.file_handle = None
            return self
        handle_id, version = entity["handle_id"], entity["versions"]
        if "history" in entity:
            # A submitted file: the version asked for, else the latest, and its uploader
            version = self.version_number or version
            handle_id = entity["history"][version]["handle_id"]
            self.modified_by = entity["history"][version]["modified_by"]
        self.data_file_handle_id, self.version_number = handle_id, version
        handle = w.handles[handle_id]
        if self.download_file and self.path:
            self.path = os.path.join(self.path, self.name)
            with open(self.path, "wb") as f:
                f.write(handle["body"])
        self.file_handle = SimpleNamespace(
            content_md5=handle["contentMd5"],
            content_size=handle["contentSize"],
            content_type=handle["contentType"],
        )
        self.annotations = copy.deepcopy(entity.get("annotations", {}))
        return self

    def _store_annotations(self, world, entity):
        # As Synapse returns annotations: each value a list
        stored = {k: v if isinstance(v, list) else [v] for k, v in self.annotations.items()}
        if stored != entity.get("annotations", {}):
            world.annotation_stores += 1
            entity["annotations"] = stored

    def store(self, *, synapse_client):
        w = client(synapse_client)
        w.file_stores += 1
        assert self.synapse_store is False or self.id, "external handles: synapse_store=False"
        if self.id:
            entity = w.by_id(self.id)
            if entity["handle_id"] != self.data_file_handle_id:
                # As Synapse does: a new file handle is a new version unless it has the same MD5
                # and no new version is asked for
                old, new = (
                    w.handles[h]["contentMd5"]
                    for h in (entity["handle_id"], self.data_file_handle_id)
                )
                versions = entity["versions"] + (self.force_version or old != new)
                entity.update(handle_id=self.data_file_handle_id, versions=versions)
            self._store_annotations(w, entity)
            self.version_number = entity["versions"]
            return self
        if (self.parent_id, self.name) in w.entities and not self.create_or_update:
            raise _http_error(409)
        entity = {
            "id": w.new_id(),
            "type": "file",
            "handle_id": self.data_file_handle_id,
            "versions": 1,
        }
        w.entities[(self.parent_id, self.name)] = entity
        self._store_annotations(w, entity)
        self.id, self.version_number = entity["id"], 1
        return self


class FakeRecordSet:
    def __init__(self, **kwargs):
        # The fakes take only arguments the real models' constructors take
        inspect.signature(RecordSet).bind(**kwargs)
        self.kwargs = kwargs

    def store(self, *, synapse_client):
        # Like RecordSet.store() with create_or_update: find by parent and name, then add a version
        syn, kwargs = synapse_client, self.kwargs
        key = (kwargs["parent_id"], kwargs["name"])
        if key not in syn.entities:
            syn.entities[key] = {"id": syn.new_id(), "type": "RecordSet", "version": 0}
        entity = syn.entities[key]
        entity["version"] += 1
        syn.record_sets.setdefault(entity["id"], []).append(kwargs)
        self.id, self.version_number = entity["id"], entity["version"]
        self.data_file_handle_id = kwargs["data_file_handle_id"]
        return self


def upload_task(task_id, project_id, *, run_as, location_id, folders, source_id="src-01"):
    """
    An Upload Task as its data manager saves it, on what apply set up: folders are its data,
    submissions and report folders' IDs.
    """
    data, submissions, report = folders
    return {
        "taskId": task_id,
        "projectId": project_id,
        "dataType": f"upload:{source_id}",
        "taskProperties": {
            "concreteType": UPLOAD_TASK,
            "sourceId": source_id,
            "dataStorageLocationId": location_id,
            "dataFolderId": data,
            "submissionsFolderId": submissions,
            "reportFolderId": report,
            "sidecarSchemaId": "example.org-Sidecar-1.0.0",
            "executorId": "rapid-intake",
            "runAsPrincipalId": int(run_as),
        },
    }


# ---------- Synapse over HTTP, as the executors' front doors call it


SYNAPSE = os.environ["SYNAPSE_ENDPOINT"]
ISSUER = f"{SYNAPSE}/auth/v1"
# The run's tokens, which the token exchange answers with: R, Synapse's shape, and T2, a JWT whose
# payload is {"token_type": "OIDC_ACCESS_TOKEN", "act": {"sub": "100001"}, "synapse_task_id": "42",
# "synapse_run_id": "7"}
ACCESS_TOKEN = (
    "eyJhbGciOiJSUzI1NiJ9.eyJ0b2tlbl90eXBlIjoiT0lEQ19BQ0NFU1NfVE9LRU4iLCJhY3QiOnsic3ViIjoiMTAwMDAx"
    "In0sInN5bmFwc2VfdGFza19pZCI6IjQyIiwic3luYXBzZV9ydW5faWQiOiI3In0.c2lnbmF0dXJl"
)
REFRESH_TOKEN = "rT0kenRT0kenRT0kenRT0kenRT0kenRT0kenRT0ken"


class Signer:
    """Synapse's token signing: an RSA key, its JWKS, and the subject tokens (T1) it mints."""

    def __init__(self, kid="key-1"):
        self.kid = kid
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.jwks = {"keys": [{**jwk, "kid": kid, "use": "sig", "alg": "RS256"}]}

    def subject_token(self, task_id, run_id, client_id, **claims):
        """
        T1 for the task's run and the executor's client, with John Hill's claims (may_act, and
        the run's synapse_task_id and synapse_run_id as strings); claims replace (None: removes)
        a claim.
        """
        now = int(time.time())
        payload = {
            "iss": ISSUER,
            "aud": client_id,
            "sub": "pairwise-subject",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
            "jti": "jti-1",
            "token_type": "TASK_RUN_SUBJECT_TOKEN",
            "may_act": {"client_id": client_id},
            "synapse_task_id": str(task_id),
            "synapse_run_id": str(run_id),
            "access": {"scope": ["view", "modify"]},
            **claims,
        }
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, self.key, algorithm="RS256", headers={"kid": self.kid})


class SynapseServer:
    """
    Synapse's token endpoint and run API behind urllib.request.urlopen: each request, every
    subject token it exchanged (once each, for its client), and each run's status and
    completion. contexts maps a path (a run's, or /userProfile) to what GET answers. Every API
    call must carry the run's access token.
    """

    def __init__(self, clients: dict, access_token: str = ACCESS_TOKEN):
        self.clients = clients  # client ID → client secret
        self.access_token = access_token
        self.requests = []
        self.exchanged = set()
        self.contexts = {}
        self.statuses, self.completions = [], []
        self.exchange_status = None  # an error status the token endpoint answers with
        self.exchange_body = {"error": "server_error"}  # and its body
        self.complete_status = None  # an error status that complete answers with
        self.refresh_token = REFRESH_TOKEN  # None: the client's exchange policy allows no refresh

    def urlopen(self, request, timeout):
        self.requests.append(request)
        url, method = request.full_url, request.get_method()
        if url == f"{ISSUER}/oauth2/token":
            return self._exchange(request)
        path = url.removeprefix(f"{SYNAPSE}/repo/v1")
        if request.get_header("Authorization") != f"Bearer {self.access_token}":
            raise self._error(url, 401, {})
        if method == "GET":
            return io.BytesIO(json.dumps(self.contexts[path]).encode())
        if method == "PUT":
            self.statuses.append((path.removesuffix("/status"), json.loads(request.data)))
            return io.BytesIO(b"{}")
        run = path.removesuffix("/complete")
        if self.complete_status:
            raise self._error(url, self.complete_status, {})
        if run in {done for done, _ in self.completions}:
            raise self._error(url, 401, {})
        self.completions.append((run, json.loads(request.data)))
        return io.BytesIO(b"{}")

    def _exchange(self, request):
        client_id, _, secret = (
            base64.b64decode(request.get_header("Authorization").removeprefix("Basic "))
            .decode()
            .partition(":")
        )
        form = dict(urllib.parse.parse_qsl(request.data.decode()))
        assert self.clients.get(client_id) == secret
        assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:token-exchange"
        assert form["subject_token_type"] == "urn:ietf:params:oauth:token-type:jwt"
        if self.exchange_status:
            raise self._error(request.full_url, self.exchange_status, self.exchange_body)
        if form["subject_token"] in self.exchanged:
            raise self._error(request.full_url, 400, {"error": "invalid_grant"})
        self.exchanged.add(form["subject_token"])
        tokens = {
            "access_token": ACCESS_TOKEN,
            "refresh_token": self.refresh_token,
            "token_type": "Bearer",
            "expires_in": 86400,
            "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
        }
        return io.BytesIO(json.dumps({k: v for k, v in tokens.items() if v}).encode())

    @staticmethod
    def _error(url, status, body):
        # bytes as they are: a body that is not JSON
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        return urllib.error.HTTPError(url, status, "error", {}, io.BytesIO(data))
