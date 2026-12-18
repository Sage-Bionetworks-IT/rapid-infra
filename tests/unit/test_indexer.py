import hashlib
import json
from types import SimpleNamespace

import pytest
from synapseclient.core.exceptions import SynapseHTTPError
from synapseclient.models import StorageLocationType

import indexer


def _http_error(status):
    return SynapseHTTPError(f"{status} error", response=SimpleNamespace(status_code=status))


class FakeSynapse:
    """
    In-memory Synapse behind fake synapseclient.models classes. Their methods are keyword-only,
    like the real ones (whose tracing wrapper rejects positional arguments). (patched into indexer below):
    entities by (parent, name), file handles, the project's upload setting and storage locations.
    It is also the `syn` passed to indexer, for the one REST call (creating S3 file handles).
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
        self.generated_by = {}  # entity id -> activity id, of its current version
        self._next = 100

    def new_id(self):
        self._next += 1
        return f"syn{self._next}"

    def by_id(self, entity_id):
        return next(e for e in self.entities.values() if e["id"] == entity_id)

    async def rest_post_async(self, uri, body=None, endpoint=None):
        assert uri == "/externalFileHandle/s3" and endpoint == self.fileHandleEndpoint
        handle = {**json.loads(body), "id": str(len(self.handles) + 1)}
        self.handles[handle["id"]] = handle
        return handle

    async def rest_put_async(self, uri):
        entity_id, _, activity_id = uri.removeprefix("/entity/").partition(
            "/generatedBy?generatedBy="
        )
        self.generated_by[entity_id] = activity_id

    async def rest_get_async(self, uri):
        entity_id = uri.removeprefix("/entity/").removesuffix("/generatedBy")
        if entity_id not in self.generated_by:
            raise _http_error(404)
        return {"id": self.generated_by[entity_id]}


class _World:
    current = None  # the FakeSynapse of the running test, set by the `syn` fixture


def client(synapse_client):
    assert synapse_client is _World.current, "every model call must pass synapse_client"
    return synapse_client


def fake_find_entity_id(name, parent, *, synapse_client):
    entity = client(synapse_client).entities.get((parent, name))
    return entity["id"] if entity else None


class FakeProject:
    def __init__(self, id):
        self.id = id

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
    def __init__(self, name, parent_id, create_or_update=True):
        self.name, self.parent_id, self.create_or_update, self.id = (
            name,
            parent_id,
            create_or_update,
            None,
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
    ):
        assert download_file is False or id is None, "indexer must never download"
        self.id, self.parent_id, self.name = id, parent_id, name
        self.data_file_handle_id, self.synapse_store = data_file_handle_id, synapse_store
        self.create_or_update, self.file_handle = create_or_update, None
        self.annotations, self.force_version = annotations, True

    def get(self, *, synapse_client):
        w = client(synapse_client)
        entity = w.by_id(self.id)
        self.data_file_handle_id = entity["handle_id"]
        handle = w.handles[entity["handle_id"]]
        self.version_number = entity["versions"]
        # Synapse gives every annotation as a list
        self.annotations = {
            k: v if isinstance(v, list) else [v] for k, v in entity["annotations"].items()
        }
        self.file_handle = SimpleNamespace(
            content_md5=handle["contentMd5"], content_size=handle["contentSize"]
        )
        return self

    def store(self, *, synapse_client):
        w = client(synapse_client)
        assert self.synapse_store is False or self.id, "external handles: synapse_store=False"
        if self.id:
            entity = w.by_id(self.id)
            if entity["handle_id"] != self.data_file_handle_id:
                assert self.force_version, "a new file handle with force_version off"
                entity.update(handle_id=self.data_file_handle_id, versions=entity["versions"] + 1)
            entity["annotations"] = dict(self.annotations)
            self.version_number = entity["versions"]
            return self
        if (self.parent_id, self.name) in w.entities and not self.create_or_update:
            raise _http_error(409)
        entity = {
            "id": w.new_id(),
            "type": "file",
            "handle_id": self.data_file_handle_id,
            "versions": 1,
            "annotations": dict(self.annotations or {}),
        }
        w.entities[(self.parent_id, self.name)] = entity
        self.id, self.version_number = entity["id"], 1
        return self


@pytest.fixture
def syn(monkeypatch):
    world = FakeSynapse()
    _World.current = world
    for name, fake in [
        ("find_entity_id", fake_find_entity_id),
        ("Project", FakeProject),
        ("StorageLocation", FakeStorageLocation),
        ("Folder", FakeFolder),
        ("File", FakeFile),
    ]:
        monkeypatch.setattr(indexer, name, fake)
    yield world
    _World.current = None
    indexer.folder_ids.clear()


def _index(syn, key="batch1/sub/data.csv", body=b"hello", annotations=None, activity_id="act-1"):
    return indexer.index_file(
        syn,
        bucket="provider-a",
        key=key,
        size=len(body),
        md5=hashlib.md5(body).hexdigest(),
        content_type="text/csv",
        annotations={"batchId": "b01"} if annotations is None else annotations,
        project_id="syn1",
        storage_location_id=42,
        activity_id=activity_id,
    )


def _add_location(syn, location_id, bucket, mine=True, storage_type=None, sts=False):
    syn.locations[location_id] = {
        "bucket": bucket,
        "type": storage_type or StorageLocationType.EXTERNAL_S3,
        "sts": sts,
    }
    if mine:
        syn.readable.add(location_id)


# ---------- index_file


def test_creates_folders_and_file(syn):
    result = _index(syn)

    batch1 = syn.entities[("syn1", "batch1")]
    sub = syn.entities[(batch1["id"], "sub")]
    file = syn.entities[(sub["id"], "data.csv")]
    assert result == {"message": "created", "entityId": f"{file['id']}.1"}
    assert file["annotations"] == {"batchId": "b01"}
    assert syn.generated_by == {file["id"]: "act-1"}
    assert syn.handles[file["handle_id"]] == {
        "concreteType": "org.sagebionetworks.repo.model.file.S3FileHandle",
        "fileName": "data.csv",
        "contentSize": 5,
        "contentType": "text/csv",
        "contentMd5": hashlib.md5(b"hello").hexdigest(),
        "bucketName": "provider-a",
        "key": "batch1/sub/data.csv",
        "storageLocationId": 42,
        "id": "1",
    }


def test_unchanged_file_is_left_alone(syn):
    first = _index(syn)
    assert _index(syn, activity_id="act-2") == {
        "message": "unchanged",
        "entityId": first["entityId"],
    }
    assert len(syn.handles) == 1
    # Still the first run's file, linked to its activity
    assert set(syn.generated_by.values()) == {"act-1"}


def test_other_annotations_are_set_with_no_new_version_and_a_users_own_kept(syn):
    first = _index(syn)
    entity = syn.by_id(first["entityId"].removesuffix(".1"))
    entity["annotations"]["note"] = "a curator's"
    second = _index(
        syn, annotations={"batchId": "b01", "submittedBy": "7000001"}, activity_id="act-2"
    )
    assert second == {"message": "annotations updated", "entityId": first["entityId"]}
    assert entity["annotations"] == {
        "batchId": "b01",
        "note": ["a curator's"],
        "submittedBy": "7000001",
    }
    assert len(syn.handles) == 1 and syn.generated_by[entity["id"]] == "act-2"


def test_a_file_without_an_activity_is_linked_to_the_runs(syn):
    first = _index(syn)
    syn.generated_by.clear()
    assert _index(syn, activity_id="act-2")["message"] == "provenance linked"
    assert syn.generated_by == {first["entityId"].removesuffix(".1"): "act-2"}


@pytest.mark.parametrize("body", [b"v2", b"hello, longer"])
def test_another_md5_or_size_adds_a_version(syn, body):
    first = _index(syn, body=b"v1")
    second = _index(syn, body=body)
    entity_id = first["entityId"].removesuffix(".1")
    assert second == {"message": "new version", "entityId": f"{entity_id}.2"}
    entity = syn.by_id(entity_id)
    assert syn.handles[entity["handle_id"]]["contentMd5"] == hashlib.md5(body).hexdigest()


def test_a_size_alone_that_differs_adds_a_version(syn):
    first = _index(syn)
    second = indexer.index_file(
        syn,
        bucket="provider-a",
        key="batch1/sub/data.csv",
        size=6,
        md5=hashlib.md5(b"hello").hexdigest(),
        content_type="text/csv",
        annotations={},
        project_id="syn1",
        storage_location_id=42,
        activity_id="act-1",
    )
    assert second["message"] == "new version" and second["entityId"] != first["entityId"]


def test_concurrent_create_of_the_same_file_conflicts(syn):
    # Another execution created it between our lookup and our store: fail, and the retry
    # finds it
    real_find = indexer.find_entity_id

    def find_then_lose_race(name, parent, *, synapse_client):
        found = real_find(name, parent, synapse_client=synapse_client)
        if name == "data.csv" and found is None:
            syn.entities[(parent, name)] = {
                "id": "syn999",
                "type": "file",
                "handle_id": None,
                "versions": 1,
            }
        return found

    indexer.find_entity_id = find_then_lose_race
    with pytest.raises(SynapseHTTPError):
        _index(syn, key="b/data.csv")


def test_folders_are_created_without_create_or_update_and_found_once(syn, monkeypatch):
    _index(syn, key="a/b/data.csv")
    assert syn.folder_stores == [("a", False), ("b", False)]
    # A file in a known folder makes no folder call
    looked_up = []
    real_find = indexer.find_entity_id
    monkeypatch.setattr(
        indexer,
        "find_entity_id",
        lambda name, parent, **kw: looked_up.append(name) or real_find(name, parent, **kw),
    )
    _index(syn, key="a/b/other.csv")
    assert looked_up == ["other.csv"]


def test_folder_created_concurrently_is_looked_up_not_updated(syn):
    real_find = indexer.find_entity_id
    raced = {}

    def find_then_lose_race(name, parent, *, synapse_client):
        found = real_find(name, parent, synapse_client=synapse_client)
        if name == "batch1" and not raced:
            # Another worker creates the folder between our lookup and our create
            raced["id"] = syn.new_id()
            syn.entities[(parent, name)] = {"id": raced["id"], "type": "folder"}
        return found

    indexer.find_entity_id = find_then_lose_race
    _index(syn, key="batch1/data.csv")

    assert syn.folder_stores == [("batch1", False)]  # refused with 409, never updated
    assert syn.entities[("syn1", "batch1")]["id"] == raced["id"]
    assert syn.entities[(raced["id"], "data.csv")]


# ---------- storage locations


def test_resolve_storage_location_matches_bucket(syn):
    syn.upload_locations = [1, 7, 8, 9]
    _add_location(syn, 1, None, mine=False)  # Synapse default storage: not readable (403)
    _add_location(syn, 7, "other")
    _add_location(syn, 8, "provider-a", storage_type=StorageLocationType.EXTERNAL_GOOGLE_CLOUD)
    _add_location(syn, 9, "provider-a")
    assert indexer.resolve_storage_location(syn, "syn1", "provider-a") == 9


def test_resolve_storage_location_ignores_sts_locations(syn):
    # The shim folder's STS location is for contributors' credentials, not the index
    syn.upload_locations = [8, 9]
    _add_location(syn, 8, "provider-a", sts=True)
    _add_location(syn, 9, "provider-a")
    assert indexer.resolve_storage_location(syn, "syn1", "provider-a") == 9


def test_resolve_storage_location_ignores_someone_elses(syn):
    syn.upload_locations = [9]
    _add_location(syn, 9, "provider-a", mine=False)
    with pytest.raises(indexer.IndexingError, match="no upload storage location"):
        indexer.resolve_storage_location(syn, "syn1", "provider-a")


@pytest.mark.parametrize("locations", [None, [7]])
def test_resolve_storage_location_missing(syn, locations):
    syn.upload_locations = locations
    _add_location(syn, 7, "other")
    with pytest.raises(indexer.IndexingError, match="no upload storage location"):
        indexer.resolve_storage_location(syn, "syn1", "provider-a")


def test_resolve_storage_finds_project_by_name_and_its_location(syn):
    syn.entities[(None, "RAPID A")] = {"id": "syn1", "type": "project"}
    syn.upload_locations = [9]
    _add_location(syn, 9, "provider-a")
    assert indexer.resolve_storage(syn, "RAPID A", "provider-a") == ("syn1", 9)


def test_resolve_storage_never_creates_the_project(syn):
    with pytest.raises(
        indexer.IndexingError,
        match="Each deploy creates it",
    ):
        indexer.resolve_storage(syn, "RAPID A", "provider-a")
    assert syn.entities == {}


@pytest.mark.parametrize("locations", [None, [1]])
def test_resolve_storage_never_creates_the_location(syn, locations):
    # No setting yet, or Synapse default storage (1): the deploy has not set the project up
    syn.entities[(None, "RAPID A")] = {"id": "syn1", "type": "project"}
    syn.upload_locations = locations
    with pytest.raises(
        indexer.IndexingError,
        match="Each deploy sets it up",
    ):
        indexer.resolve_storage(syn, "RAPID A", "provider-a")
    assert syn.upload_locations == locations and syn.locations == {}
