import hashlib
import inspect

import pytest
from synapseclient.core.exceptions import SynapseHTTPError
from synapseclient.models import StorageLocationType

import indexer
from tests.unit.fakes import (
    FakeFile,
    FakeFolder,
    FakeProject,
    FakeStorageLocation,
    FakeSynapse,
    _World,
    fake_find_entity_id,
)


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
        set_once={"submittedBy"},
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
        "set_once",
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
    entity["annotations"]["assay"] = ["rnaSeq"]  # set in Synapse

    assert _index(syn, annotations=extended)["message"] == "unchanged"

    # An owned annotation missing from the next sidecar is removed, as is any extension's,
    # whatever its name; the one set in Synapse is kept
    without_count = {k: v for k, v in ANNOTATIONS.items() if k != "recordCount"}
    assert _index(syn, annotations=without_count)["message"] == "annotations updated"
    assert entity["annotations"] == {
        "assay": ["rnaSeq"],
        "modality": ["clinical_tabular"],
        "sourceId": ["src-01"],
    }
    assert entity["versions"] == 1


def test_a_files_submitted_by_is_set_once_by_the_first_run_that_knows_it(syn):
    # The batch's first run did not know its uploader: CloudTrail's record came late
    first = _index(syn)
    entity = syn.by_id(first["entityId"].split(".")[0])
    assert "submittedBy" not in entity["annotations"]

    # A later run that knows it sets it
    assert _index(syn, annotations={**ANNOTATIONS, "submittedBy": "7000001"})["message"] == (
        "annotations updated"
    )
    # and no run changes or removes it after: someone else who resumes the batch, or a run that
    # does not know its uploader
    assert _index(syn, annotations={**ANNOTATIONS, "submittedBy": "7000003"})["message"] == (
        "unchanged"
    )
    assert _index(syn)["message"] == "unchanged"
    assert entity["annotations"]["submittedBy"] == ["7000001"]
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
    # An in-place update relinks the file's version, so the activity it had may be left with no
    # file; a new version leaves the old version's link as it is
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
    # Another execution creates the file between this lookup and this store: the file fails,
    # and the next run finds it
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
    # A folder has the file's name: storing a File over it would get a 500 that synapseclient
    # retries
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
    # A project made by hand and shared with the service account, which the setup script never
    # set up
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
