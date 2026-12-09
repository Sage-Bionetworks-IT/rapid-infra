import copy
import hashlib
import io
import itertools
import json
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import finalize
import indexer
import prepare
import receipt
import telemetry
from src.config_schema import check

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

SECRET_A = "arn:aws:secretsmanager:us-east-1:111111111111:secret:pipeline/synapse-pat/1234567"
SOURCES = {
    BUCKET: {
        "project_name": "RAPID A",
        "source_id": SOURCE,
        "contributor_id": CONTRIBUTOR,
        "service_account_id": "1234567",
        "pat_secret_arn": SECRET_A,
    },
    "provider-b": {
        "project_name": "RAPID B",
        "source_id": "src-02",
        "contributor_id": "org-02",
        "service_account_id": "7654321",
        "pat_secret_arn": SECRET_A.replace("1234567", "7654321"),
        "files_assignee_id": "3629182",
        "metadata_schema": "org.example-intake.files-0.1.0",
        "report_schema": "org.example-intake.report-0.1.0",
        "notify": {"contributors": ["7000001"], "failure": ["3412395"], "success": []},
    },
}


def _error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class UnreadableBody:
    closed = False

    def read(self, *args):
        raise AssertionError("the body was read")

    def close(self):
        self.closed = True


class FakeS3:
    """Versioned S3 objects with conditional writes; noncurrent versions are listed, not read."""

    def __init__(self):
        self.objects = (
            {}
        )  # (bucket, key) → the current version: {"body", "size", "etag", "version"}
        self.noncurrent = []  # (bucket, key, size, version), including keys behind a delete marker
        self.listed = []  # (operation, prefix)
        self._versions = itertools.count(1)

    def put(self, bucket, key, body):
        old = self.objects.get((bucket, key))
        if old:
            self.noncurrent.append((bucket, key, old["size"], old["version"]))
        self.objects[(bucket, key)] = {
            "body": body,
            "size": len(body),
            "etag": f'"{hashlib.md5(body).hexdigest()}"',
            "version": f"v{next(self._versions)}",
        }

    def delete(self, bucket, key):
        old = self.objects.pop((bucket, key))
        self.noncurrent.append((bucket, key, old["size"], old["version"]))

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None, ContentType=None):
        current = self.objects.get((Bucket, Key))
        if IfNoneMatch == "*" and current:
            raise _error("PreconditionFailed", "PutObject")
        if IfMatch is not None and current is None:
            raise _error("NoSuchKey", "PutObject")
        if IfMatch is not None and current["etag"] != IfMatch:
            raise _error("PreconditionFailed", "PutObject")
        self.put(Bucket, Key, Body if isinstance(Body, bytes) else Body.encode())

    def get_object(self, Bucket, Key):
        current = self.objects.get((Bucket, Key))
        if current is None:
            raise _error("NoSuchKey", "GetObject")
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
                return [getattr(s3, f"_{operation}")(**kwargs)]

        return Paginator()

    def _list_object_versions(self, Bucket, Prefix):
        versions = [
            {"Key": k, "VersionId": o["version"], "IsLatest": True, "Size": o["size"]}
            for (b, k), o in self.objects.items()
            if b == Bucket and k.startswith(Prefix)
        ]
        versions += [
            {"Key": k, "VersionId": version, "IsLatest": False, "Size": size}
            for b, k, size, version in self.noncurrent
            if b == Bucket and k.startswith(Prefix)
        ]
        return {"Versions": sorted(versions, key=lambda v: v["Key"])}

    def _list_objects_v2(self, Bucket, Prefix, Delimiter):
        return {
            "Contents": [
                {"Key": k}
                for b, k in sorted(self.objects)
                if b == Bucket and k.startswith(Prefix) and Delimiter not in k[len(Prefix) :]
            ]
        }


@pytest.fixture(autouse=True)
def executions(monkeypatch):
    """Execution ARN → status, for DescribeExecution; an ARN not in it does not exist."""
    statuses = {}

    class FakeStepFunctions:
        def describe_execution(self, executionArn):
            if executionArn not in statuses:
                raise _error("ExecutionDoesNotExist", "DescribeExecution")
            return {"status": statuses[executionArn]}

    monkeypatch.setattr(prepare, "sfn", FakeStepFunctions())
    return statuses


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(prepare, "s3", fake)
    return fake


def good(batch_id=BATCH, bucket=BUCKET):
    """make_fixtures' valid batch: (sidecar, {relative path: content})."""
    return make_fixtures.good(bucket, SOURCE, CONTRIBUTOR, batch_id, receipt.SUPPORTED_VERSION)


def item(sidecar, path):
    return make_fixtures.item((sidecar, None), path)


def upload(s3, sidecar, files, prefix=PREFIX, name="_sidecar.json", bucket=BUCKET):
    """Upload the files, then the sidecar (a dict, or its bytes); returns the sidecar's key."""
    for path, content in files.items():
        s3.put(bucket, prefix + path, content)
    s3.put(
        bucket,
        prefix + name,
        sidecar if isinstance(sidecar, bytes) else json.dumps(sidecar).encode(),
    )
    return prefix + name


def run(key=KEY, bucket=BUCKET, execution_arn=ARN):
    event = {
        "detail": {"bucket": {"name": bucket}, "object": {"key": key}, "request-id": "req-1"},
        "runId": "run-1",
        "executionArn": execution_arn,
        "startTime": STARTED,
        "sources": copy.deepcopy(SOURCES),
    }
    return prepare.handler(event, None)


def written(s3, name):
    return json.loads(s3.objects[(RESULTS, f"runs/run-1/{name}")]["body"])


def rows(s3):
    return {r["relativePath"]: r for r in written(s3, "receipt.json")["rows"]}


def lock_holder(s3):
    return json.loads(s3.objects[(RESULTS, LOCK)]["body"])["executionArn"]


def test_good_batch(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)

    context = run()

    assert context == {
        "runId": "run-1",
        "executionArn": ARN,
        "startTime": STARTED,
        "bucket": BUCKET,
        "prefix": PREFIX,
        "sidecarKey": KEY,
        "sidecarVersionId": s3.objects[(BUCKET, KEY)]["version"],
        "sidecarRequestId": "req-1",
        "sourceId": SOURCE,
        "contributorId": CONTRIBUTOR,
        "batchId": BATCH,
        # The report's name if another folder has the batchId
        "folderBatchId": f"_{SOURCE}_{BATCH}",
        "sidecarId": sidecar["@id"],
        "sidecarVersion": "0.1.0",
        "projectName": "RAPID A",
        "runAsPrincipalId": "1234567",
        "patSecretArn": SECRET_A,
        "filesAssigneeId": None,
        "metadataSchema": None,
        "reportSchema": None,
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
            # Their values: test_each_class_gets_its_annotations and the tests below it
            "annotations": found[path]["annotations"],
        }
        for path in sorted(files)
    ]
    saved = written(s3, "receipt.json")
    assert saved["runContext"] == context
    assert saved["rddcModelSha"] == prepare.RDDC_MODEL_SHA
    assert saved["issues"] == []
    # Not in the rows: Finalize adds it for a warning of its own
    assert saved["sidecarRow"] == receipt.row(
        batchId=BATCH,
        relativePath="_sidecar.json",
        observedSize=len(json.dumps(sidecar).encode()),
        s3VersionId=s3.objects[(BUCKET, KEY)]["version"],
    )
    # Every file qualifies; the Map sets REGISTERED or ERROR. No sidecar row without issues.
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


def test_the_run_context_and_rows_follow_their_schemas(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    check("RunContext", run())
    for row in written(s3, "receipt.json")["rows"]:
        check("ReportRow", row)


def test_the_run_is_its_own_trace_rooted_at_prepare(s3, monkeypatch):
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "tracer", provider.get_tracer("test"))
    sidecar, files = good()
    upload(s3, sidecar, files)

    context = run()

    (span,) = [s for s in exporter.get_finished_spans() if s.name == "prepare"]
    assert span.parent is None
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
        # The batch's
        "directIdentifiersRemoved": True,
        "synthetic": True,
        "containsDates": True,
        "containsSubStateGeography": False,
        "containsFreeText": False,
        "containsBiometricIdentifiers": False,
    }
    assert rows(s3)[PATIENTS]["annotations"] == patients["annotations"]
    assert rows(s3)[PATIENTS]["missingMetadata"] == []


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
        # but its file handle's, free text and subject IDs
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
        # What the class fixes, whatever the file and the batch say
        ("rddc:BamFile", None, {"containsDates": True}, "containsDates", False),
        ("rddc:ClinicalDocumentFile", None, {"containsFreeText": False}, "containsFreeText", True),
        (
            "rddc:FacialImagingFile",
            None,
            {"containsBiometricIdentifiers": False},
            "containsBiometricIdentifiers",
            True,
        ),
        # Else the file's, else the batch's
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
        # The batch's comes before the class default
        ("rddc:DocumentationFile", None, {"containsDates": True}, "containsDates", True),
        ("rddc:DocumentationFile", None, {}, "containsDates", False),
        # Nothing sets it: the value that claims less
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


def test_a_file_in_two_sets_gets_lists_and_globs_are_not_membership():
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
            {"@id": "c", "@type": "cr:FileSet", "includes": ["*.ndjson"]},
        ],
    }
    item_ = {"@id": "f", "additionalType": "rddc:FhirNdjsonFile", "resourceType": "Patient"}
    _, annotations = receipt.file_metadata(item_, doc, receipt.file_sets(doc))
    assert annotations["fileSetId"] == ["a", "b"]
    assert annotations["conformsTo"] == [
        "http://hl7.org/fhir/R4",
        "http://hl7.org/fhir/us/core/STU6.1",
    ]


@pytest.mark.parametrize(
    "fields, batch, key, value",
    [
        ({"recordCount": "30"}, {}, "recordCount", None),
        ({"compression": ["gzip"]}, {}, "compression", None),
        ({"recordCount": True}, {}, "recordCount", None),
        # A flag goes on to the next source: the batch's, else the value that claims less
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
            # One given twice is a list
            {"propertyID": "ext:ta2_fdna:site", "value": "x"},
            {"propertyID": "ext:ta2_fdna:site", "value": "y"},
            {"propertyID": "ext:ta2_fdna:visit.day", "value": "3"},
            # Not of the schema's form, or not a string: a schema error, not used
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
    assert "schema: $.distribution[2].recordCount: " in found["_sidecar.json"]["message"]
    assert "recordCount" not in found[VISITS]["annotations"]
    assert written(s3, "items.json") == []


def test_settings_are_the_events_buckets(s3):
    sidecar, files = good(bucket="provider-b")
    upload(s3, sidecar, files, bucket="provider-b")
    context = run(bucket="provider-b")
    assert context["projectName"] == "RAPID B"
    assert context["patSecretArn"] == SOURCES["provider-b"]["pat_secret_arn"]
    # The assignee of the batch's files task
    assert context["filesAssigneeId"] == "3629182"
    # The schemas each file's annotations and each report row must follow
    assert context["metadataSchema"] == "org.example-intake.files-0.1.0"
    assert context["reportSchema"] == "org.example-intake.report-0.1.0"
    assert context["notify"] == SOURCES["provider-b"]["notify"]
    # provider-b's source is src-02: the sidecar is for src-01
    assert context["sourceId"] == "src-02"
    assert context["rejected"] is True


def test_project_comes_from_config_not_sidecar(s3):
    sidecar, files = good()
    upload(s3, {**sidecar, "synapse_project_name": "Someone else's project"}, files)
    assert run()["projectName"] == "RAPID A"


def test_url_encoded_key_falls_back_to_decoded(s3):
    upload(s3, b"{}", {}, prefix=f"{SOURCE}/my batch/")
    context = run(key=f"{SOURCE}/my+batch/_sidecar.json")
    assert context["prefix"] == f"{SOURCE}/my batch/"
    assert context["sidecarKey"] == f"{SOURCE}/my batch/_sidecar.json"


@pytest.mark.parametrize(
    "key, bucket, message",
    [(KEY, "unknown", "no Synapse project"), (f"{PREFIX}other.json", BUCKET, "not a")],
)
def test_events_for_no_configured_sidecar_raise(s3, key, bucket, message):
    with pytest.raises(prepare.InvalidSidecarError, match=message):
        run(key=key, bucket=bucket)


def assert_rejected(s3, context, *messages):
    """Rejected: the sidecar row names every issue, and no file is registered."""
    assert context["rejected"] is True
    assert context["itemCount"] == 0
    assert written(s3, "items.json") == []
    issues = written(s3, "receipt.json")["issues"]
    for message in messages:
        assert any(message in issue for issue in issues), (message, issues)
    sidecar_row = rows(s3)[context["sidecarKey"][len(context["prefix"]) :]]
    assert sidecar_row["status"] == "ERROR"
    assert sidecar_row["message"] == "; ".join(issues)
    assert written(s3, "receipt.json")["sidecarRow"] == sidecar_row


@pytest.mark.parametrize("body", [b"not json", b"\xff\xfe", b"[1, 2]"])
def test_unreadable_sidecar_is_rejected(s3, body):
    _, files = good()
    upload(s3, body, files)

    context = run()

    assert_rejected(s3, context, "not")
    # Nothing to compare them with: each file would qualify, so it is not registered
    assert {p: r["status"] for p, r in rows(s3).items() if p in files} == dict.fromkeys(
        files, "ERROR"
    )
    assert rows(s3)[VISITS]["message"] == prepare.REJECTED
    assert context["batchId"] == f"_{SOURCE}_{BATCH}"  # the folder's


def test_root_level_sidecar_is_rejected_and_the_bucket_is_not_listed(s3):
    sidecar, files = good()
    s3.put(BUCKET, "README.txt", b"not part of any batch")
    key = upload(s3, sidecar, files, prefix="", name="x_sidecar.json")

    context = run(key=key)

    assert_rejected(
        s3, context, "the sidecar is at the bucket's root `s3://provider-a/`: a batch is", "`url`"
    )
    assert context["prefix"] == ""
    assert context["batchId"] == "_root"  # not the sidecar's
    assert s3.listed == []
    assert list(rows(s3)) == ["x_sidecar.json"]
    assert json.loads(s3.objects[(RESULTS, f"locks/{BUCKET}/lock.json")]["body"])


def test_root_level_unreadable_sidecar_is_named_root(s3):
    context = run(key=upload(s3, b"not json", {}, prefix="", name="x_sidecar.json"))
    assert context["rejected"] is True
    assert context["batchId"] == "_root"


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
            {"url": f"s3://{BUCKET}/{SOURCE}/fx-02/"},
            f"`url` `s3://{BUCKET}/{SOURCE}/fx-02/` is not the sidecar's folder "
            f"`s3://{BUCKET}/{PREFIX}`",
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
    upload(s3, {**sidecar, **changes}, files)

    context = run()

    assert_rejected(s3, context, message)
    assert {rows(s3)[p]["status"] for p in files} == {"ERROR"}


def test_a_nested_folder_of_the_contributors_choosing_is_a_batch(s3):
    sidecar, files = good()
    prefix = "site-a/2026-12/"
    upload(s3, {**sidecar, "url": f"s3://{BUCKET}/{prefix}"}, files, prefix=prefix)

    context = run(key=f"{prefix}_sidecar.json")

    assert context["rejected"] is False
    assert (context["prefix"], context["batchId"]) == (prefix, BATCH)
    assert {i["key"] for i in written(s3, "items.json")} == {prefix + p for p in files}


def test_a_folder_segment_that_cannot_name_a_synapse_folder_rejects(s3):
    sidecar, files = good()
    prefix = "site:a/2026-12/"
    upload(s3, {**sidecar, "url": f"s3://{BUCKET}/{prefix}"}, files, prefix=prefix)

    context = run(key=f"{prefix}_sidecar.json")

    assert_rejected(
        s3, context, f"the folder `s3://{BUCKET}/{prefix}` has `site:a`, which cannot name a"
    )
    assert len(written(s3, "receipt.json")["issues"]) == 1


def _named(batch_id, url_prefix):
    return {"batchId": batch_id, "url": f"s3://{BUCKET}/{url_prefix}"}


@pytest.mark.parametrize(
    "doc, prefix, name",
    [
        (_named(BATCH, PREFIX), PREFIX, BATCH),
        (_named(BATCH, "site-a/2026-12/"), "site-a/2026-12/", BATCH),
        # A sidecar whose url is another folder, or none: never that batch's report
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
        url=f"s3://{BUCKET}/elsewhere/",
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
        "schema: $: 'contributorContact' is a required property",
    )
    # The first 5 on the log line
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
        "schema: $: 'contributorContact' is a required property",
        # Each file is checked against its own class, so the error says which and what
        "schema: $.distribution[2]: Additional properties are not allowed ('modality' was",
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
        f"schema: $.distribution[2]: `additionalType` `{additional_type}` is not an RDDC file or "
        "file set class",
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
        f"`@id` `{readme['@id']}` is used 2 times",
        "`contentUrl` `docs/README.txt` is listed 2 times",
        "file set `fhir_bulk_export` has part `urn:uuid:00000000-0000-4000-8000-0000000000ff`, "
        "which is not a file in `distribution`",
    )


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


def test_an_unversioned_buckets_objects_have_no_version_id(s3):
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
        (f"{SOURCE}/x_sidecar.json", "a sidecar is above this folder: "),
    ],
)
def test_another_sidecar_in_above_or_below_the_folder_rejects(s3, other, issue):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(BUCKET, other, b"{}")

    context = run()

    if other.startswith(PREFIX):
        relative = other[len(PREFIX) :]
        assert_rejected(s3, context, f"{issue}`{relative}`")
        assert rows(s3)[relative]["status"] == "UNEXPECTED"
        assert rows(s3)[relative]["message"] == "another sidecar"
    else:
        assert_rejected(s3, context, f"{issue}`{other}`")


def test_a_root_level_sidecar_is_not_above_any_batch(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(BUCKET, "x_sidecar.json", b"{}")
    assert run()["rejected"] is False


def test_a_sidecar_in_a_sibling_folder_is_not_above(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(BUCKET, f"{SOURCE}/fx-02/_sidecar.json", b"{}")
    s3.put(BUCKET, f"{SOURCE}/fx-011/_sidecar.json", b"{}")
    assert run()["rejected"] is False


def _lock_lines(caplog):
    """{event: line} of Prepare's batch_busy and lock_taken_over lines."""
    lines = [json.loads(m) for m in caplog.messages if m.startswith("{")]
    return {
        line["event"]: line for line in lines if line["event"] in ("batch_busy", "lock_taken_over")
    }


def test_lock_held_by_a_running_execution_is_busy_and_nothing_else_is_done(s3, executions, caplog):
    caplog.set_level("INFO")
    sidecar, files = good()
    upload(s3, sidecar, files)
    body = UnreadableBody()
    s3.objects[(BUCKET, KEY)]["body"] = body
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": OTHER}).encode())
    executions[OTHER] = "RUNNING"

    context = run()

    assert context["busy"] is True
    assert body.closed
    assert lock_holder(s3) == OTHER
    assert not [k for b, k in s3.objects if b == RESULTS and k.startswith("runs/")]
    assert s3.listed == []
    # The run that holds it, by its run ID
    assert _lock_lines(caplog)["batch_busy"]["holder"] == "run-0"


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


def test_the_class_table_is_from_the_pinned_commit():
    classes = json.loads((Path(prepare.__file__).parent / "rddc_classes.json").read_text())
    assert classes["rddcModelSha"] == prepare.RDDC_MODEL_SHA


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
    if isinstance(sidecar, dict) and name != "reject-url":
        prefix = sidecar["url"].removeprefix(f"s3://{BUCKET}/")
    else:  # uploaded by hand, per EXPECTED.md
        prefix = f"{SOURCE}/{BATCH}-{name}/"
    body = sidecar.encode() if isinstance(sidecar, str) else sidecar
    if name == "reject-nested-sidecar":
        # Uploaded after good, whose sidecar is above it
        upload(s3, good()[0], {})

    context = run(key=upload(s3, body, files, prefix=prefix))

    rejected = name.startswith("reject-") or name in SCHEMA_FINDINGS
    # ResolveStorage, not Prepare, rejects a batchId that another folder has
    assert context["rejected"] is (rejected and name != "reject-batch-id-reused")
    receipt_rows = written(s3, "receipt.json")["rows"]
    assert finalize.outcome(receipt_rows, rejected=rejected, failed=False) == outcome
