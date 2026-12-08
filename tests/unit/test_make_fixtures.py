import hashlib
import json
import re
import sys
from pathlib import Path

import pytest
from jsonschema import Draft201909Validator

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import make_fixtures  # noqa: E402

BUCKET, SOURCE, CONTRIBUTOR, BATCH = "provider-a", "src-01", "org-01", "fx-01"
VALIDATOR = Draft201909Validator(json.loads(make_fixtures.SCHEMA.read_text()))
VISITS = "registry/visits.csv"


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    out = tmp_path_factory.mktemp("fixtures")
    make_fixtures.write(out, BUCKET, SOURCE, CONTRIBUTOR, BATCH, files=3)
    return out


def sidecar(out, name):
    return json.loads((out / name / make_fixtures.SIDECAR).read_text())


def data_files(out, name):
    folder = out / name
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and p.name != make_fixtures.SIDECAR
    }


def file_items(sidecar):
    return {i["contentUrl"]: i for i in sidecar["distribution"] if i["@type"] == "cr:FileObject"}


def matches(item, content):
    md5, size = hashlib.md5(content).hexdigest(), f"{len(content)} B"
    return item.get("md5") == md5 and item.get("contentSize") == size


def schema_errors(sidecar):
    return list(VALIDATOR.iter_errors(sidecar))


@pytest.mark.parametrize("name", ["good", "good-metadata-changed", "good-content-changed", "large"])
def test_good_batches_validate_and_list_exactly_their_files(out, name):
    s = sidecar(out, name)
    assert schema_errors(s) == []
    items, files = file_items(s), data_files(out, name)
    assert items.keys() == files.keys()
    assert all(matches(items[path], content) for path, content in files.items())


def test_good_has_the_ac8_patient_file_in_a_file_set(out):
    s = sidecar(out, "good")
    patients = file_items(s)["fhir/Patient.ndjson"]
    lines = data_files(out, "good")["fhir/Patient.ndjson"].splitlines()

    assert s["url"] == f"s3://{BUCKET}/{SOURCE}/{BATCH}/"
    assert patients["resourceType"] == "Patient"
    assert patients["encodingFormat"] == "application/fhir+ndjson"
    assert patients["recordCount"] == len(lines) == 30
    assert all(json.loads(line)["resourceType"] == "Patient" for line in lines)
    [fileset] = [i for i in s["distribution"] if i["@type"] == "cr:FileSet"]
    assert fileset["hasPart"] == [{"@id": patients["@id"]}]


def test_metadata_changed_differs_from_good_only_in_one_files_metadata(out):
    good, meta = file_items(sidecar(out, "good")), file_items(sidecar(out, "good-metadata-changed"))

    assert data_files(out, "good-metadata-changed") == data_files(out, "good")
    assert {p for p in good if good[p] != meta[p]} == {VISITS}
    assert meta[VISITS] == {**good[VISITS], "sensitivity": {"containsFreeText": True}}


def test_content_changed_differs_from_metadata_changed_only_in_one_files_content(out):
    before, after = data_files(out, "good-metadata-changed"), data_files(
        out, "good-content-changed"
    )
    old = file_items(sidecar(out, "good-metadata-changed"))
    new = file_items(sidecar(out, "good-content-changed"))

    assert sidecar(out, "good-content-changed")["batchId"] == BATCH
    assert {p for p in after if after[p] != before[p]} == {"docs/README.txt"}
    assert {p for p in new if new[p] != old[p]} == {"docs/README.txt"}
    assert matches(new["docs/README.txt"], after["docs/README.txt"])
    assert new["docs/README.txt"]["@id"] != old["docs/README.txt"]["@id"]


@pytest.mark.parametrize(
    "name, changes",
    [
        ("reject-version", {"conformsTo": [make_fixtures.CROISSANT, make_fixtures.RDDC + "0.2.0"]}),
        ("reject-interaction", {"interaction": "withdraw", "noticeRef": "notice-0001"}),
        ("reject-source-id", {"sourceId": f"{SOURCE}-other"}),
        ("reject-contributor-id", {"contributorId": f"{CONTRIBUTOR}-other"}),
        ("nested-folder", {"url": f"s3://{BUCKET}/site-a/2026-12/{BATCH}-nested-folder/"}),
        ("reject-batch-id-reused", {"batchId": BATCH}),
        ("reject-nested-sidecar", {"url": f"s3://{BUCKET}/{SOURCE}/{BATCH}/sub/"}),
        ("reject-url", {"url": f"s3://{BUCKET}/{SOURCE}/{BATCH}-elsewhere/"}),
        ("reject-schema", {"contributorContact": None}),
    ],
)
def test_other_sidecars_differ_from_good_only_as_intended(out, name, changes):
    expected, files = make_fixtures.good(
        BUCKET, SOURCE, CONTRIBUTOR, f"{BATCH}-{name}", VALIDATOR.schema["version"]
    )
    expected.update(changes)
    expected = {k: v for k, v in expected.items() if v is not None}
    s = sidecar(out, name)

    assert s == expected
    assert data_files(out, name) == files
    # Only reject-schema fails the schema, so each other one is rejected for one reason
    assert bool(schema_errors(s)) == (name == "reject-schema")


def test_invalid_json_sidecar_is_not_json(out):
    with pytest.raises(json.JSONDecodeError):
        sidecar(out, "reject-invalid-json")
    assert data_files(out, "reject-invalid-json") == {}


@pytest.mark.parametrize(
    "name, finding, fails_schema",
    [
        ("files-missing", lambda items, files: "registry/labs.csv" in items.keys() - files, False),
        ("files-unexpected", lambda items, files: "notes/extra.txt" in files.keys() - items, False),
        (
            "files-size-mismatch",
            lambda items, files: items[VISITS]["contentSize"] == f"{len(files[VISITS]) + 1} B",
            False,
        ),
        ("files-md5-missing", lambda items, files: "md5" not in items[VISITS], True),
        (
            "files-md5-malformed",
            lambda items, files: not re.fullmatch("[0-9a-f]{32}", items[VISITS]["md5"]),
            True,
        ),
        (
            "files-content-size-unparseable",
            lambda items, files: not re.fullmatch("[0-9]+ B", items[VISITS]["contentSize"]),
            True,
        ),
    ],
)
def test_file_findings_affect_one_file(out, name, finding, fails_schema):
    s = sidecar(out, name)
    items, files = file_items(s), data_files(out, name)

    assert finding(items, files)
    assert bool(schema_errors(s)) == fails_schema
    good = file_items(sidecar(out, "good"))
    unaffected = [p for p in good if p != VISITS]
    assert all(matches(items[p], files[p]) for p in unaffected)


def test_output_is_the_same_on_every_run(out, tmp_path):
    make_fixtures.write(tmp_path, BUCKET, SOURCE, CONTRIBUTOR, BATCH, files=3)

    for folder in [p for p in out.iterdir() if p.is_dir()]:
        assert data_files(tmp_path, folder.name) == data_files(out, folder.name)
        assert (tmp_path / folder.name / make_fixtures.SIDECAR).read_bytes() == (
            folder / make_fixtures.SIDECAR
        ).read_bytes()


def test_expected_names_an_unreadable_misplaced_or_reused_sidecars_report_after_its_folder(out):
    text = (out / "EXPECTED.md").read_text()

    assert f"| `reject-invalid-json` | `_{SOURCE}_{BATCH}-reject-invalid-json` |" in text
    assert f"| `reject-url` | `_{SOURCE}_{BATCH}-reject-url` |" in text
    assert f"| `reject-batch-id-reused` | `_{SOURCE}_{BATCH}-reject-batch-id-reused` |" in text
    # Its url is its own folder, so its batchId names it
    assert f"| `reject-nested-sidecar` | `{BATCH}-reject-nested-sidecar` |" in text
    assert f"| `nested-folder` | `{BATCH}-nested-folder` |" in text
