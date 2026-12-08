import copy
import hashlib
import inspect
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
        self.file_stores = 0
        self.annotation_stores = 0
        self.activities = {}
        self.links = []  # (entity ID, activity ID): PUT generatedBy
        self.generated_by = {}  # (entity ID, version) -> activity ID
        self._next = 100

    def new_id(self):
        self._next += 1
        return f"syn{self._next}"

    def by_id(self, entity_id):
        return next(e for e in self.entities.values() if e["id"] == entity_id)

    async def rest_post_async(self, uri, body=None, endpoint=None):
        if uri == "/activity":
            activity = {**json.loads(body), "id": f"act-{len(self.activities) + 1}"}
            self.activities[activity["id"]] = activity
            return activity
        assert uri == "/externalFileHandle/s3" and endpoint == self.fileHandleEndpoint
        handle = {**json.loads(body), "id": str(len(self.handles) + 1)}
        # As Synapse does for a handle created without one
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
        entity_id = uri.removeprefix("/entity/").removesuffix("/generatedBy")
        assert uri == f"/entity/{entity_id}/generatedBy"
        activity_id = self.generated_by.get((entity_id, self.by_id(entity_id)["versions"]))
        if activity_id is None:
            raise _http_error(404)
        return {"id": activity_id}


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
        self.create_or_update, self.file_handle, self.version_number = create_or_update, None, None
        self.annotations, self.force_version = annotations or {}, True

    def get(self, *, synapse_client):
        w = client(synapse_client)
        entity = w.by_id(self.id)
        if entity["type"] != "file":
            # As synapseclient's File.get() of another entity type: no file handle
            self.data_file_handle_id = self.file_handle = None
            return self
        self.data_file_handle_id, self.version_number = entity["handle_id"], entity["versions"]
        handle = w.handles[entity["handle_id"]]
        self.file_handle = SimpleNamespace(
            content_md5=handle["contentMd5"],
            content_size=handle["contentSize"],
            content_type=handle["contentType"],
        )
        self.annotations = copy.deepcopy(entity.get("annotations", {}))
        return self

    def _store_annotations(self, world, entity):
        # As Synapse returns them: lists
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
    indexer.folder_ids.clear()
    yield world
    _World.current = None
    indexer.folder_ids.clear()


MD5 = hashlib.md5(b"hello").hexdigest()
ANNOTATIONS = {"modality": "clinical_tabular", "recordCount": 3, "sourceId": "src-01"}
# The annotations the run owns: the run context's annotationKeys and sync._ATTRIBUTION
OWNED = {"modality", "recordCount", "sourceId", "submittedBy"}


def _index(
    syn, key="batch1/sub/data.csv", size=5, md5=MD5, content_type="text/csv", annotations=None
):
    return indexer.index_file(
        syn,
        bucket="provider-a",
        key=key,
        size=size,
        md5=md5,
        content_type=content_type,
        annotations=ANNOTATIONS if annotations is None else annotations,
        owned=OWNED,
        project_id="syn1",
        storage_location_id=42,
        activity_id="act-1",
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


def test_takes_no_s3_client():
    # The MD5 is the sidecar's and the size the listing's; no object is read
    assert list(inspect.signature(indexer.index_file).parameters) == [
        "syn",
        "bucket",
        "key",
        "size",
        "md5",
        "content_type",
        "annotations",
        "owned",
        "project_id",
        "storage_location_id",
        "activity_id",
    ]
    assert not hasattr(indexer, "boto3")


def test_creates_folders_and_file(syn):
    result = _index(syn)

    batch1 = syn.entities[("syn1", "batch1")]
    sub = syn.entities[(batch1["id"], "sub")]
    file = syn.entities[(sub["id"], "data.csv")]
    assert result == {"message": "created", "fileHandleId": "1", "entityId": f"{file['id']}.1"}
    assert syn.handles[file["handle_id"]] == {
        "concreteType": "org.sagebionetworks.repo.model.file.S3FileHandle",
        "fileName": "data.csv",
        "contentSize": 5,
        "contentType": "text/csv",
        "contentMd5": MD5,
        "bucketName": "provider-a",
        "key": "batch1/sub/data.csv",
        "storageLocationId": 42,
        "id": "1",
    }
    assert file["annotations"] == {
        "modality": ["clinical_tabular"],
        "recordCount": [3],
        "sourceId": ["src-01"],
    }


def test_unchanged_file_gets_no_write(syn):
    first = _index(syn)
    stores = syn.file_stores
    assert _index(syn) == {**first, "message": "unchanged"}
    assert len(syn.handles) == 1
    assert syn.file_stores == stores


@pytest.mark.parametrize(
    "change", [{"md5": hashlib.md5(b"v2").hexdigest()}, {"size": 6}], ids=["md5", "size"]
)
def test_new_md5_or_size_adds_a_version(syn, change):
    first = _index(syn)
    entity_id = first["entityId"].split(".")[0]

    second = _index(syn, **change)

    assert second == {"message": "new version", "fileHandleId": "2", "entityId": f"{entity_id}.2"}
    entity = syn.by_id(entity_id)
    assert entity["versions"] == 2
    handle = syn.handles[entity["handle_id"]]
    assert (handle["contentMd5"], handle["contentSize"], handle["contentType"]) == (
        change.get("md5", MD5),
        change.get("size", 5),
        "text/csv",
    )


@pytest.mark.parametrize("annotations", [None, {**ANNOTATIONS, "recordCount": 4}])
def test_new_content_type_is_a_new_file_handle_without_a_new_version(syn, annotations):
    first = _index(syn)
    entity_id = first["entityId"].split(".")[0]

    second = _index(syn, content_type="text/plain", annotations=annotations)

    assert second == {
        "message": "metadata updated",
        "fileHandleId": "2",
        "entityId": first["entityId"],
        "previousActivityId": "act-1",
    }
    entity = syn.by_id(entity_id)
    assert entity["versions"] == 1
    assert syn.handles[entity["handle_id"]]["contentType"] == "text/plain"
    assert entity["annotations"]["recordCount"] == [(annotations or ANNOTATIONS)["recordCount"]]
    assert syn.links[-1] == (entity_id, "act-1")
    assert _index(syn, content_type="text/plain", annotations=annotations)["message"] == "unchanged"


def test_new_annotations_are_stored_without_a_new_version(syn):
    first = _index(syn)
    entity_id = first["entityId"].split(".")[0]

    second = _index(syn, annotations={**ANNOTATIONS, "recordCount": 4})

    assert second == {**first, "message": "annotations updated", "previousActivityId": "act-1"}
    entity = syn.by_id(entity_id)
    assert entity["versions"] == 1
    assert len(syn.handles) == 1
    assert entity["annotations"]["recordCount"] == [4]


def test_only_the_pipelines_annotations_are_compared_and_replaced(syn):
    extended = {**ANNOTATIONS, "ext.ta2_fdna.cohort": "a"}
    first = _index(syn, annotations=extended)
    entity = syn.by_id(first["entityId"].split(".")[0])
    entity["annotations"]["assay"] = ["rnaSeq"]  # a curator's

    assert _index(syn, annotations=extended)["message"] == "unchanged"

    # One the sidecar no longer gives is removed, an extension's whatever its name; the
    # curator's is kept
    without_count = {k: v for k, v in ANNOTATIONS.items() if k != "recordCount"}
    assert _index(syn, annotations=without_count)["message"] == "annotations updated"
    assert entity["annotations"] == {
        "assay": ["rnaSeq"],
        "modality": ["clinical_tabular"],
        "sourceId": ["src-01"],
    }
    assert entity["versions"] == 1


def test_a_run_that_does_not_know_the_submitter_removes_the_files(syn):
    first = _index(syn, annotations={**ANNOTATIONS, "submittedBy": "7000001"})
    entity = syn.by_id(first["entityId"].split(".")[0])

    # A known one is compared and replaces it
    assert _index(syn, annotations={**ANNOTATIONS, "submittedBy": "7000001"})["message"] == (
        "unchanged"
    )
    assert _index(syn, annotations={**ANNOTATIONS, "submittedBy": "7000003"})["message"] == (
        "annotations updated"
    )
    assert entity["annotations"]["submittedBy"] == ["7000003"]

    # A run whose CloudTrail record came late leaves no earlier uploader on the file
    assert _index(syn)["message"] == "annotations updated"
    assert "submittedBy" not in entity["annotations"]
    assert entity["versions"] == 1


def test_each_file_written_is_linked_to_the_activity_and_no_other(syn):
    entity_id = _index(syn)["entityId"].split(".")[0]
    assert syn.links == [(entity_id, "act-1")]  # created

    _index(syn)  # unchanged: no write
    assert len(syn.links) == 1

    _index(syn, annotations={**ANNOTATIONS, "recordCount": 4})
    _index(syn, md5=hashlib.md5(b"v2").hexdigest())
    assert syn.links[1:] == [(entity_id, "act-1"), (entity_id, "act-1")]
    # Linking makes no version: only the new file handle did
    assert syn.by_id(entity_id)["versions"] == 2


def test_an_update_in_place_names_the_activity_its_version_had(syn):
    # Its version is relinked, so the activity it had may be left with no file; a new version
    # keeps the old version's link
    _index(syn, key="b/data.csv")
    entity_id = syn.entities[(syn.entities[("syn1", "b")]["id"], "data.csv")]["id"]
    syn.generated_by[(entity_id, 1)] = "act-0"

    updated = _index(syn, key="b/data.csv", annotations={**ANNOTATIONS, "recordCount": 4})
    assert (updated["message"], updated["previousActivityId"]) == ("annotations updated", "act-0")
    assert "previousActivityId" not in _index(syn, key="b/data.csv", size=6)


def test_a_file_whose_link_failed_is_linked_by_the_next_run(syn):
    entity_id = _index(syn)["entityId"].split(".")[0]
    syn.generated_by.clear()  # the store succeeded, the PUT generatedBy did not

    assert _index(syn)["message"] == "provenance linked"
    assert syn.links[-1] == (entity_id, "act-1")
    assert syn.by_id(entity_id)["versions"] == 1
    assert _index(syn)["message"] == "unchanged"


def test_create_activity_uses_the_url():
    world = FakeSynapse()
    activity_id = indexer.create_activity(
        world,
        name="intake src-01 b-01",
        description="RAPID intake run run-1",
        url="https://provider-a.s3.amazonaws.com/src-01/b-01/_sidecar.json",
        url_name="urn:uuid:5f0c6a1e-2b7d-4c39-9a51-0d2e8f4b7c10",
    )
    assert world.activities[activity_id] == {
        "id": activity_id,
        "name": "intake src-01 b-01",
        "description": "RAPID intake run run-1",
        "used": [
            {
                "concreteType": "org.sagebionetworks.repo.model.provenance.UsedURL",
                "name": "urn:uuid:5f0c6a1e-2b7d-4c39-9a51-0d2e8f4b7c10",
                "url": "https://provider-a.s3.amazonaws.com/src-01/b-01/_sidecar.json",
                "wasExecuted": False,
            }
        ],
    }


def test_concurrent_create_of_the_same_file_conflicts(syn):
    # Another execution created it between our lookup and our store: fail, and the next run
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


def test_a_non_file_at_the_files_path_fails_it_without_a_write(syn):
    # A folder of the file's name: storing a File over it would be Synapse's 500, retried
    _index(syn, key="b/other.csv")
    folder_b = syn.entities[("syn1", "b")]["id"]
    syn.entities[(folder_b, "data.csv")] = {"id": syn.new_id(), "type": "folder"}
    stores = syn.file_stores

    with pytest.raises(ValueError, match="is not a file"):
        _index(syn, key="b/data.csv")
    assert syn.file_stores == stores


def test_empty_path_segments_are_skipped(syn):
    _index(syn, key="batch1//data.csv")
    assert ("syn1", "") not in syn.entities
    assert syn.entities[(syn.entities[("syn1", "batch1")]["id"], "data.csv")]


def test_no_content_type_is_none_not_a_guess(syn):
    _index(syn, key="b/data.csv", content_type=None)
    assert next(iter(syn.handles.values()))["contentType"] == "NOT_SET"
    # Synapse's NOT_SET is no content type, so a re-run changes nothing
    assert _index(syn, key="b/data.csv", content_type=None)["message"] == "unchanged"


def test_folder_key_rejected(syn):
    with pytest.raises(ValueError):
        _index(syn, key="batch1/")


def test_folders_are_created_without_create_or_update(syn):
    _index(syn, key="a/b/data.csv")
    assert syn.folder_stores == [("a", False), ("b", False)]


def test_a_second_file_in_the_same_folders_makes_no_folder_call(syn, monkeypatch):
    _index(syn, key="a/b/one.csv")
    looked_up = []

    def find(name, parent, *, synapse_client):
        looked_up.append(name)
        return fake_find_entity_id(name, parent, synapse_client=synapse_client)

    monkeypatch.setattr(indexer, "find_entity_id", find)
    _index(syn, key="a/b/two.csv")

    assert looked_up == ["two.csv"]  # only the file's own lookup
    assert syn.folder_stores == [("a", False), ("b", False)]
    assert indexer.folder_ids == {
        ("syn1", "/a"): syn.entities[("syn1", "a")]["id"],
        ("syn1", "/a/b"): syn.entities[(syn.entities[("syn1", "a")]["id"], "b")]["id"],
    }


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
    # The folder the other worker made is the one cached
    assert indexer.folder_ids == {("syn1", "/batch1"): raced["id"]}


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


SERVICE_ACCOUNT = "1234567"
PROJECT = {"id": "syn1", "type": "project", "created_by": SERVICE_ACCOUNT}


def test_resolve_storage_finds_project_by_name_and_its_location(syn):
    syn.entities[(None, "RAPID A")] = PROJECT
    syn.upload_locations = [9]
    _add_location(syn, 9, "provider-a")
    assert indexer.resolve_storage(syn, "RAPID A", "provider-a", SERVICE_ACCOUNT) == ("syn1", 9)


def test_resolve_storage_takes_only_a_project_the_service_account_created(syn):
    # Made by hand, then shared with the service account: never set up by the setup script
    syn.entities[(None, "RAPID A")] = {**PROJECT, "created_by": "7000003"}
    syn.upload_locations = [9]
    _add_location(syn, 9, "provider-a")
    with pytest.raises(indexer.IndexingError, match="not created by the service account 1234567"):
        indexer.resolve_storage(syn, "RAPID A", "provider-a", SERVICE_ACCOUNT)


def test_resolve_storage_never_creates_the_project(syn):
    with pytest.raises(indexer.IndexingError, match="setup_synapse_projects.py"):
        indexer.resolve_storage(syn, "RAPID A", "provider-a", SERVICE_ACCOUNT)
    assert syn.entities == {}


@pytest.mark.parametrize("locations", [None, [1]])
def test_resolve_storage_never_creates_the_location(syn, locations):
    # No setting yet, or Synapse default storage (1): the setup script has not run
    syn.entities[(None, "RAPID A")] = PROJECT
    syn.upload_locations = locations
    with pytest.raises(indexer.IndexingError, match="setup_synapse_projects.py"):
        indexer.resolve_storage(syn, "RAPID A", "provider-a", SERVICE_ACCOUNT)
    assert syn.upload_locations == locations and syn.locations == {}
