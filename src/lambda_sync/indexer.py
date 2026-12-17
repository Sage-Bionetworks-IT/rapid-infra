"""
Index S3 objects into Synapse as external S3 file handles, without moving the data.

Ported from s3-synapse-sync (https://github.com/Sage-Bionetworks/s3-synapse-sync,
s3_synapse_sync/lambda_function.py at d309a37), Copyright 2020 Institute for Systems Biology,
licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0).

Changes from upstream:
- One entry point, index_file(), that takes a bucket/key with its MD5, size, content type and
  annotations instead of an S3 notification event, and reports whether it created the file,
  added a version, updated its annotations or left it unchanged
- No object is read: the MD5 and the size are the sidecar's (upstream read the ETag, or the whole
  object). A file whose Synapse file handle has another MD5 or size gets a new version (upstream
  compared the MD5 only)
- The project and its storage location are resolved once per sync, and the location must be an
  external S3 location on this bucket (upstream took the project's first upload location,
  whatever it pointed at). Both are looked up, never created: each deploy sets them up
  (infra/bucket; resolve_storage). Contributors upload with read-write STS credentials from a
  separate, empty "shim" folder whose STS location covers the whole bucket (also set up by CI);
  files are indexed at the project root, mirroring their S3 keys, on the project's non-STS
  location
- Each file it writes is linked to the run's provenance activity (create_activity)
- A folder created concurrently by another worker is looked up, not updated, and each folder
  found or made is cached per container
- No Minerva/Batch processing and no ObjectRemoved handling
- synapseclient's object models (synapseclient.models) instead of the Synapse client methods
  deprecated in 4.x. Model methods take keyword arguments only (their tracing wrapper rejects
  positional ones), and every call passes synapse_client explicitly

Creating the S3 file handle is a REST call: no model creates external file handles.
"""

import json
import posixpath

from synapseclient import Synapse
from synapseclient.core.async_utils import wrap_async_to_sync
from synapseclient.core.exceptions import SynapseHTTPError
from synapseclient.models import File, Folder, Project, StorageLocation, StorageLocationType
from synapseclient.operations import find_entity_id


class IndexingError(Exception):
    """Synapse is not set up to index this bucket; retrying will not help."""


def _status(error: SynapseHTTPError):
    return getattr(getattr(error, "response", None), "status_code", None)


def resolve_storage_location(syn: Synapse, project_id: str, bucket: str) -> int:
    """
    The project's non-STS upload storage location on this bucket that the service account
    created (the STS one, on the shim folder, is for contributors' credentials).
    Only a storage location's creator may create file handles in it, and only the creator can
    read it here, so a location someone else made on the same bucket does not count.
    """
    setting = Project(id=project_id).get_project_setting(setting_type="upload", synapse_client=syn)
    for location_id in (setting.locations if setting else None) or []:
        try:
            location = StorageLocation(storage_location_id=location_id).get(synapse_client=syn)
        except SynapseHTTPError as e:
            if _status(e) != 403:
                raise
            continue  # created by someone else, so not usable by the service account
        if (
            location.storage_type is StorageLocationType.EXTERNAL_S3
            and location.bucket == bucket
            and not location.sts_enabled
        ):
            return location.storage_location_id
    raise IndexingError(
        f"Project {project_id} has no upload storage location on s3://{bucket} created by this "
        "service account. Each deploy sets it up (infra/bucket)"
    )


def resolve_storage(syn: Synapse, project_name: str, bucket: str) -> tuple[str, int]:
    """
    The bucket's Synapse project, by name, and its storage location on the bucket:
    (project_id, storage_location_id). Never creates either: a project made here, before its
    upload destination is set, would store uploads in Synapse's default storage. A missing one
    raises IndexingError, which is not retried.
    """
    project_id = find_entity_id(project_name, None, synapse_client=syn)
    if project_id is None:
        raise IndexingError(
            f"The service account sees no Synapse project named '{project_name}'. "
            "Each deploy creates it (infra/bucket)"
        )
    return project_id, resolve_storage_location(syn, project_id, bucket)


def index_file(
    syn: Synapse,
    *,
    bucket: str,
    key: str,
    size: int,
    md5: str,
    content_type: str,
    annotations: dict,
    project_id: str,
    storage_location_id: int,
    activity_id: str,
) -> dict:
    """
    Make s3://bucket/key the file {dirname(key)}/{basename(key)} under the project, creating
    folders as needed, with the given MD5, size, content type and annotations: S3 is never
    called. Compared with the file in Synapse: a missing file is created; one whose file handle
    has another MD5 or size gets a new version; one that lacks one of the annotations, or has
    another value of one, gets them with no new version; any other is left unchanged. The
    file's other annotations are kept. Each file written, or that has no provenance activity, is
    linked to the run's activity.

    Returns {"message": "created" | "new version" | "annotations updated" | "provenance linked"
    | "unchanged", "entityId"}, the entity ID with its version ("syn123.4").
    """
    filename = posixpath.basename(key)
    parent_id = ensure_folders(syn, project_id, posixpath.dirname(key))

    def new_file_handle() -> str:
        handle = wrap_async_to_sync(
            syn.rest_post_async(
                "/externalFileHandle/s3",
                body=json.dumps(
                    {
                        "concreteType": "org.sagebionetworks.repo.model.file.S3FileHandle",
                        "fileName": filename,
                        "contentSize": size,
                        "contentType": content_type,
                        "contentMd5": md5,
                        "bucketName": bucket,
                        "key": key,
                        "storageLocationId": storage_location_id,
                    }
                ),
                endpoint=syn.fileHandleEndpoint,
            )
        )
        return handle["id"]

    existing_id = find_entity_id(filename, parent_id, synapse_client=syn)
    if existing_id is None:
        # With a data file handle the model stores metadata only and uploads nothing. A conflict
        # (409) fails the file.
        entity = File(
            parent_id=parent_id,
            name=filename,
            data_file_handle_id=new_file_handle(),
            synapse_store=False,
            create_or_update=False,
            annotations=annotations,
        ).store(synapse_client=syn)
        return _linked(syn, "created", entity, activity_id)

    entity = File(id=existing_id, download_file=False).get(synapse_client=syn)
    handle, current = entity.file_handle, entity.annotations or {}
    same_data = handle is not None and (handle.content_md5, handle.content_size) == (md5, size)
    # Synapse gives every annotation as a list
    same_annotations = all(
        current.get(k) == (v if isinstance(v, list) else [v]) for k, v in annotations.items()
    )
    if same_data and same_annotations:
        if _has_activity(syn, entity):
            return _indexed("unchanged", entity)
        return _linked(syn, "provenance linked", entity, activity_id)
    entity.annotations = current | annotations
    if same_data:
        entity.force_version = False
        return _linked(syn, "annotations updated", entity.store(synapse_client=syn), activity_id)
    # Point the existing entity at a new file handle: a new version of the same file
    entity.data_file_handle_id = new_file_handle()
    return _linked(syn, "new version", entity.store(synapse_client=syn), activity_id)


def _linked(syn: Synapse, message: str, entity: File, activity_id: str) -> dict:
    """
    Link the file's current version to the activity, its generatedBy. The model's activity=
    would update the activity itself for every file, which conflicts across files.
    """
    wrap_async_to_sync(
        syn.rest_put_async(f"/entity/{entity.id}/generatedBy?generatedBy={activity_id}")
    )
    return _indexed(message, entity)


def _has_activity(syn: Synapse, entity: File) -> bool:
    try:
        wrap_async_to_sync(syn.rest_get_async(f"/entity/{entity.id}/generatedBy"))
    except SynapseHTTPError as e:
        if _status(e) != 404:
            raise
        return False
    return True


def create_activity(syn: Synapse, *, name: str, description: str, used_url: str) -> str:
    """A new provenance activity that used the URL, and its ID."""
    activity = wrap_async_to_sync(
        syn.rest_post_async(
            "/activity",
            body=json.dumps(
                {
                    "name": name,
                    "description": description,
                    "used": [
                        {
                            "concreteType": "org.sagebionetworks.repo.model.provenance.UsedURL",
                            "name": used_url.rpartition("/")[2],
                            "url": used_url,
                            "wasExecuted": False,
                        }
                    ],
                }
            ),
        )
    )
    return activity["id"]


def _indexed(message: str, entity: File) -> dict:
    return {"message": message, "entityId": f"{entity.id}.{entity.version_number}"}


# (project ID, folder path) → folder ID, of every folder found or made in this container.
# sync.py clears it after any error, as it does its login: a folder deleted in Synapse costs one
# failed file.
# ponytail: an unbounded dict per container, fine for one project's folders; an LRU if a
# container ever serves many projects
folder_ids = {}


def ensure_folders(syn: Synapse, project_id: str, dirname: str) -> str:
    """The Synapse ID of the folder at dirname under the project, creating missing folders."""
    parent_id, path = project_id, ""
    for name in dirname.split("/") if dirname else []:
        path += f"/{name}"
        if (project_id, path) not in folder_ids:
            folder_id = find_entity_id(name, parent_id, synapse_client=syn)
            if folder_id is None:
                folder_id = _create_folder(syn, name, parent_id)
            folder_ids[(project_id, path)] = folder_id
        parent_id = folder_ids[(project_id, path)]
    return parent_id


def _create_folder(syn: Synapse, name: str, parent_id: str) -> str:
    """
    Create the folder, or return the one a concurrent file worker just created. With
    create_or_update the store would update that folder instead, which fails with 412 when
    another worker changes it at the same moment (seen at 5 concurrent workers).
    """
    try:
        folder = Folder(name=name, parent_id=parent_id, create_or_update=False).store(
            synapse_client=syn
        )
        return folder.id
    except SynapseHTTPError as e:
        if _status(e) != 409:
            raise
        folder_id = find_entity_id(name, parent_id, synapse_client=syn)
        if folder_id is None:
            raise
        return folder_id
