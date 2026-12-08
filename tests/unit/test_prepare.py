import copy
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import finalize
import prepare
import receipt
from src import rddc_sidecar
from src.config_schema import check
from tests.unit.fakes import FakeS3, client_error

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import make_fixtures  # noqa: E402

BUCKET, SOURCE, CONTRIBUTOR, BATCH = "provider-a", "src-01", "org-01", "fx-01"
PREFIX = f"{SOURCE}/{BATCH}/"
KEY = f"{PREFIX}_sidecar.json"
RESULTS = "results"
LOCK = f"locks/{BUCKET}/{PREFIX}lock.json"
ARN = "arn:aws:states:us-east-1:111111111111:execution:sync:run-1"
OTHER = "arn:aws:states:us-east-1:111111111111:execution:sync:run-0"
VISITS = "registry/visits.csv"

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
    },
}


class UnreadableBody:
    closed = False

    def read(self, *args):
        raise AssertionError("the body was read")

    def close(self):
        self.closed = True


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
        "detail": {"bucket": {"name": bucket}, "object": {"key": key}},
        "runId": "run-1",
        "executionArn": execution_arn,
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
        "bucket": BUCKET,
        "prefix": PREFIX,
        "sidecarKey": KEY,
        "sidecarETag": hashlib.md5(json.dumps(sidecar).encode()).hexdigest(),
        "sidecarVersionId": s3.objects[(BUCKET, KEY)]["version"],
        "sourceId": SOURCE,
        "contributorId": CONTRIBUTOR,
        "batchId": BATCH,
        "projectName": "RAPID A",
        "runAsPrincipalId": "1234567",
        "patSecretArn": SECRET_A,
        "filesAssigneeId": None,
        "notify": {},
        "receiptKey": "runs/run-1/receipt.json",
        "itemsKey": "runs/run-1/items.json",
        "mapResultsPrefix": "runs/run-1/map",
        "itemCount": 3,
        "rejected": False,
        "busy": False,
    }
    assert written(s3, "items.json") == [
        {
            "relativePath": path,
            "key": PREFIX + path,
            "size": len(files[path]),
            "md5": hashlib.md5(files[path]).hexdigest(),
            "versionId": s3.objects[(BUCKET, PREFIX + path)]["version"],
        }
        for path in sorted(files)
    ]
    saved = written(s3, "receipt.json")
    assert saved["runContext"] == context
    assert saved["rddcSidecarSha"] == rddc_sidecar.SHA
    assert saved["issues"] == []
    # Every file qualifies; the Map sets REGISTERED or ERROR. No sidecar row without issues.
    assert rows(s3) == {
        path: receipt.row(
            batchId=BATCH,
            relativePath=path,
            expectedSize=len(files[path]),
            observedSize=len(files[path]),
            expectedMd5=hashlib.md5(files[path]).hexdigest(),
            s3VersionId=s3.objects[(BUCKET, PREFIX + path)]["version"],
        )
        for path in files
    }
    # The report's columns, in order
    assert list(rows(s3)[VISITS]) == receipt._COLUMNS
    assert lock_holder(s3) == ARN


def test_the_run_context_and_rows_follow_their_schemas(s3):
    sidecar, files = good()
    upload(s3, sidecar, files)
    check("RunContext", run())
    for row in written(s3, "receipt.json")["rows"]:
        check("ReportRow", row)


def test_settings_are_the_events_buckets(s3):
    sidecar, files = good(bucket="provider-b")
    upload(s3, sidecar, files, bucket="provider-b")
    context = run(bucket="provider-b")
    assert context["projectName"] == "RAPID B"
    assert context["patSecretArn"] == SOURCES["provider-b"]["pat_secret_arn"]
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


@pytest.mark.parametrize("body", [b"not json", b"\xff\xfe", b"[1, 2]"])
def test_unreadable_sidecar_is_rejected(s3, body):
    _, files = good()
    upload(s3, body, files)

    context = run()

    assert_rejected(s3, context, "not")
    # With no sidecar to compare the files with, each would qualify, so each is marked not
    # registered
    assert {p: r["status"] for p, r in rows(s3).items() if p in files} == dict.fromkeys(
        files, "ERROR"
    )
    assert rows(s3)[VISITS]["message"] == prepare.REJECTED
    assert context["batchId"] == f"_{SOURCE}_{BATCH}"  # named after the folder


def test_root_level_sidecar_is_rejected_and_the_bucket_is_not_listed(s3):
    sidecar, files = good()
    s3.put(BUCKET, "README.txt", b"not part of any batch")
    key = upload(s3, sidecar, files, prefix="", name="x_sidecar.json")

    context = run(key=key)

    assert_rejected(
        s3, context, "the sidecar is at the bucket's root `s3://provider-a/`: a batch is", "`url`"
    )
    assert context["prefix"] == ""
    assert context["batchId"] == "_root"  # not the sidecar's batchId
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


def test_a_batch_outside_its_source_and_batch_folder_is_rejected(s3):
    # The RDDC batch location is <sourceId>/<batchId>/
    sidecar, files = good()
    prefix = "site-a/2026-12/"
    upload(s3, {**sidecar, "url": f"s3://{BUCKET}/{prefix}"}, files, prefix=prefix)

    context = run(key=f"{prefix}_sidecar.json")

    assert_rejected(
        s3,
        context,
        f"the sidecar is in `s3://{BUCKET}/{prefix}`, not `s3://{BUCKET}/{PREFIX}`: a batch's "
        "folder is its sourceId, then its batchId",
    )


def test_the_same_sidecar_sent_again_resumes_its_batch(s3):
    # A run failed partway, and the contributor sends the same sidecar to finish the batch
    sidecar, files = good()
    upload(s3, sidecar, files)
    upload(s3, sidecar, {})

    context = run()

    assert context["rejected"] is False
    assert context["itemCount"] == len(files)


def test_a_sidecar_changed_since_it_was_first_received_is_rejected(s3):
    # RDDC: once received, a sidecar cannot be edited; a corrected batch is a new batch
    sidecar, files = good()
    upload(s3, sidecar, files)
    upload(s3, {**sidecar, "description": "corrected after upload"}, {})

    context = run()

    assert_rejected(
        s3,
        context,
        "the sidecar differs from the one first received in this folder: a received sidecar "
        "cannot change, so upload the corrected batch with a new batchId",
    )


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

    context = run(key=f"{prefix}_sidecar.json")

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


def test_lock_held_by_a_running_execution_is_busy_and_nothing_else_is_done(s3, executions):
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


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED", None])
def test_lock_of_an_execution_that_is_not_running_is_taken_over(s3, executions, status):
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": OTHER}).encode())
    if status:  # else: DescribeExecution finds no such execution
        executions[OTHER] = status

    context = run()

    assert context["busy"] is False
    assert context["rejected"] is False
    assert lock_holder(s3) == ARN


def test_lock_this_execution_holds_is_kept(s3):
    # A retried invocation of the same execution
    sidecar, files = good()
    upload(s3, sidecar, files)
    s3.put(RESULTS, LOCK, json.dumps({"executionArn": ARN}).encode())
    assert run()["busy"] is False
    assert lock_holder(s3) == ARN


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
    assert receipt.CLASS_TABLE["rddcSidecarSha"] == rddc_sidecar.SHA
    assert receipt.CLASS_TABLE["fileClasses"] == rddc_sidecar.class_table()["fileClasses"]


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
    if name == "reject-sidecar-changed":
        # Uploaded after `good`, whose sidecar is in the same folder
        upload(s3, good()[0], {})

    context = run(key=upload(s3, body, files, prefix=prefix))

    rejected = name.startswith("reject-") or name in SCHEMA_FINDINGS
    assert context["rejected"] is rejected
    receipt_rows = written(s3, "receipt.json")["rows"]
    assert finalize.outcome(receipt_rows, rejected=rejected, failed=False) == outcome


# The RDDC team's own fixture batches (the pinned rddc-sidecar's fixtures/), each drafted by its
# generator as a contributor would: generate, then optionally confirm, then upload
RDDC_BUCKET = "rddc-deposit-ta2"
RDDC_SOURCE = {
    "project_name": "RAPID TA2",
    "source_id": "src-ta2-01",
    "contributor_id": "ta2-site-a",
    "service_account_id": "1234567",
    "pat_secret_arn": SECRET_A,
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
    prefix = sidecar["url"].removeprefix(f"s3://{RDDC_BUCKET}/")
    key = upload(s3, sidecar, files, prefix=prefix, bucket=RDDC_BUCKET)
    event = {
        "detail": {"bucket": {"name": RDDC_BUCKET}, "object": {"key": key}, "request-id": "req-1"},
        "runId": "run-1",
        "executionArn": ARN,
        "sources": {RDDC_BUCKET: copy.deepcopy(RDDC_SOURCE)},
    }
    return prepare.handler(event, None), {
        r["relativePath"]: r for r in written(s3, "receipt.json")["rows"]
    }


def test_a_generated_tabular_batch_with_no_subjects_is_rejected(s3, tmp_path):
    context, _ = run_generated(s3, *generated(tmp_path, "tabular_join", confirm=True))

    assert_rejected(s3, context, "subjects.empty_table at `/subjects`")
