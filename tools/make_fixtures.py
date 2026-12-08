"""
Write synthetic RDDC sidecar batches for testing the intake pipeline end to end:

    python tools/make_fixtures.py --bucket my-bucket --source-id src-01 \
        --contributor-id org-01 --out ./fixtures [--batch-id fx-01] [--files 10000]

Each directory under --out is one batch: a top-level _sidecar.json whose url is
s3://<bucket>/<source id>/<batch id>/ (nested-folder's is a folder of its own choosing), and its
data files at their contentUrl paths. Upload one
with `python tools/contribute.py --sts-folder syn123 ./fixtures/good`. ./fixtures/EXPECTED.md,
also printed, says what each batch should produce and the order to upload them in.

contribute.py finds the S3 folder in the sidecar's url, so it cannot upload two of them:
reject-invalid-json (nothing to read) and reject-url (its url is not the folder it must land
in). EXPECTED.md gives their `aws s3 cp` commands.

The content is synthetic and fixed, so every run writes the same bytes, md5s and @ids; use a new
--batch-id to upload the batches again as new ones. --out must not hold an earlier run.
--files N also writes `large`, one batch of N tiny files.
"""

import argparse
import hashlib
import json
import uuid
from copy import deepcopy
from pathlib import Path

SIDECAR = "_sidecar.json"
SCHEMA = Path(__file__).resolve().parents[1] / "src" / "lambda_prepare" / "rddc_sidecar.schema.json"
NAMESPACE = uuid.UUID("6f1c4b52-8f0e-4d0a-9b3e-2a7c5d9e1f40")  # fixed, so @ids repeat across runs
CROISSANT = "http://mlcommons.org/croissant/1.1"
RDDC = "https://w3id.org/rddc/sidecar/"
CONTEXT = {
    "@vocab": "https://schema.org/",
    "sc": "https://schema.org/",
    "cr": "http://mlcommons.org/croissant/",
    "dct": "http://purl.org/dc/terms/",
    "rddc": "https://w3id.org/rddc/vocab/",
}
SUBJECTS = [f"S{i:04d}" for i in range(1, 31)]
PATIENTS = "".join(f'{{"resourceType":"Patient","id":"{s}"}}\n' for s in SUBJECTS).encode()
VISITS = b"subject_id,visit_date\nS0001,2026-01-15\nS0002,2026-02-03\nS0003,2026-03-21\n"
README = b"Synthetic RAPID intake test batch. It holds no real data.\n"
REJECTED = "`_sidecar.json` `ERROR`: {}; each file `ERROR` not registered: the sidecar was rejected"
REST = "the rest `REGISTERED` `created`"


def new_batch(bucket, source_id, contributor_id, batch_id, version):
    """A sidecar with no files yet, and its files ({contentUrl: bytes})."""
    sidecar = {
        "@context": CONTEXT,
        "@id": f"urn:uuid:{uuid.uuid5(NAMESPACE, f'{source_id}/{batch_id}')}",
        "@type": "sc:Dataset",
        "conformsTo": [CROISSANT, RDDC + version],
        "name": f"{source_id}/{batch_id}",
        "url": f"s3://{bucket}/{source_id}/{batch_id}/",
        "dateCreated": "2026-12-08T00:00:00Z",
        "wasAttributedTo": {"@type": "sc:SoftwareApplication", "name": "rapid-infra make_fixtures"},
        "contributorId": contributor_id,
        "contributorContact": "data-steward@example.org",
        "sourceId": source_id,
        "batchId": batch_id,
        "interaction": "add",
        "sensitivity": {
            "directIdentifiersRemoved": True,
            "synthetic": True,
            "containsDates": True,
            "containsSubStateGeography": False,
            "containsFreeText": False,
            "containsBiometricIdentifiers": False,
        },
        "subjects": [{"subjectId": s, "idSystem": "contributor"} for s in SUBJECTS],
        "distribution": [],  # last, so write_large can stream items into it
    }
    return sidecar, {}


def file_item(batch_id, path, content, additional_type, encoding_format, **fields):
    md5 = hashlib.md5(content).hexdigest()
    return {
        # New content gets a new @id, as the model asks
        "@id": f"urn:uuid:{uuid.uuid5(NAMESPACE, f'{batch_id}/{path}/{md5}')}",
        "@type": "cr:FileObject",
        "additionalType": additional_type,
        "name": path,
        "contentUrl": path,
        "contentSize": f"{len(content)} B",
        "encodingFormat": encoding_format,
        "md5": md5,
        **fields,
    }


def put_file(batch, path, content, additional_type, encoding_format, **fields):
    """Add a file to the batch, replacing any at the same path. Returns its sidecar item."""
    sidecar, files = batch
    item = file_item(sidecar["batchId"], path, content, additional_type, encoding_format, **fields)
    sidecar["distribution"] = [i for i in sidecar["distribution"] if i.get("contentUrl") != path]
    sidecar["distribution"].append(item)
    files[path] = content
    return item


def good(bucket, source_id, contributor_id, batch_id, version):
    """A valid batch: a FHIR bulk export of 30 Patients, a CSV table and a README."""
    batch = new_batch(bucket, source_id, contributor_id, batch_id, version)
    patients = put_file(
        batch,
        "fhir/Patient.ndjson",
        PATIENTS,
        "rddc:FhirNdjsonFile",
        "application/fhir+ndjson",
        resourceType="Patient",
        recordCount=PATIENTS.count(b"\n"),
    )
    put_file(
        batch,
        "registry/visits.csv",
        VISITS,
        "rddc:TabularFile",
        "text/csv",
        recordCount=VISITS.count(b"\n") - 1,
    )
    put_file(batch, "docs/README.txt", README, "rddc:DocumentationFile", "text/plain")
    batch[0]["distribution"].insert(
        0,
        {
            "@id": "fhir_bulk_export",
            "@type": "cr:FileSet",
            "additionalType": "rddc:FhirBulkExport",
            "name": "FHIR bulk export",
            "conformsTo": ["http://hl7.org/fhir/R4"],
            "exportTime": "2026-12-01T00:00:00Z",
            "hasPart": [{"@id": patients["@id"]}],
        },
    )
    return batch


def item(batch, path):
    return next(i for i in batch[0]["distribution"] if i.get("contentUrl") == path)


def per_file(path, status, schema_error=""):
    """Expected rows for a file finding; one that is also a schema error rejects the batch."""
    if not schema_error:
        return f"`{path}` `{status}`; {REST}"
    return (
        f"`_sidecar.json` `ERROR`: schema: {schema_error}; `{path}` `{status}`; each other "
        "file `ERROR` not registered: the sidecar was rejected"
    )


def fixtures(bucket, source_id, contributor_id, batch_id, version):
    """Every batch as (name, (sidecar or its text, files), upload, outcome, expected rows)."""

    def batch(name, bid=None):
        return good(bucket, source_id, contributor_id, bid or f"{batch_id}-{name}", version)

    def variant(name, **changes):
        b = batch(name)
        b[0].update(changes)
        return b

    first = batch("good", batch_id)
    meta = deepcopy(first)
    item(meta, "registry/visits.csv")["sensitivity"] = {"containsFreeText": True}
    content = deepcopy(meta)
    put_file(
        content, "docs/README.txt", README + b"Revised.\n", "rddc:DocumentationFile", "text/plain"
    )

    invalid = batch("reject-invalid-json")
    no_contact = batch("reject-schema")
    del no_contact[0]["contributorContact"]
    url = batch("reject-url")
    url[0]["url"] = f"s3://{bucket}/{source_id}/{batch_id}-elsewhere/"
    missing = batch("files-missing")
    put_file(
        missing,
        "registry/labs.csv",
        b"subject_id,result\nS0001,7.1\n",
        "rddc:TabularFile",
        "text/csv",
    )
    del missing[1]["registry/labs.csv"]
    unexpected = batch("files-unexpected")
    unexpected[1]["notes/extra.txt"] = b"This file is not in the sidecar.\n"
    size, md5_missing, md5_bad, size_bad = (
        batch(n)
        for n in (
            "files-size-mismatch",
            "files-md5-missing",
            "files-md5-malformed",
            "files-content-size-unparseable",
        )
    )
    item(size, "registry/visits.csv")["contentSize"] = f"{len(VISITS) + 1} B"
    del item(md5_missing, "registry/visits.csv")["md5"]
    visits_md5 = item(md5_bad, "registry/visits.csv")
    visits_md5["md5"] = visits_md5["md5"].upper()
    item(size_bad, "registry/visits.csv")["contentSize"] = "1 KB"

    folder = f"{source_id}/{batch_id}"
    contribute, manual = "contribute.py", "manual (below)"
    ok, findings = "SUCCEEDED", "SUCCEEDED_WITH_FINDINGS"
    return [
        (
            "good",
            first,
            contribute + ", first",
            ok,
            "every file `REGISTERED` `created` (`unchanged` on a repeat)",
        ),
        (
            "good-metadata-changed",
            meta,
            contribute + ", after `good`",
            ok,
            "`registry/visits.csv` `REGISTERED` `annotations updated` (`containsFreeText` true); "
            "the rest `unchanged`",
        ),
        (
            "good-content-changed",
            content,
            contribute + ", after `good-metadata-changed`",
            ok,
            "`docs/README.txt` `REGISTERED` `new version` (new md5, size and `@id`); "
            "the rest `unchanged`",
        ),
        (
            "reject-invalid-json",
            (json.dumps(invalid[0], indent=2)[:-2], {}),
            manual,
            findings,
            "`_sidecar.json` `ERROR`: not valid JSON",
        ),
        (
            "reject-version",
            variant("reject-version", conformsTo=[CROISSANT, RDDC + "0.2.0"]),
            contribute,
            findings,
            REJECTED.format("unsupported sidecar version 0.2.0"),
        ),
        (
            "reject-interaction",
            # noticeRef is what the schema requires of a withdraw, so only interaction fails
            variant("reject-interaction", interaction="withdraw", noticeRef="notice-0001"),
            contribute,
            findings,
            REJECTED.format("`interaction` `withdraw` is not supported"),
        ),
        (
            "reject-source-id",
            variant("reject-source-id", sourceId=f"{source_id}-other"),
            contribute,
            findings,
            REJECTED.format(f"`sourceId` `{source_id}-other` is not the bucket's `{source_id}`"),
        ),
        (
            "reject-contributor-id",
            variant("reject-contributor-id", contributorId=f"{contributor_id}-other"),
            contribute,
            findings,
            REJECTED.format(
                f"`contributorId` `{contributor_id}-other` is not the bucket's `{contributor_id}`"
            ),
        ),
        (
            "nested-folder",
            # Any folder but the bucket's root is a batch
            variant("nested-folder", url=f"s3://{bucket}/site-a/2026-12/{batch_id}-nested-folder/"),
            contribute,
            ok,
            "every file `REGISTERED` `created`",
        ),
        (
            "reject-batch-id-reused",
            # good's batchId, in a folder of its own
            variant("reject-batch-id-reused", batchId=batch_id),
            contribute + ", after `good`",
            findings,
            REJECTED.format(f"`batchId` `{batch_id}` is already used by `s3://{bucket}/{folder}/`"),
        ),
        (
            "reject-schema",
            no_contact,
            contribute,
            findings,
            REJECTED.format("schema: `contributorContact` is required"),
        ),
        (
            "reject-nested-sidecar",
            variant("reject-nested-sidecar", url=f"s3://{bucket}/{folder}/sub/"),
            contribute + ", after `good-content-changed`",
            findings,
            REJECTED.format("a sidecar is above it")
            + f". Then delete `s3://{bucket}/{folder}/sub/`: until then `good` is rejected too",
        ),
        ("reject-url", url, manual, findings, REJECTED.format("`url` is not the sidecar's folder")),
        ("files-missing", missing, contribute, findings, per_file("registry/labs.csv", "MISSING")),
        (
            "files-unexpected",
            unexpected,
            contribute,
            findings,
            per_file("notes/extra.txt", "UNEXPECTED"),
        ),
        (
            "files-size-mismatch",
            size,
            contribute,
            findings,
            per_file("registry/visits.csv", "SIZE_MISMATCH"),
        ),
        (
            "files-md5-missing",
            md5_missing,
            contribute,
            findings,
            per_file("registry/visits.csv", "CHECKSUM_MISSING", "`md5` is required"),
        ),
        (
            "files-md5-malformed",
            md5_bad,
            contribute,
            findings,
            per_file("registry/visits.csv", "CHECKSUM_MISSING", "`md5` is not 32 lowercase hex"),
        ),
        (
            "files-content-size-unparseable",
            size_bad,
            contribute,
            findings,
            per_file("registry/visits.csv", "SIZE_MISMATCH", "`contentSize` `1 KB` is not `<n> B`"),
        ),
    ]


def write_batch(folder, sidecar, files):
    folder.mkdir(parents=True)
    for path, content in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(content)
    text = sidecar if isinstance(sidecar, str) else json.dumps(sidecar, indent=2) + "\n"
    (folder / SIDECAR).write_text(text)


def write_large(folder, bucket, source_id, contributor_id, batch_id, version, n):
    """A batch of n tiny CSV files, its sidecar written item by item."""
    sidecar, _ = new_batch(bucket, source_id, contributor_id, batch_id, version)
    (folder / "data").mkdir(parents=True)
    with open(folder / SIDECAR, "w") as f:
        f.write(json.dumps(sidecar)[: -len("]}")])
        for i in range(n):
            path, content = f"data/{i:06d}.csv", b"n\n%d\n" % i
            (folder / path).write_bytes(content)
            entry = file_item(
                batch_id, path, content, "rddc:TabularFile", "text/csv", recordCount=1
            )
            f.write(("," if i else "") + json.dumps(entry))
        f.write("]}\n")


def write(out, bucket, source_id, contributor_id, batch_id, files=None) -> str:
    """Write every batch under out, and EXPECTED.md. Returns EXPECTED.md's text."""
    out = Path(out)
    version = json.loads(SCHEMA.read_text())["version"]
    ids = bucket, source_id, contributor_id
    # A report is named after its folder when the sidecar is unreadable, its url is another
    # folder, or another folder has its batchId
    folders = {
        "reject-invalid-json": f"{source_id}/{batch_id}-reject-invalid-json",
        "reject-url": f"{source_id}/{batch_id}-reject-url",
        "reject-batch-id-reused": f"{source_id}/{batch_id}-reject-batch-id-reused",
    }
    rows = []
    for name, (sidecar, data), upload, outcome, expected in fixtures(*ids, batch_id, version):
        write_batch(out / name, sidecar, data)
        bid = batch_id if name.startswith("good") else f"{batch_id}-{name}"
        if name in folders:
            bid = "_" + folders[name].replace("/", "_")
        rows.append(f"| `{name}` | `{bid}` | {upload} | `{outcome}` | {expected} |")
    if files is not None:
        write_large(out / "large", *ids, f"{batch_id}-large", version, files)
        rows.append(
            f"| `large` | `{batch_id}-large` | contribute.py | `SUCCEEDED` | "
            f"{files} files `REGISTERED` `created` |"
        )

    creds = (
        "eval \"$(python -c 'import os, synapseclient; from synapseclient.models import Folder; "
        'print(Folder(id="syn123").get_sts_storage_token(permission="read_write", '
        'output_format="bash", synapse_client=synapseclient.login('
        'authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))))\')"'
    )
    cp = "aws s3 cp --acl bucket-owner-full-control"
    text = "\n".join(
        [
            "# Expected results of the fixture batches",
            "",
            f"Bucket `{bucket}`, source `{source_id}`, contributor `{contributor_id}`. "
            "Statuses and messages are the report's, and outcomes the run's. contribute.py means "
            f"`python tools/contribute.py --sts-folder syn123 {out}/<batch>`.",
            "",
            "| Batch | batchId | Upload | Outcome | Report rows |",
            "|---|---|---|---|---|",
            *rows,
            "",
            "## Manual uploads",
            "",
            "With the STS folder's read-write credentials in the environment:",
            "",
            "```",
            creds,
            f"{cp} {out}/reject-invalid-json/{SIDECAR} "
            f"s3://{bucket}/{source_id}/{batch_id}-reject-invalid-json/{SIDECAR}",
            f"{cp} --recursive --exclude {SIDECAR} {out}/reject-url/ "
            f"s3://{bucket}/{source_id}/{batch_id}-reject-url/",
            f"{cp} {out}/reject-url/{SIDECAR} "
            f"s3://{bucket}/{source_id}/{batch_id}-reject-url/{SIDECAR}",
            "```",
            "",
        ]
    )
    (out / "EXPECTED.md").write_text(text)
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--bucket", required=True, help="the provider bucket")
    parser.add_argument("--source-id", required=True, help="the bucket's source_id")
    parser.add_argument("--contributor-id", required=True, help="the bucket's contributor_id")
    parser.add_argument("--out", required=True, help="the directory to write the batches into")
    parser.add_argument(
        "--batch-id", default="fx-01", help="good's batchId; the others add a suffix"
    )
    parser.add_argument("--files", type=int, help="also write `large`, a batch of this many files")
    args = parser.parse_args()
    print(
        write(args.out, args.bucket, args.source_id, args.contributor_id, args.batch_id, args.files)
    )


if __name__ == "__main__":
    main()
