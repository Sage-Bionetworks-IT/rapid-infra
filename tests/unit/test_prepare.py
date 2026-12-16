import copy
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest
from synapseclient.models import StorageLocationType
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import finalize
import indexer
import prepare
import receipt
import task_run
import telemetry
from src import rddc_sidecar
from src.config_schema import check
from tests.unit.fakes import (
    FakeFile,
    FakeFolder,
    FakeProject,
    FakeS3,
    FakeStorageLocation,
    FakeSynapse,
    SynapseServer,
    _World,
    client_error,
    fake_find_entity_id,
    upload_task,
)

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import make_fixtures  # noqa: E402

BUCKET, SOURCE, CONTRIBUTOR, BATCH = "provider-a", "src-01", "org-01", "fx-01"
PREFIX = f"{SOURCE}/{BATCH}/"
KEY = f"{PREFIX}_sidecar.json"
RESULTS = "results"
LOCK = f"locks/{BUCKET}/{PREFIX}lock.json"
ARN = "arn:aws:states:us-east-1:111111111111:execution:sync:run-1"
STARTED = "2026-12-09T12:00:00.000Z"
OTHER = "arn:aws:states:us-east-1:111111111111:execution:sync:run-0"
VISITS = "registry/visits.csv"
PATIENTS = "fhir/Patient.ndjson"
README = "docs/README.txt"

SECRET_A = "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-dev/run/run-1"
# The Synapse user who submits each sidecar
UPLOADER = "7000001"
SUBMISSIONS = "submissions"
# What config gives each bucket's runs (the intake state machine's projects)
PROJECTS = {
    BUCKET: {"contributorId": CONTRIBUTOR, "notify": {}, "dataManagerId": "1234567"},
    "provider-b": {
        "contributorId": "org-02",
        "notify": {"contributors": ["7000001"], "failure": ["3412395"], "success": []},
        "dataManagerId": "7654321",
    },
}
# Each bucket's project in Synapse, as the apply executor sets it up: its name, data manager,
# source and storage location
SETUP = {
    BUCKET: ("RAPID A", "1234567", SOURCE, 9),
    "provider-b": ("RAPID B", "7654321", "src-02", 10),
}


@pytest.fixture(autouse=True)
def executions(monkeypatch):
    """Execution ARN → status, for DescribeExecution; an ARN not in it does not exist."""
    statuses = {}

    class FakeStepFunctions:
        def describe_execution(self, executionArn):
            if executionArn not in statuses:
                raise client_error("ExecutionDoesNotExist", "DescribeExecution")
            return {"status": statuses[executionArn]}

    monkeypatch.setattr(prepare, "sfn", FakeStepFunctions())
    return statuses


@pytest.fixture
def s3(monkeypatch, validator):
    """A FakeS3 for Prepare. Every test that uploads to it runs the validator."""
    fake = FakeS3()
    monkeypatch.setattr(prepare, "s3", fake)
    return fake


def set_up(world, bucket, name, run_as, source_id, location_id):
    """
    The project the apply executor sets up for the bucket, created by its data manager: its data,
    submissions and report folders, its storage location on the bucket, and its Upload Task.
    """
    project_id = world.new_id()
    world.entities[(None, name)] = {"id": project_id, "type": "project", "created_by": run_as}
    folders = []
    for folder in ("data", SUBMISSIONS, "intake-reports"):
        world.entities[(project_id, folder)] = {"id": world.new_id(), "type": "folder"}
        folders.append(world.entities[(project_id, folder)]["id"])
    world.locations[location_id] = {"bucket": bucket, "type": StorageLocationType.EXTERNAL_S3}
    world.readable.add(location_id)
    world.tasks[bucket] = upload_task(
        len(world.tasks) + 1,
        project_id,
        run_as=run_as,
        location_id=location_id,
        folders=folders,
        source_id=source_id,
    )


@pytest.fixture(autouse=True)
def syn(monkeypatch):
    """Synapse as apply and the data manager leave it: each bucket's project and its Upload Task."""
    world = FakeSynapse()
    world.tasks = {}
    for bucket, setup in SETUP.items():
        set_up(world, bucket, *setup)
    _World.current = world

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            return {"SecretString": json.dumps({"access_token": f"token-{SecretId}"})}

    monkeypatch.setattr(task_run, "secrets", FakeSecrets())
    monkeypatch.setattr(prepare.synapseclient, "Synapse", lambda **_: world)
    monkeypatch.setattr(prepare, "Project", FakeProject)
    monkeypatch.setattr(prepare, "StorageLocation", FakeStorageLocation)
    monkeypatch.setattr(prepare, "File", FakeFile)
    monkeypatch.setattr(prepare, "Folder", FakeFolder)
    monkeypatch.setattr(prepare, "find_entity_id", fake_find_entity_id)
    yield world
    _World.current = None


@pytest.fixture(autouse=True)
def run_api(monkeypatch):
    """Synapse's run API, as task_run calls it with the run's token: each status reported."""
    server = SynapseServer({}, access_token=f"token-{SECRET_A}")
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


def submissions_folder(bucket=BUCKET):
    return _World.current.tasks[bucket]["taskProperties"]["submissionsFolderId"]


def good(batch_id=BATCH, bucket=BUCKET):
    """make_fixtures' valid batch: (sidecar, {relative path: content})."""
    return make_fixtures.good(bucket, SOURCE, CONTRIBUTOR, batch_id, receipt.SUPPORTED_VERSION)


def item(sidecar, path):
    return make_fixtures.item((sidecar, None), path)


def upload(s3, sidecar, files, prefix=PREFIX, name="_sidecar.json", bucket=BUCKET, user=UPLOADER):
    """
    Upload the files to S3, then submit the sidecar (a dict, or its bytes), named name, to the
    bucket's Upload Task; returns the submission.
    """
    for path, content in files.items():
        s3.put(bucket, prefix + path, content)
    body = sidecar if isinstance(sidecar, bytes) else json.dumps(sidecar).encode()
    return _World.current.submit(submissions_folder(bucket), name, body, user)


def run(submission=None, bucket=BUCKET, execution_arn=ARN, traceparent="", projects=PROJECTS):
    """
    The execution of the run Synapse made for the submission (by default the last one) to the
    bucket's Upload Task, by whoever submitted last, as Invoke starts it.
    """
    world = _World.current
    task_id, run_id = world.task_run(
        world.tasks[bucket], submission or world.submissions[-1], world.submitters[-1]
    )
    event = {
        "invocation": {
            "taskId": task_id,
            "taskRunId": run_id,
            "tokenRef": SECRET_A,
            "traceparent": traceparent,
        },
        "runId": "run-1",
        "executionArn": execution_arn,
        "startTime": STARTED,
        "projects": copy.deepcopy(projects),
    }
    return prepare.handler(event, None)


def written(s3, name):
    return json.loads(s3.objects[(RESULTS, f"runs/run-1/{name}")]["body"])


def rows(s3):
    return {r["relativePath"]: r for r in written(s3, "receipt.json")["rows"]}


def lock_holder(s3):
    return json.loads(s3.objects[(RESULTS, LOCK)]["body"])["executionArn"]


def register(submission, path=VISITS, bucket=BUCKET):
    """
    What Sync leaves of an accepted run of the submission: a file at data/<PREFIX><path> whose
    provenance activity used the submission's version.
    """
    world = _World.current
    parent = world.tasks[bucket]["taskProperties"]["dataFolderId"]
    *folders, name = (PREFIX + path).split("/")
    for folder in folders:
        if (parent, folder) not in world.entities:
            world.entities[(parent, folder)] = {"id": world.new_id(), "type": "folder"}
        parent = world.entities[(parent, folder)]["id"]
    entity = {"id": world.new_id(), "type": "file", "handle_id": None, "versions": 1}
    world.entities[(parent, name)] = entity
    used = {
        "targetId": submission["sidecarEntityId"],
        "targetVersionNumber": submission["versionNumber"],
    }
    activity = {"id": f"act-{entity['id']}", "used": [{"reference": used}]}
    world.activities[activity["id"]] = activity
    world.generated_by[(entity["id"], 1)] = activity["id"]


def test_good_batch(s3, syn, run_api):
    sidecar, files = good()
    submission = upload(s3, sidecar, files)

    context = run()

    task = syn.tasks[BUCKET]
    properties = task["taskProperties"]
    assert context == {
        "runId": "run-1",
        "executionArn": ARN,
        "startTime": STARTED,
        "taskId": task["taskId"],
        "taskRunId": 1,
        # The bucket of the task's storage location
        "bucket": BUCKET,
        "prefix": PREFIX,
        # Where the sidecar would be in its folder: it is only in Synapse
        "sidecarKey": KEY,
        "sidecarEntityId": submission["sidecarEntityId"],
        "sidecarEntityVersion": 1,
        "sourceId": SOURCE,
        "contributorId": CONTRIBUTOR,
        "batchId": BATCH,
        "sidecarId": sidecar["@id"],
        "sidecarVersion": "0.1.0",
        "runAsPrincipalId": "1234567",
        "tokenRef": SECRET_A,
        # Who submitted the sidecar, as Synapse records the run
        "submitter": {"submittedBy": UPLOADER},
        # Where the run registers the batch: the task's
        "storage": {
            "projectId": task["projectId"],
            "dataStorageLocationId": 9,
            "dataFolderId": properties["dataFolderId"],
            "reportFolderId": properties["reportFolderId"],
        },
        "notify": {},
        "annotationKeys": receipt.ANNOTATION_KEYS,
        "receiptKey": "runs/run-1/receipt.json",
        "itemsKey": "runs/run-1/items.json",
        "mapResultsPrefix": "runs/run-1/map",
        "itemCount": 3,
        "rejected": False,
        "busy": False,
        # Tracing is off
        "traceparent": "",
    }
    found = rows(s3)
    assert written(s3, "items.json") == [
        {
            "relativePath": path,
            "key": PREFIX + path,
            "size": len(files[path]),
            "md5": hashlib.md5(files[path]).hexdigest(),
            "versionId": s3.objects[(BUCKET, PREFIX + path)]["version"],
            "contentType": item(sidecar, path)["encodingFormat"],
            # test_each_class_gets_its_annotations and the tests after it check their values
            "annotations": found[path]["annotations"],
        }
        for path in sorted(files)
    ]
    saved = written(s3, "receipt.json")
    assert saved["runContext"] == context
    assert saved["rddcSidecarSha"] == rddc_sidecar.SHA
    assert saved["rddcModelRef"] == rddc_sidecar.model_ref()
    assert saved["issues"] == []
    # The sidecar's row is not in rows: the report has it only when the batch is rejected
    assert saved["sidecarRow"] == receipt.row(
        batchId=BATCH,
        relativePath="_sidecar.json",
        observedSize=len(json.dumps(sidecar).encode()),
        s3VersionId=None,
    )
    # Every file qualifies (status None) for the Map to set REGISTERED or ERROR. A sidecar
    # without issues has no row.
    assert rows(s3) == {
        path: receipt.row(
            batchId=BATCH,
            relativePath=path,
            expectedSize=len(files[path]),
            observedSize=len(files[path]),
            expectedMd5=hashlib.md5(files[path]).hexdigest(),
            s3VersionId=s3.objects[(BUCKET, PREFIX + path)]["version"],
            annotations=found[path]["annotations"],
        )
        for path in files
    }
    # The report's columns, in order, then the annotations (more columns)
    assert list(rows(s3)[VISITS]) == [*receipt._COLUMNS, "annotations"]
    assert lock_holder(s3) == ARN
    # Logged in with the access token in the run's secret; the sidecar was read through Synapse,
    # and only the folder's listing from S3
    assert syn.logins == [f"token-{SECRET_A}"]
    assert s3.listed == [("list_object_versions", PREFIX)]
    # The run's progress, to Synapse: as Prepare starts, then once it is prepared
    assert run_api.statuses == [
        (
            f"/curation/task/{task['taskId']}/run/1",
            {"progress": 0, "message": "preparing: checking the sidecar and its folder"},
        ),
        (
            f"/curation/task/{task['taskId']}/run/1",
            {"progress": 10, "message": "prepared: 3 files"},
        ),
    ]


def test_the_validator_reads_the_downloaded_sidecar_before_prepare_reads_it(s3, monkeypatch):
    sidecar, files = good()
    upload(s3, sidecar, files)
    validate, opened, seen = receipt.validator_errors, [], []
    monkeypatch.setattr(
        prepare, "open", lambda path, mode: opened.append(path) or open(path, mode), raising=False
    )

    def validator_errors(path):
        seen.append((Path(path).name, Path(path).read_bytes(), list(opened)))
        return validate(path)

    monkeypatch.setattr(receipt, "validator_errors", validator_errors)

    # call under test
    run()

    # The file Synapse downloaded, as the run names it: no second copy, and not yet read
    assert seen == [("_sidecar.json", json.dumps(sidecar).encode(), [])]
    assert len(opened) == 1 and not Path(opened[0]).exists()


def test_the_run_context_and_rows_follow_their_schemas(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    check("RunContext", run())
    for row in written(s3, "receipt.json")["rows"]:
        check("ReportRow", row)


def test_the_runs_trace_continues_invokes(s3, monkeypatch):
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "tracer", provider.get_tracer("test"))
    sidecar, files = good()
    upload(s3, sidecar, files)
    invoke = f"00-{'1' * 32}-{'2' * 16}-01"

    context = run(traceparent=invoke)

    (span,) = [s for s in exporter.get_finished_spans() if s.name == "prepare"]
    # A child of Invoke's span, which the invocation names
    assert (f"{span.parent.trace_id:032x}", f"{span.parent.span_id:016x}") == ("1" * 32, "2" * 16)
    # Every later state's span is a child of this one
    assert context["traceparent"] == (
        f"00-{span.context.trace_id:032x}-{span.context.span_id:016x}"
        f"-{span.context.trace_flags:02x}"
    )
    assert span.attributes["rapid.sidecar.key"] == KEY
    assert span.attributes["rapid.file_count"] == len(files)


def test_a_fhir_patient_file_gets_its_metadata(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)

    run()

    (patients,) = [i for i in written(s3, "items.json") if i["relativePath"] == PATIENTS]
    assert patients["contentType"] == "application/fhir+ndjson"
    assert patients["annotations"] == {
        "modality": "clinical_fhir",
        "resourceType": "Patient",
        "recordCount": 30,
        "rddcFileId": item(sidecar, PATIENTS)["@id"],
        "rddcClass": "FhirNdjsonFile",
        "fileSetId": "fhir_bulk_export",
        "conformsTo": "http://hl7.org/fhir/R4",
        # The batch's sensitivity
        "directIdentifiersRemoved": True,
        "synthetic": True,
        "containsDates": True,
        "containsSubStateGeography": False,
        "containsFreeText": False,
        "containsBiometricIdentifiers": False,
    }
    assert rows(s3)[PATIENTS]["annotations"] == patients["annotations"]


def _metadata(fields, batch=None, sets=None):
    """file_metadata() of a file with these fields, in a batch with this sensitivity."""
    doc = {"sensitivity": {} if batch is None else batch}
    return receipt.file_metadata(fields, doc, sets or {})


@pytest.mark.parametrize(
    "fields, expected",
    [
        (
            {"additionalType": "rddc:FhirNdjsonFile", "resourceType": "Observation"},
            {
                "modality": "clinical_fhir",
                "rddcClass": "FhirNdjsonFile",
                "resourceType": "Observation",
            },
        ),
        # A FHIR bundle has a bundleType, not one resourceType
        (
            {"additionalType": "rddc:FhirBundleFile", "bundleType": "collection"},
            {
                "modality": "clinical_fhir",
                "rddcClass": "FhirBundleFile",
                "bundleType": "collection",
            },
        ),
        # Each of the class's fields that holds a string, number, boolean or list of strings,
        # except the file handle's fields, free text and subject IDs
        (
            {
                "additionalType": "rddc:BamFile",
                "measurementTechnique": "wgs",
                "referenceGenome": "GRCh38",
                "sequencingPlatform": "illumina",
                "platform": "Illumina NovaSeq X",
                "name": "a.bam",
                "description": "Reads",
                "subjectIds": ["p1"],
                "sha256": "0" * 64,
                "wasDerivedFrom": [{"@id": "f"}],
            },
            {
                "modality": "genomics",
                "rddcClass": "BamFile",
                "measurementTechnique": "wgs",
                "referenceGenome": "GRCh38",
                "sequencingPlatform": "illumina",
                "platform": "Illumina NovaSeq X",
            },
        ),
        # A number is a float, whether or not the sidecar wrote it as one
        (
            {"additionalType": "rddc:WfdbSignalFile", "samplingRate": 250},
            {"modality": "sensor", "rddcClass": "WfdbSignalFile", "samplingRate": 250.0},
        ),
        (
            {"additionalType": "rddc:TabularFile", "recordCount": 0},
            {"modality": "clinical_tabular", "rddcClass": "TabularFile", "recordCount": 0},
        ),
        # Not a FHIR class: its resourceType is not copied
        (
            {"additionalType": "rddc:TabularFile", "resourceType": "Patient"},
            {"modality": "clinical_tabular", "rddcClass": "TabularFile"},
        ),
        (
            {"additionalType": "rddc:DocumentationFile", "recordCount": None},
            {"modality": "metadata", "rddcClass": "DocumentationFile"},
        ),
        ({"additionalType": "rddc:BamFile"}, {"modality": "genomics", "rddcClass": "BamFile"}),
        # Unknown class (a schema error): no modality
        ({"additionalType": "rddc:Nothing"}, {"rddcClass": "Nothing"}),
    ],
)
def test_each_class_gets_its_annotations(fields, expected):
    item_ = {"@id": "urn:uuid:x", "encodingFormat": "text/csv", **fields}
    content_type, annotations = _metadata(item_)
    assert content_type == "text/csv"
    for flag in receipt._UNKNOWN_SENSITIVITY:  # every file gets each flag
        del annotations[flag]
    assert annotations == {"rddcFileId": "urn:uuid:x", **expected}


@pytest.mark.parametrize(
    "additional_type, file, batch, flag, expected",
    [
        # The class's fixed value wins, whatever the file and the batch say
        ("rddc:BamFile", None, {"containsDates": True}, "containsDates", False),
        ("rddc:ClinicalDocumentFile", None, {"containsFreeText": False}, "containsFreeText", True),
        (
            "rddc:FacialImagingFile",
            None,
            {"containsBiometricIdentifiers": False},
            "containsBiometricIdentifiers",
            True,
        ),
        # Without a fixed value, the file's flag wins, then the batch's
        (
            "rddc:TabularFile",
            {"containsDates": False},
            {"containsDates": True},
            "containsDates",
            False,
        ),
        (
            "rddc:TabularFile",
            {"containsDates": None},
            {"containsDates": False},
            "containsDates",
            False,
        ),
        ("rddc:TabularFile", None, {"synthetic": True}, "synthetic", True),
        # The batch's flag comes before the class default
        ("rddc:DocumentationFile", None, {"containsDates": True}, "containsDates", True),
        ("rddc:DocumentationFile", None, {}, "containsDates", False),
        # When nothing sets the flag, it gets the value that claims less
        ("rddc:TabularFile", None, {}, "containsDates", True),
        ("rddc:TabularFile", None, {}, "containsBiometricIdentifiers", True),
        ("rddc:Nothing", None, {}, "containsFreeText", True),
        ("rddc:TabularFile", None, {}, "synthetic", False),
        ("rddc:TabularFile", None, {}, "directIdentifiersRemoved", False),
    ],
)
def test_sensitivity_resolution(additional_type, file, batch, flag, expected):
    fields = {"additionalType": additional_type}
    if file is not None:
        fields["sensitivity"] = file
    _, annotations = _metadata(fields, batch)
    assert annotations[flag] is expected


def test_a_file_in_two_sets_gets_lists():
    item_ = {
        "@id": "f",
        "@type": "cr:FileObject",
        "contentUrl": "fhir/Patient.ndjson",
        "additionalType": "rddc:FhirNdjsonFile",
        "resourceType": "Patient",
    }
    doc = {
        "sensitivity": {},
        "distribution": [
            {
                "@id": "a",
                "@type": "cr:FileSet",
                "conformsTo": ["http://hl7.org/fhir/R4"],
                "hasPart": [{"@id": "f"}],
            },
            {
                "@id": "b",
                "@type": "cr:FileSet",
                "conformsTo": ["http://hl7.org/fhir/R4", "http://hl7.org/fhir/us/core/STU6.1"],
                "hasPart": [{"@id": "f"}],
            },
            item_,
        ],
    }
    _, annotations = receipt.file_metadata(item_, doc, receipt.file_sets(doc))
    assert annotations["fileSetId"] == ["a", "b"]
    assert annotations["conformsTo"] == [
        "http://hl7.org/fhir/R4",
        "http://hl7.org/fhir/us/core/STU6.1",
    ]


@pytest.mark.parametrize(
    "includes, excludes, member",
    [
        (["fhir/*.ndjson"], None, True),
        # * stays within a path segment, ** crosses segments
        (["*.ndjson"], None, False),
        (["**/*.ndjson"], None, True),
        (["fhir/**"], ["fhir/Patient.*"], False),
        (["fhir/**"], ["fhir/Encounter.*"], True),
    ],
)
def test_a_set_of_globs_has_the_files_they_select(includes, excludes, member):
    item_ = {
        "@id": "f",
        "@type": "cr:FileObject",
        "contentUrl": "fhir/Patient.ndjson",
        "additionalType": "rddc:FhirNdjsonFile",
    }
    globbed = {"@id": "g", "@type": "cr:FileSet", "includes": includes}
    if excludes:
        globbed["excludes"] = excludes
    doc = {"sensitivity": {}, "distribution": [globbed, item_]}
    _, annotations = receipt.file_metadata(item_, doc, receipt.file_sets(doc))
    assert (annotations.get("fileSetId") == "g") is member


def test_each_document_of_a_set_selected_by_globs_only_gets_its_standard():
    # rddc-model's own example: a C-CDA set with no hasPart, as the generator writes a set of
    # more than 10,000 files
    doc = json.loads(
        (
            rddc_sidecar.source() / rddc_sidecar._SCHEMA_DIR / "examples/ccda_document_set.json"
        ).read_text()
    )
    sets = receipt.file_sets(doc)
    documents = [
        i for i in doc["distribution"] if i.get("additionalType") == "rddc:CcdaDocumentFile"
    ]
    (ccda_set,) = [i for i in doc["distribution"] if i["@type"] == "cr:FileSet"]
    (standard,) = ccda_set["conformsTo"]
    assert documents and "hasPart" not in ccda_set
    for document in documents:
        _, annotations = receipt.file_metadata(document, doc, sets)
        assert annotations["fileSetId"] == ccda_set["@id"]
        assert annotations["conformsTo"] == standard


@pytest.mark.parametrize(
    "fields, batch, key, value",
    [
        ({"recordCount": "30"}, {}, "recordCount", None),
        ({"compression": ["gzip"]}, {}, "compression", None),
        ({"recordCount": True}, {}, "recordCount", None),
        # A file's flag of the wrong type falls through to the batch's, else to the value that
        # claims less
        (
            {"sensitivity": {"containsDates": "yes"}},
            {"containsDates": False},
            "containsDates",
            False,
        ),
        ({}, {"containsFreeText": 1}, "containsFreeText", True),
    ],
)
def test_a_value_of_the_wrong_type_is_not_used(fields, batch, key, value):
    item_ = {"additionalType": "rddc:TabularFile", **fields}
    _, annotations = _metadata(item_, batch)
    assert annotations.get(key) is value


def test_each_extension_is_an_annotation_under_ext():
    item_ = {
        "additionalType": "rddc:TabularFile",
        "additionalProperty": [
            {"propertyID": "ext:ta2_fdna:cohort", "value": "a"},
            # An extension given twice is a list
            {"propertyID": "ext:ta2_fdna:site", "value": "x"},
            {"propertyID": "ext:ta2_fdna:site", "value": "y"},
            {"propertyID": "ext:ta2_fdna:visit.day", "value": "3"},
            # A propertyID not of the schema's form, or a value that is not a string, is a schema
            # error and is not used
            {"propertyID": "cohort", "value": "b"},
            {"propertyID": "ext:ta2_fdna:n", "value": 3},
            "not an extension",
        ],
    }
    _, annotations = _metadata(item_)
    assert {k: v for k, v in annotations.items() if k.startswith("ext.")} == {
        "ext.ta2_fdna.cohort": "a",
        "ext.ta2_fdna.site": ["x", "y"],
        "ext.ta2_fdna.visit.day": "3",
    }
    assert receipt.EXTENSION_PREFIX == indexer.EXTENSION_PREFIX


def test_the_run_owns_every_annotation_a_file_can_get():
    for additional_type, fields in receipt._FIELDS.items():
        assert receipt.CLASSES[additional_type]  # a file class, with its modality
        item_ = {"@id": "f", "additionalType": additional_type}
        _, annotations = _metadata({**item_, "recordCount": 1})
        assert set(fields) <= set(receipt.ANNOTATION_KEYS)
        assert set(annotations) <= set(receipt.ANNOTATION_KEYS)


def test_each_sensitivity_flag_of_the_schema_has_its_unknown_value():
    # A new flag needs its value that claims less, in _UNKNOWN_SENSITIVITY: the schema cannot
    # say which value claims less
    flags = receipt.SCHEMA["$defs"]["SensitivityDeclaration"]["properties"].keys() - {"notes"}
    assert flags == receipt._UNKNOWN_SENSITIVITY.keys()


def test_a_content_type_of_the_wrong_type_is_left_out():
    content_type, _ = _metadata({"additionalType": "rddc:TabularFile", "encodingFormat": 5})
    assert content_type is None


def test_a_value_of_the_wrong_type_rejects_the_batch(s3):
    sidecar, files = good()
    item(sidecar, VISITS)["recordCount"] = "3"
    upload(s3, sidecar, files)

    assert run()["rejected"] is True
    found = rows(s3)
    assert "schema.invalid at `/distribution/2/recordCount`: " in found["_sidecar.json"]["message"]
    assert "recordCount" not in found[VISITS]["annotations"]
    assert written(s3, "items.json") == []


def test_settings_come_from_the_runs_task_and_its_buckets_config(s3, syn):
    sidecar, files = good(bucket="provider-b")
    upload(s3, sidecar, files, bucket="provider-b")
    context = run(bucket="provider-b")
    assert (context["bucket"], context["prefix"]) == ("provider-b", PREFIX)
    assert context["storage"]["projectId"] == syn.tasks["provider-b"]["projectId"]
    assert context["runAsPrincipalId"] == "7654321"
    assert context["tokenRef"] == SECRET_A
    assert (context["contributorId"], context["notify"]) == (
        "org-02",
        PROJECTS["provider-b"]["notify"],
    )
    # provider-b's source is src-02: the sidecar is for src-01
    assert context["sourceId"] == "src-02"
    assert context["rejected"] is True


def test_project_comes_from_the_task_not_the_sidecar(s3, syn):
    sidecar, files = good()
    upload(s3, {**sidecar, "synapse_project_name": "Someone else's project"}, files)
    assert run()["storage"]["projectId"] == syn.tasks[BUCKET]["projectId"]


@pytest.mark.parametrize(
    "url, prefix",
    [
        (f"s3://{BUCKET}/{PREFIX}", PREFIX),
        # check_sidecar rejects a url that is not the folder exactly
        (f"s3://{BUCKET}/{PREFIX}".rstrip("/"), PREFIX),
        (f"s3://{BUCKET}/my batch/", "my batch/"),
        # Not a folder of the task's bucket: the bucket's root, which folder_issues rejects
        (f"s3://{BUCKET}/", ""),
        (f"s3://provider-b/{PREFIX}", ""),
        (f"s3://{BUCKET}", ""),
        (f"https://{BUCKET}.s3.amazonaws.com/{PREFIX}", ""),
        (None, ""),
        (5, ""),
    ],
)
def test_the_batch_folder_is_the_sidecars_url_in_the_tasks_bucket(url, prefix):
    assert prepare._folder({"url": url}, BUCKET) == prefix


def test_an_unreadable_sidecar_names_no_folder():
    assert prepare._folder(None, BUCKET) == prepare._folder([1, 2], BUCKET) == ""


def test_the_sidecar_is_never_read_from_s3(s3, monkeypatch):
    sidecar, files = good()
    upload(s3, sidecar, files)
    # Where the sidecar would be in its folder, as a batch sent the way it was before the
    # executor: the object is not read, and is a second sidecar in the folder
    s3.put(BUCKET, KEY, b"not the submitted sidecar")
    get_object = s3.get_object

    def no_provider_read(**kwargs):
        assert kwargs["Bucket"] != BUCKET, f"read {kwargs['Bucket']}/{kwargs['Key']}"
        return get_object(**kwargs)

    monkeypatch.setattr(s3, "get_object", no_provider_read)

    context = run()

    # Not assert_rejected(): the object and the sidecar's own row share the path _sidecar.json
    assert (context["rejected"], context["itemCount"]) == (True, 0)
    assert written(s3, "receipt.json")["issues"] == [
        "another sidecar is in this folder or below it: `_sidecar.json`"
    ]


def _move(world, entity_id, parent_id, name=None):
    """Move the entity (in the fake Synapse) under parent_id, optionally renaming it."""
    ((key, entity),) = [(k, e) for k, e in world.entities.items() if e["id"] == entity_id]
    del world.entities[key]
    world.entities[(parent_id, name or key[1])] = entity


def _properties(world, bucket=BUCKET):
    return world.tasks[bucket]["taskProperties"]


@pytest.mark.parametrize(
    "change, message",
    [
        (
            lambda world, s: _properties(world).update(
                concreteType="org.sagebionetworks.repo.model.curation.execution."
                "ExternalExecutionTaskProperties"
            ),
            "is not an Upload Task",
        ),
        # A project of the same name that someone else made: the apply executor never set it up
        (
            lambda world, s: world.entities[(None, "RAPID A")].update(created_by="7000003"),
            "was not created by the run-as user 1234567",
        ),
        # Synapse lets only a storage location's creator read it
        (
            lambda world, s: world.readable.discard(9),
            "Storage location 9 is not the run-as user's",
        ),
        (lambda world, s: world.locations[9].update(sts=True), "is not the run-as user's"),
        (
            lambda world, s: world.locations[9].update(
                type=StorageLocationType.EXTERNAL_GOOGLE_CLOUD
            ),
            "is not the run-as user's",
        ),
        (
            lambda world, s: world.locations[9].update(bucket="provider-z"),
            "on a bucket of this environment",
        ),
        (
            lambda world, s: _properties(world).update(submissionsFolderId="syn1"),
            "is not in the task's submissions folder",
        ),
        # Another project's submission, whatever the task names
        (
            lambda world, s: _move(world, s["sidecarEntityId"], submissions_folder("provider-b")),
            "is not in the task's submissions folder",
        ),
        (
            lambda world, s: _move(
                world, s["sidecarEntityId"], world.entities[(None, "RAPID A")]["id"]
            ),
            "is not in the task's submissions folder",
        ),
        (
            lambda world, s: _move(
                world, s["sidecarEntityId"], submissions_folder(), "sidecar.json"
            ),
            re.escape("'sidecar.json' is not a *_sidecar.json"),
        ),
    ],
    ids=[
        "not an Upload Task",
        "someone else's project",
        "someone else's location",
        "an STS location",
        "not on S3",
        "another environment's bucket",
        "another submissions folder",
        "another project's submission",
        "outside the submissions folder",
        "not a sidecar",
    ],
)
def test_a_run_that_is_not_for_its_tasks_sidecar_raises(s3, syn, change, message):
    sidecar, files = good()
    submission = upload(s3, sidecar, files)
    change(syn, submission)

    with pytest.raises(prepare.InvalidSidecarError, match=message):
        # call under test
        run(submission)

    # Nothing is locked or written
    assert not [k for b, k in s3.objects if b == RESULTS]


def assert_rejected(s3, context, *messages):
    """
    Rejected: the sidecar row names every issue, no file is registered, and Prepare's last
    report says so.
    """
    assert context["rejected"] is True
    assert context["itemCount"] == 0
    # The run_api fixture's server
    _, status = urllib.request.urlopen.__self__.statuses[-1]
    assert status == {"progress": 10, "message": "prepared: the sidecar was rejected"}
    assert written(s3, "items.json") == []
    issues = written(s3, "receipt.json")["issues"]
    for message in messages:
        assert any(message in issue for issue in issues), (message, issues)
    sidecar_row = rows(s3)[context["sidecarKey"][len(context["prefix"]) :]]
    assert sidecar_row["status"] == "ERROR"
    assert sidecar_row["message"] == "; ".join(issues)
    assert written(s3, "receipt.json")["sidecarRow"] == sidecar_row


def test_a_sidecar_larger_than_prepares_memory_can_check_is_rejected_unread(s3, monkeypatch):
    monkeypatch.setattr(prepare, "MOST_SIDECAR_BYTES", 100)
    validated = []
    monkeypatch.setattr(receipt, "validator_errors", lambda path: validated.append(path) or [])
    sidecar, files = good()
    upload(s3, sidecar, files)

    # call under test
    context = run()

    size = len(json.dumps(sidecar).encode())
    assert_rejected(
        s3, context, f"the sidecar is {size} bytes, more than the 100 that Prepare's memory can"
    )
    # Neither the validator nor Prepare read it, so it names no folder
    assert validated == []
    assert context["prefix"] == ""
    assert rows(s3)["_sidecar.json"]["observedSize"] == size


def test_a_folder_holding_more_than_synapse_allows_rejects_the_batch(s3, monkeypatch):
    # Synapse allows 10,000; the batch folder holds fhir/, registry/ and docs/
    monkeypatch.setattr(receipt, "MAX_FOLDER_CHILDREN", 2)
    sidecar, files = good()
    upload(s3, sidecar, files)

    # call under test
    context = run()

    assert_rejected(
        s3, context, f"the folder `{PREFIX}` would hold 3 files and folders, more than the 2"
    )


@pytest.mark.parametrize(
    "body, issue",
    [
        (b"not json", "not valid JSON: "),
        (b"\xff\xfe", "not valid JSON: "),
        (b"[1, 2]", "not a JSON object"),
    ],
)
def test_unreadable_sidecar_is_rejected(s3, body, issue):
    _, files = good()
    upload(s3, body, files)

    context = run()

    assert_rejected(s3, context, issue)
    # With no url, it names no folder: the bucket's root, which is neither listed nor compared
    assert (context["prefix"], context["sidecarKey"]) == ("", "_sidecar.json")
    assert context["batchId"] == "_root"
    assert s3.listed == []
    assert list(rows(s3)) == ["_sidecar.json"]


@pytest.mark.parametrize(
    "url, issues",
    [
        (f"s3://{BUCKET}/", []),
        # Another bucket's folder is not one of the task's bucket
        (f"s3://provider-b/{PREFIX}", [f"`url` `s3://provider-b/{PREFIX}` is not the sidecar's"]),
    ],
)
def test_root_level_sidecar_is_rejected_and_the_bucket_is_not_listed(s3, url, issues):
    sidecar, files = good()
    s3.put(BUCKET, "README.txt", b"not part of any batch")
    upload(s3, {**sidecar, "url": url}, files, name="x_sidecar.json")

    context = run()

    assert_rejected(
        s3, context, "the sidecar is at the bucket's root `s3://provider-a/`: a batch is", *issues
    )
    assert (context["prefix"], context["sidecarKey"]) == ("", "x_sidecar.json")
    assert context["batchId"] == "_root"  # not the sidecar's batchId
    assert s3.listed == []
    assert list(rows(s3)) == ["x_sidecar.json"]
    assert json.loads(s3.objects[(RESULTS, f"locks/{BUCKET}/lock.json")]["body"])


@pytest.mark.parametrize(
    "changes, message",
    [
        (
            {"conformsTo": [make_fixtures.CROISSANT, make_fixtures.RDDC + "0.2.0"]},
            "unsupported sidecar version 0.2.0",
        ),
        ({"conformsTo": [make_fixtures.CROISSANT]}, "must name one RDDC sidecar version, not 0"),
        (
            {"conformsTo": [make_fixtures.RDDC + "0.1.0", make_fixtures.RDDC + "0.1.1"]},
            "must name one RDDC sidecar version, not 2",
        ),
        # A version must be the whole string
        ({"conformsTo": [make_fixtures.RDDC + "0.1.0\n"]}, "not 0"),
        (
            {"interaction": "withdraw", "noticeRef": "notice-0001"},
            "`interaction` `withdraw` is not supported",
        ),
        ({"interaction": None}, "`interaction` `None` is not supported"),
        (
            {"url": f"s3://{BUCKET}/{SOURCE}/{BATCH}"},
            f"`url` `s3://{BUCKET}/{SOURCE}/{BATCH}` is not the sidecar's folder "
            f"`s3://{BUCKET}/{PREFIX}`",
        ),
        # The folder is the url's: another batch's folder is not this batchId's
        (
            {"url": f"s3://{BUCKET}/{SOURCE}/fx-02/"},
            f"the sidecar is in `s3://{BUCKET}/{SOURCE}/fx-02/`, not `s3://{BUCKET}/{PREFIX}`",
        ),
        ({"sourceId": "src-09"}, f"`sourceId` `src-09` is not the bucket's `{SOURCE}`"),
        (
            {"contributorId": "org-09"},
            f"`contributorId` `org-09` is not the bucket's `{CONTRIBUTOR}`",
        ),
        ({"batchId": ".."}, "`batchId` `..` is not a valid ID"),
        # A valid RDDC ID that cannot be in a Synapse name
        ({"batchId": "b:01"}, "`batchId` `b:01` cannot be in a Synapse name"),
    ],
)
def test_each_sidecar_check_rejects(s3, changes, message):
    sidecar, files = good()
    doc = {**sidecar, **changes}
    # The files are in the folder the sidecar names
    upload(s3, doc, files, prefix=prepare._folder(doc, BUCKET))

    context = run()

    assert_rejected(s3, context, message)
    assert {rows(s3)[p]["status"] for p in files} == {"ERROR"}


def test_a_batch_outside_its_source_and_batch_folder_is_rejected(s3):
    # The RDDC batch location is <sourceId>/<batchId>/
    sidecar, files = good()
    prefix = "site-a/2026-12/"
    upload(s3, {**sidecar, "url": f"s3://{BUCKET}/{prefix}"}, files, prefix=prefix)

    context = run()

    assert context["prefix"] == prefix
    assert_rejected(
        s3,
        context,
        f"the sidecar is in `s3://{BUCKET}/{prefix}`, not `s3://{BUCKET}/{PREFIX}`: a batch's "
        "folder is its sourceId, then its batchId",
    )


def test_the_same_sidecar_sent_again_resumes_its_batch(s3):
    # A run registered part of the batch, and the contributor sends the same sidecar to finish it
    sidecar, files = good()
    first = upload(s3, sidecar, files)
    assert run()["rejected"] is False
    register(first)
    # by someone else, too
    again = upload(s3, sidecar, {}, user="7000123")

    context = run(execution_arn=ARN + "-again")

    # Synapse keeps the same bytes as the same version; the run's submitter is who sent it again
    assert again == first
    assert context["sidecarEntityVersion"] == 1
    assert context["submitter"] == {"submittedBy": "7000123"}
    assert context["rejected"] is False
    assert context["itemCount"] == len(files)


def test_a_sidecar_changed_since_its_batch_was_accepted_is_rejected(s3):
    # RDDC: once accepted, a sidecar cannot be edited; a corrected batch is a new batch
    sidecar, files = good()
    first = upload(s3, sidecar, files)
    assert run()["rejected"] is False
    # The accepted run's files, each linked to an activity that used the first version
    register(first)
    changed = upload(s3, {**sidecar, "description": "corrected after upload"}, {}, user="7000123")

    context = run(execution_arn=ARN + "-again")

    assert changed["versionNumber"] == 2
    assert context["sidecarEntityVersion"] == 2
    # Who sent this version
    assert context["submitter"] == {"submittedBy": "7000123"}
    assert_rejected(
        s3,
        context,
        "the sidecar differs from the one first accepted for this folder: an accepted sidecar "
        "cannot change, so upload the corrected batch with a new batchId",
    )


def test_a_rejected_sidecar_claims_no_folder(s3):
    # Its run registers nothing, so the corrected sidecar keeps the batchId
    sidecar, files = good()
    upload(s3, {**sidecar, "sourceId": "src-09"}, files)
    assert run()["rejected"] is True

    upload(s3, sidecar, {})
    context = run(execution_arn=ARN + "-again")

    assert context["rejected"] is False
    assert context["itemCount"] == len(files)


def test_a_run_whose_run_as_user_is_not_the_buckets_data_manager_raises(s3):
    # The task's run-as user created the project and the location, but config names another
    # data manager for the bucket
    sidecar, files = good()
    upload(s3, sidecar, files)
    projects = {**PROJECTS, BUCKET: {**PROJECTS[BUCKET], "dataManagerId": "2000009"}}

    with pytest.raises(
        prepare.InvalidSidecarError, match="1234567 is not provider-a's data manager"
    ):
        # call under test
        run(projects=projects)

    assert not [k for b, k in s3.objects if b == RESULTS]


def test_a_listed_file_that_arrives_late_is_registered_when_the_same_sidecar_is_sent_again(s3):
    sidecar, files = good()
    late = sorted(files)[0]
    upload(s3, sidecar, {p: c for p, c in files.items() if p != late})
    assert run()["itemCount"] == len(files) - 1
    assert rows(s3)[late]["status"] == "MISSING"

    s3.put(BUCKET, PREFIX + late, files[late])
    upload(s3, sidecar, {})
    context = run(execution_arn=ARN + "-again")

    assert context["rejected"] is False
    assert context["itemCount"] == len(files)
    assert rows(s3)[late]["status"] is None


def test_a_folder_segment_that_cannot_name_a_synapse_folder_rejects(s3):
    sidecar, files = good()
    prefix = "site:a/2026-12/"
    upload(s3, {**sidecar, "url": f"s3://{BUCKET}/{prefix}"}, files, prefix=prefix)

    context = run()

    assert_rejected(
        s3, context, f"the folder `s3://{BUCKET}/{prefix}` has `site:a`, which cannot name a"
    )


def _named(batch_id, url_prefix):
    return {"batchId": batch_id, "url": f"s3://{BUCKET}/{url_prefix}"}


@pytest.mark.parametrize(
    "doc, prefix, name",
    [
        (_named(BATCH, PREFIX), PREFIX, BATCH),
        (_named(BATCH, "site-a/2026-12/"), "site-a/2026-12/", BATCH),
        # A sidecar whose url is another folder, or that has no url, never names that batch's
        # report
        (_named(BATCH, "site-a/"), PREFIX, f"_{SOURCE}_{BATCH}"),
        ({"batchId": BATCH}, PREFIX, f"_{SOURCE}_{BATCH}"),
        (_named(BATCH, ""), "", "_root"),
        (None, PREFIX, f"_{SOURCE}_{BATCH}"),
        (_named(1, PREFIX), PREFIX, f"_{SOURCE}_{BATCH}"),
        # Not a Synapse name: each character a Synapse name does not allow becomes _
        (_named("b:01", f"{SOURCE}/b:01/"), f"{SOURCE}/b:01/", f"_{SOURCE}_b_01"),
    ],
)
def test_a_report_is_named_after_its_batch_only_in_the_folder_it_names(doc, prefix, name):
    assert receipt.batch_name(doc, prefix, BUCKET) == name


def test_a_rejected_sidecar_over_a_batch_names_its_report_after_the_folder(s3):
    # A typo in a re-uploaded sidecar must not replace the registered batch's report
    sidecar, files = good()
    sidecar["sourceId"] = "src-09"
    upload(s3, sidecar, files)

    context = run()

    assert context["rejected"] is True
    assert context["batchId"] == "_src-01_fx-01"
    assert {r["batchId"] for r in written(s3, "receipt.json")["rows"]} == {"_src-01_fx-01"}


def test_a_content_url_that_is_a_sidecar_rejects(s3):
    sidecar, files = good()
    item(sidecar, "docs/README.txt").update(contentUrl="docs/x_sidecar.json")
    upload(s3, sidecar, files)

    assert_rejected(s3, run(), "`contentUrl` `docs/x_sidecar.json` is a sidecar")
    assert "docs/x_sidecar.json" not in rows(s3)


def test_a_content_url_that_cannot_be_a_synapse_name_rejects(s3):
    sidecar, files = good()
    item(sidecar, "docs/README.txt").update(contentUrl="docs/read:me.txt")
    upload(s3, sidecar, files)

    assert_rejected(s3, run(), "`contentUrl` `docs/read:me.txt` cannot name a Synapse file")


def test_every_issue_is_reported_at_once(s3, caplog):
    caplog.set_level("INFO")
    sidecar, files = good()
    sidecar.update(
        conformsTo=[make_fixtures.RDDC + "0.2.0"],
        interaction="withdraw",
        noticeRef="notice-0001",
        sourceId="src-09",
        url=f"s3://{BUCKET}/{PREFIX}".rstrip("/"),
    )
    del sidecar["contributorContact"]
    upload(s3, sidecar, files)
    s3.put(BUCKET, f"{PREFIX}sub/other_sidecar.json", b"{}")

    context = run()

    assert_rejected(
        s3,
        context,
        "unsupported sidecar version 0.2.0",
        "`interaction` `withdraw`",
        "`sourceId` `src-09`",
        "`url`",
        "another sidecar is in this folder or below it: `sub/other_sidecar.json`",
        'schema.invalid at `/`: "contributorContact" is a required property',
    )
    # The first 5 issues go on the log line
    issues = written(s3, "receipt.json")["issues"]
    (line,) = [json.loads(m) for m in caplog.messages if '"batch_prepared"' in m]
    assert (line["issues"], line["issueText"]) == (len(issues), issues[:5])


def test_schema_errors_reject(s3):
    sidecar, files = good()
    del sidecar["contributorContact"]
    item(sidecar, VISITS)["modality"] = "tabular"
    upload(s3, sidecar, files)

    context = run()

    assert_rejected(
        s3,
        context,
        'schema.invalid at `/`: "contributorContact" is a required property',
        # The error names the item and what is wrong with it
        "schema.invalid at `/distribution/2`: Additional properties are not allowed ('modality' was",
    )


@pytest.mark.parametrize("additional_type", ["rddc:DataFile", "rddc:Nothing", None])
def test_an_item_of_no_concrete_class_is_a_schema_error(s3, additional_type):
    sidecar, files = good()
    item(sidecar, VISITS)["additionalType"] = additional_type
    upload(s3, sidecar, files)

    context = run()

    assert_rejected(
        s3,
        context,
        "schema.unknown_class at `/distribution/2/additionalType`: additionalType is ",
    )


def test_model_rules(s3):
    sidecar, files = good()
    readme = item(sidecar, "docs/README.txt")
    sidecar["distribution"].append(
        {**readme, "@id": "urn:uuid:00000000-0000-4000-8000-000000000001"}
    )
    readme["@id"] = item(sidecar, VISITS)["@id"]
    sidecar["distribution"][0]["hasPart"].append(
        {"@id": "urn:uuid:00000000-0000-4000-8000-0000000000ff"}
    )
    upload(s3, sidecar, files)

    assert_rejected(
        s3,
        run(),
        "identity.duplicate_id at `/distribution/",
        "identity.duplicate_content_url at `/distribution/",
        "references.unknown_node at `/distribution/0/hasPart/",
    )


def test_a_batch_whose_direct_identifiers_were_not_removed_is_rejected(s3):
    sidecar, files = good()
    sidecar["sensitivity"].update(directIdentifiersRemoved=False, synthetic=False)
    upload(s3, sidecar, files)

    assert_rejected(s3, run(), "sensitivity.attestation at `/sensitivity")


def test_schema_and_rule_errors_are_capped(s3):
    sidecar, files = good()
    sidecar["distribution"] += [
        make_fixtures.file_item(
            BATCH, f"data/{i}.csv", b"x\n", "rddc:TabularFile", "text/csv", modality="x"
        )
        for i in range(60)
    ]
    upload(s3, sidecar, files)

    run()

    issues = written(s3, "receipt.json")["issues"]
    assert len(issues) == 51
    assert issues[-1] == "and 10 more errors"


def test_per_file_findings(s3):
    batch = good()
    sidecar, files = batch
    labs = make_fixtures.put_file(
        batch, "registry/labs.csv", b"a\n", "rddc:TabularFile", "text/csv"
    )
    del files["registry/labs.csv"]
    files["notes/extra.txt"] = b"not in the sidecar\n"
    item(sidecar, VISITS)["contentSize"] = f"{len(files[VISITS]) + 1} B"
    del item(sidecar, "docs/README.txt")["md5"]
    upper = make_fixtures.put_file(
        batch, "docs/upper.txt", b"u\n", "rddc:DocumentationFile", "text/plain"
    )
    upper["md5"] = upper["md5"].upper()
    kb = make_fixtures.put_file(
        batch, "docs/kb.txt", b"k\n", "rddc:DocumentationFile", "text/plain"
    )
    kb["contentSize"] = "1 KB"
    upload(s3, sidecar, files)

    context = run()

    found = {p: (r["status"], r["message"]) for p, r in rows(s3).items() if p != "_sidecar.json"}
    assert found == {
        "fhir/Patient.ndjson": ("ERROR", prepare.REJECTED),
        "registry/labs.csv": ("MISSING", "not in S3"),
        "notes/extra.txt": ("UNEXPECTED", "not in the sidecar"),
        VISITS: (
            "SIZE_MISMATCH",
            f"S3 has {len(files[VISITS])} bytes, the sidecar {len(files[VISITS]) + 1}",
        ),
        "docs/README.txt": ("CHECKSUM_MISSING", "`md5` is missing"),
        "docs/upper.txt": ("CHECKSUM_MISSING", f"`md5` `{upper['md5']}` is not 32 lowercase hex"),
        "docs/kb.txt": ("SIZE_MISMATCH", "`contentSize` `1 KB` is not `<n> B`"),
    }
    assert rows(s3)["registry/labs.csv"]["expectedMd5"] == labs["md5"]
    assert rows(s3)[VISITS]["observedSize"] == len(files[VISITS])
    assert rows(s3)[VISITS]["expectedSize"] == len(files[VISITS]) + 1
    # The md5 and contentSize findings are also schema errors, which reject the batch
    assert context["rejected"] is True
    assert written(s3, "items.json") == []
    assert context["itemCount"] == 0
    assert rows(s3)["_sidecar.json"]["status"] == "ERROR"


def test_only_the_latest_version_of_each_object_counts(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(BUCKET, f"{PREFIX}{VISITS}", b"a newer, longer version\n")  # overwritten
    s3.delete(BUCKET, f"{PREFIX}docs/README.txt")  # behind a delete marker
    s3.put(BUCKET, f"{PREFIX}empty/", b"")  # a folder marker

    run()

    found = rows(s3)
    assert "empty/" not in found
    assert found["docs/README.txt"]["status"] == "MISSING"
    assert found[VISITS]["status"] == "SIZE_MISMATCH"
    assert found[VISITS]["s3VersionId"] == s3.objects[(BUCKET, f"{PREFIX}{VISITS}")]["version"]


def test_an_object_put_before_its_bucket_was_versioned_has_no_version_id(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.objects[(BUCKET, f"{PREFIX}{VISITS}")]["version"] = "null"  # as S3 lists it

    run()

    assert rows(s3)[VISITS]["s3VersionId"] is None


@pytest.mark.parametrize(
    "other, issue",
    [
        (f"{PREFIX}other_sidecar.json", "another sidecar is in this folder or below it: "),
        (f"{PREFIX}sub/deeper/_sidecar.json", "another sidecar is in this folder or below it: "),
    ],
)
def test_another_sidecar_in_the_folder_or_below_it_rejects(s3, other, issue):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(BUCKET, other, b"{}")

    context = run()

    relative = other[len(PREFIX) :]
    assert_rejected(s3, context, f"{issue}`{relative}`")
    assert rows(s3)[relative]["status"] == "UNEXPECTED"
    assert rows(s3)[relative]["message"] == "another sidecar"


def _lock_lines(caplog):
    """{event: line} of Prepare's batch_busy and lock_taken_over lines."""
    lines = [json.loads(m) for m in caplog.messages if m.startswith("{")]
    return {
        line["event"]: line for line in lines if line["event"] in ("batch_busy", "lock_taken_over")
    }


def test_lock_held_by_a_running_execution_is_busy_and_nothing_else_is_done(
    s3, executions, caplog, run_api
):
    caplog.set_level("INFO")
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": OTHER}).encode())
    executions[OTHER] = "RUNNING"

    context = run()

    assert context["busy"] is True
    assert lock_holder(s3) == OTHER
    assert not [k for b, k in s3.objects if b == RESULTS and k.startswith("runs/")]
    assert s3.listed == []
    # The line names the lock's holder by its run ID
    assert _lock_lines(caplog)["batch_busy"]["holder"] == "run-0"
    # Synapse's last word on the run, which Cleanup then completes FAILED
    [_, (_, status)] = run_api.statuses
    assert status["message"] == "not run: another run of this batch folder is running"


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED", None])
def test_lock_of_an_execution_that_is_not_running_is_taken_over(s3, executions, status, caplog):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": OTHER}).encode())
    if status:  # else: DescribeExecution finds no such execution
        executions[OTHER] = status

    context = run()

    assert context["busy"] is False
    assert context["rejected"] is False
    assert lock_holder(s3) == ARN
    line = _lock_lines(caplog)["lock_taken_over"]
    assert (line["runId"], line["holder"]) == ("run-1", "run-0")


def test_lock_this_execution_holds_is_kept(s3, caplog):
    # A retried invocation of the same execution
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": ARN}).encode())
    assert run()["busy"] is False
    assert lock_holder(s3) == ARN
    assert _lock_lines(caplog) == {}


def test_lock_released_between_a_failed_write_and_its_read_is_taken(s3, monkeypatch):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": OTHER}).encode())
    get_object = s3.get_object

    def released_first(Bucket, Key, **kwargs):
        if Key == LOCK and (RESULTS, LOCK) in s3.objects:
            s3.delete(RESULTS, LOCK)
            raise client_error("NoSuchKey", "GetObject")
        return get_object(Bucket=Bucket, Key=Key, **kwargs)

    monkeypatch.setattr(s3, "get_object", released_first)

    assert run()["busy"] is False
    assert lock_holder(s3) == ARN


def test_a_write_of_the_lock_that_races_its_delete_is_tried_again(s3, monkeypatch):
    sidecar, files = good()
    upload(s3, sidecar, files)
    put_object, conflicts = s3.put_object, []

    def conflicting_once(**kwargs):
        if kwargs["Key"] == LOCK and not conflicts:
            conflicts.append(kwargs["Key"])
            raise client_error("ConditionalRequestConflict", "PutObject")
        return put_object(**kwargs)

    monkeypatch.setattr(s3, "put_object", conflicting_once)

    assert run()["busy"] is False
    assert lock_holder(s3) == ARN and conflicts == [LOCK]


def test_lock_taken_over_by_another_run_first_is_busy(s3, monkeypatch):
    sidecar, files = good()
    upload(s3, sidecar, files)
    stale = OTHER.replace("run-0", "run-stale")
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": stale}).encode())

    class RacingStepFunctions:
        def describe_execution(self, executionArn):
            if executionArn == stale:
                # Another run takes the stale lock over between this run's read and its write
                s3.put(RESULTS, LOCK, json.dumps({"executionArn": OTHER}).encode())
                return {"status": "FAILED"}
            return {"status": "RUNNING"}

    monkeypatch.setattr(prepare, "sfn", RacingStepFunctions())

    assert run()["busy"] is True
    assert lock_holder(s3) == OTHER


FIXTURES = {
    name: (batch, outcome)
    for name, batch, _, outcome, _ in make_fixtures.fixtures(
        BUCKET, SOURCE, CONTRIBUTOR, BATCH, receipt.SUPPORTED_VERSION
    )
}
SCHEMA_FINDINGS = {"files-md5-missing", "files-md5-malformed", "files-content-size-unparseable"}


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_fixture_batches_get_the_outcomes_expected_md_names(s3, name):
    (sidecar, files), outcome = FIXTURES[name]
    # As contribute.py uploads it: to the folder its sidecar's url names
    if isinstance(sidecar, dict):
        prefix = sidecar["url"].removeprefix(f"s3://{BUCKET}/")
    else:  # no url to read: tests only, per EXPECTED.md
        prefix = f"{SOURCE}/{BATCH}-{name}/"
    body = sidecar.encode() if isinstance(sidecar, str) else sidecar
    if name == "reject-sidecar-changed":
        # Submitted after `good`'s sidecar, as a new version of it, was accepted
        register(upload(s3, good()[0], {}))

    context = run(upload(s3, body, files, prefix=prefix))

    rejected = name.startswith("reject-") or name in SCHEMA_FINDINGS
    assert context["rejected"] is rejected
    assert context["batchId"] == make_fixtures.report_batch_id(sidecar, rejected, BUCKET)
    receipt_rows = written(s3, "receipt.json")["rows"]
    assert finalize.outcome(receipt_rows, rejected=rejected, failed=False) == outcome


# The RDDC team's own fixture batches (the pinned rddc-sidecar's fixtures/), each drafted by its
# generator as a contributor would: generate, then optionally confirm, then upload
RDDC_BUCKET = "rddc-deposit-ta2"
RDDC_PROJECTS = {
    RDDC_BUCKET: {"contributorId": "ta2-site-a", "notify": {}, "dataManagerId": "1234567"}
}


def generated(tmp_path, batch, confirm=False, batch_id=None):
    """(sidecar, {relative path: content}) as rddc-sidecar's generator drafts the batch."""
    fixtures = rddc_sidecar.source() / "fixtures"
    folder = tmp_path / batch
    shutil.copytree(fixtures / batch, folder)
    generate = subprocess.run(
        [
            str(receipt.VALIDATOR), "generate", str(folder),
            "--source", str(fixtures / "rddc_source.json"),
            "--batch-id", batch_id or f"b-{batch}",
            "--synthetic", "--attest-direct-identifiers-removed",
            "--sidecar-id", "urn:uuid:6f1c4b52-8f0e-4d0a-9b3e-2a7c5d9e1f40",
            "--created-at", "2026-12-10T00:00:00Z",
            "--quiet",
        ],
        capture_output=True,
        text=True,
    )  # fmt: skip
    # 1: the draft has errors, which only confirming clears
    assert generate.returncode in (0, 1), generate.stderr
    if confirm:
        subprocess.run(
            [str(receipt.VALIDATOR), "confirm", str(folder / "_sidecar.json"), "--all-inferred"],
            check=True,
            capture_output=True,
        )
    files = {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and not p.name.startswith("_sidecar.json")
    }
    return json.loads((folder / "_sidecar.json").read_text()), files


def run_generated(s3, sidecar, files):
    world = _World.current
    if RDDC_BUCKET not in world.tasks:
        set_up(world, RDDC_BUCKET, "RAPID TA2", "1234567", "src-ta2-01", 11)
    prefix = sidecar["url"].removeprefix(f"s3://{RDDC_BUCKET}/")
    submission = upload(s3, sidecar, files, prefix=prefix, bucket=RDDC_BUCKET)
    context = run(submission, bucket=RDDC_BUCKET, projects=RDDC_PROJECTS)
    return context, {r["relativePath"]: r for r in written(s3, "receipt.json")["rows"]}


def test_a_generated_omop_batch_qualifies_with_each_tables_metadata(s3, tmp_path):
    context, found = run_generated(s3, *generated(tmp_path, "omop54"))

    assert context["rejected"] is False
    assert context["itemCount"] == 14
    person = found["person.csv"]
    assert person["status"] is None
    assert person["annotations"]["rddcClass"] == "OmopTableFile"
    assert person["annotations"]["modality"] == "clinical_omop"
    assert person["annotations"]["cdmTable"] == "person"
    assert person["annotations"]["fileSetId"] == "omop_cdm_instance"


def test_a_generated_fhir_bulk_export_qualifies_with_each_resources_metadata(s3, tmp_path):
    context, found = run_generated(s3, *generated(tmp_path, "synthea_bulk"))

    assert context["rejected"] is False
    patients = [r for r in found.values() if r["annotations"].get("resourceType") == "Patient"]
    assert len(patients) == 1
    assert patients[0]["annotations"]["modality"] == "clinical_fhir"


def test_a_generated_batch_with_unconfirmed_inferences_is_rejected(s3, tmp_path):
    context, _ = run_generated(s3, *generated(tmp_path / "draft", "synthea_mixed"))
    assert_rejected(s3, context, "confirmation.unconfirmed_inferred at `/distribution/")


def test_a_generated_batch_with_unconfirmed_inferences_qualifies_once_confirmed(s3, tmp_path):
    context, _ = run_generated(s3, *generated(tmp_path / "draft", "synthea_mixed"))
    assert context["rejected"] is True

    # The confirmed batch, under a new batchId
    confirmed = generated(tmp_path / "confirmed", "synthea_mixed", True, "b-synthea_mixed-2")
    context, found = run_generated(s3, *confirmed)
    assert context["rejected"] is False
    notes = [r for p, r in found.items() if p.startswith("notes/")]
    assert notes and all(r["annotations"]["containsFreeText"] is True for r in notes)


def test_a_generated_tabular_batch_with_no_subjects_is_rejected(s3, tmp_path):
    context, _ = run_generated(s3, *generated(tmp_path, "tabular_join", confirm=True))

    assert_rejected(s3, context, "subjects.empty_table at `/subjects`")
