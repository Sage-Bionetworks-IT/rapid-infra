"""
Index S3 objects into Synapse as external S3 file handles, without moving the data.

Ported from s3-synapse-sync (https://github.com/Sage-Bionetworks/s3-synapse-sync,
s3_synapse_sync/lambda_function.py at d309a37), Copyright 2020 Institute for Systems Biology,
licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0).

Changes from upstream:

- One entry point, index_file(), that takes a bucket/key with its MD5, size, content type and
  annotations instead of an S3 notification event, and reports whether it created the file,
  added a version, updated its annotations or left it unchanged
- No object is read: the MD5 is the sidecar's and the size is Prepare's listing's (upstream
  read the ETag, or the whole object). A file whose live Synapse file handle has another MD5
  or size gets a new version (upstream compared the MD5 only); one with another content type
  gets a new file handle, and one whose annotations differ gets them, both without a new version
- The project and its storage location are resolved once per run, and the location must be an
  external S3 location on this bucket (upstream took the project's first upload location,
  whatever it pointed at). Both are looked up, never created: tools/setup_synapse_projects.py
  sets them up after each deploy (resolve_storage). Contributors upload with read-write STS
  credentials from a separate, empty "shim" folder whose STS location covers the whole bucket
  (also set up by the script); files are indexed at the project root, mirroring their S3 keys,
  on the project's non-STS location
- Each file it writes is linked to the run's provenance activity
- Empty path segments (a//b) are skipped instead of creating unnamed folders
- A folder created concurrently by another worker is looked up, not updated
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

# A sidecar extension's annotation starts with this (receipt.EXTENSION_PREFIX), and the pipeline
# owns every one, whatever its name
EXTENSION_PREFIX = "ext."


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
        "service account. tools/setup_synapse_projects.py sets it up"
    )


def resolve_storage(
    syn: Synapse, project_name: str, bucket: str, service_account_id: str
) -> tuple[str, int]:
    """
    The bucket's Synapse project, by name, and its storage location on the bucket:
    (project_id, storage_location_id). Never creates either: a project made here, before its
    upload destination is set, would store uploads in Synapse's default storage. A missing one,
    or a project that the service account (service_account_id) did not create, raises
    IndexingError, which is not retried: tools/setup_synapse_projects.py creates each.
    """
    project_id = find_entity_id(project_name, None, synapse_client=syn)
    if project_id is None:
        raise IndexingError(
            f"The service account sees no Synapse project named '{project_name}'. "
            "tools/setup_synapse_projects.py creates it (CI runs it after every deploy)"
        )
    if str(Project(id=project_id).get(synapse_client=syn).created_by) != str(service_account_id):
        raise IndexingError(
            f"Synapse project {project_id} ('{project_name}') was not created by the service "
            f"account {service_account_id}: only a project that tools/setup_synapse_projects.py "
            "created is indexed into"
        )
    return project_id, resolve_storage_location(syn, project_id, bucket)


def index_file(
    syn: Synapse,
    *,
    bucket: str,
    key: str,
    size: int,
    md5: str,
    content_type: str | None,
    annotations: dict,
    owned: set,
    set_once: set,
    project_id: str,
    storage_location_id: int,
    activity_id: str,
) -> dict:
    """
    Make s3://bucket/key the file {dirname(key)}/{basename(key)} under the project, creating
    folders as needed, with the given MD5, size, content type and annotations: S3 is never
    called. Compared with the file in live Synapse: a missing file is created; one whose file
    handle has another MD5 or size gets a new file handle, a new version; one with the same MD5
    and size but another content type gets a new file handle with no new version; one whose
    annotations differ gets them, with no new version; one whose current version has no
    provenance activity is linked to this run's; any other is left unchanged, with no write.
    Only the owned keys, and those that start with EXTENSION_PREFIX, are compared and replaced:
    one of them that is not in annotations is removed. An owned key in set_once keeps the value
    the file has, and is set only on a file without one. Any other annotation on the file is
    someone else's, and is kept. A file that is
    written is linked to the run's provenance activity, which makes no new version.

    Returns {"message": "created" | "new version" | "metadata updated" (another content type)
    | "annotations updated" | "provenance linked" | "unchanged", "fileHandleId", "entityId"},
    entityId versioned ("syn123.4"), and for "metadata updated" and "annotations updated" the
    activity the version was linked to before, "previousActivityId" (None if it had none).
    """
    filename = posixpath.basename(key)
    if not filename:
        raise ValueError(f"'{key}' is a folder, not a file")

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
        # (409) fails the file, and the next run finds it.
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
    if entity.data_file_handle_id is None:
        # Another entity type of the file's name, e.g. a folder: storing a File over it is a 500
        # that synapseclient retries until the Lambda times out
        raise ValueError(f"Synapse's {existing_id} at '{key}' is not a file")
    handle = entity.file_handle
    same_data = handle is not None and (handle.content_md5, handle.content_size) == (md5, size)
    same_type = (
        same_data
        # Synapse stores a file handle created without a content type as "NOT_SET"
        and (None if handle.content_type == "NOT_SET" else handle.content_type) == content_type
    )
    current = entity.annotations or {}
    annotations = {**annotations, **{k: current[k] for k in set_once if k in current}}
    ours = {k for k in current if k in owned or k.startswith(EXTENSION_PREFIX)}
    # Synapse returns every annotation as a list
    wanted = {k: v if isinstance(v, list) else [v] for k, v in annotations.items()}
    if same_type and {k: current[k] for k in ours} == wanted:
        if _activity_id(syn, entity):
            return _indexed("unchanged", entity)
        return _linked(syn, "provenance linked", entity, activity_id)

    entity.annotations = {k: v for k, v in current.items() if k not in ours} | annotations
    if same_data:
        # Never a new version: Synapse keeps the version for a new file handle with the same MD5.
        # With the same content type, only the annotations are stored (no entity update).
        entity.force_version = False
        message = "annotations updated"
        if not same_type:
            entity.data_file_handle_id = new_file_handle()
            message = "metadata updated"
        # The same version is relinked to this run's activity: Finalize deletes the activity it
        # had before once no file is linked to that activity
        previous = _activity_id(syn, entity)
        result = _linked(syn, message, entity.store(synapse_client=syn), activity_id)
        return {**result, "previousActivityId": previous}
    # Point the existing entity at the new handle: a new version of the same file
    entity.data_file_handle_id = new_file_handle()
    return _linked(syn, "new version", entity.store(synapse_client=syn), activity_id)


def _linked(syn: Synapse, message: str, entity: File, activity_id: str) -> dict:
    # Sets the current version's generatedBy. The model's activity= would update the activity itself
    # for every file, which only its creator may do, and which conflicts across batches.
    wrap_async_to_sync(
        syn.rest_put_async(f"/entity/{entity.id}/generatedBy?generatedBy={activity_id}")
    )
    return _indexed(message, entity)


def _activity_id(syn: Synapse, entity: File) -> str | None:
    """The current version's generatedBy activity ID, or None if it has none (its link failed)."""
    try:
        activity = wrap_async_to_sync(syn.rest_get_async(f"/entity/{entity.id}/generatedBy"))
    except SynapseHTTPError as e:
        if _status(e) != 404:
            raise
        return None
    return activity["id"]


def _indexed(message: str, entity: File) -> dict:
    return {
        "message": message,
        "fileHandleId": entity.data_file_handle_id,
        "entityId": f"{entity.id}.{entity.version_number}",
    }


def create_activity(syn: Synapse, *, name: str, description: str, url: str, url_name: str) -> str:
    """A new provenance activity (POST /activity) that used the URL; its ID."""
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
                            "name": url_name,
                            "url": url,
                            "wasExecuted": False,
                        }
                    ],
                }
            ),
        )
    )
    return activity["id"]


# (project ID, folder path) → folder ID, for every folder found or made in this container.
# sync.py clears it after any error, as it does its cached login: a folder deleted in Synapse costs
# one failed attempt, which the Map's retry recovers.
# ponytail: an unbounded dict per container, fine for one project's folders; an LRU if a
# container ever serves many projects
folder_ids = {}


def ensure_folders(syn: Synapse, project_id: str, dirname: str) -> str:
    """The Synapse ID of the folder at dirname under the project, creating missing folders."""
    parent_id, path = project_id, ""
    for name in (n for n in dirname.split("/") if n):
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
