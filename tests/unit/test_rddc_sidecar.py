import hashlib
import json
import shutil
import stat
import subprocess

import pytest

from src import rddc_sidecar

TARGET = "x86_64-unknown-linux-musl"
BINARY = b"\x7fELF a validator"
RDDC_FILES = {"rddc-sidecar", "rddc_sidecar.schema.json", "rddc_classes.json"}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """An empty cache whose fetch copies the real commit's schema files and whose build writes
    BINARY; returns how many times each ran."""
    real = rddc_sidecar.source()
    runs = {"fetch": 0, "build": 0}

    def fetch(into):
        runs["fetch"] += 1
        shutil.copytree(real / rddc_sidecar._SCHEMA_DIR, into / rddc_sidecar._SCHEMA_DIR)

    def build(target, built):
        runs["build"] += 1
        built.parent.mkdir(parents=True, exist_ok=True)
        built.write_bytes(BINARY)

    monkeypatch.setattr(rddc_sidecar, "CACHE", tmp_path)
    monkeypatch.setattr(rddc_sidecar, "_fetch", fetch)
    # The copied tree is no checkout
    monkeypatch.setattr(rddc_sidecar, "_at_sha", lambda tree: True)
    monkeypatch.setattr(rddc_sidecar, "_build", build)
    monkeypatch.setitem(rddc_sidecar.BINARY_SHA256, TARGET, hashlib.sha256(BINARY).hexdigest())
    return runs


def test_the_commit_is_fetched_once_and_the_validator_built_once(cache):
    files = rddc_sidecar.prepare_files(TARGET)
    assert rddc_sidecar.prepare_files(TARGET) == files
    assert cache == {"fetch": 1, "build": 1}
    assert {p.name for p in files.iterdir()} == RDDC_FILES


def test_every_user_may_read_the_schema_and_the_class_table(cache):
    # A Lambda runs as a user other than the bundle's owner
    files = rddc_sidecar.prepare_files(TARGET)
    modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in files.iterdir() if p.suffix == ".json"}
    assert modes == {"rddc_sidecar.schema.json": 0o644, "rddc_classes.json": 0o644}


def test_a_cached_tree_is_used_only_at_the_pinned_commit_unchanged(tmp_path):
    tree = tmp_path / "src"
    shutil.copytree(rddc_sidecar.source(), tree, symlinks=True)
    assert rddc_sidecar._at_sha(tree)
    (tree / rddc_sidecar._SCHEMA_DIR / "MODEL_REF").write_text("v9.9.9\n")
    assert not rddc_sidecar._at_sha(tree)
    assert not rddc_sidecar._at_sha(tmp_path)


def test_a_commit_not_on_develop_is_refused(tmp_path, monkeypatch):
    def run(args, check=True, timeout=None):
        failed = "merge-base" in args
        return subprocess.CompletedProcess(args, 1 if failed else 0)

    monkeypatch.setattr(rddc_sidecar.subprocess, "run", run)
    with pytest.raises(RuntimeError, match=f"{rddc_sidecar.SHA} is not on .*'s develop branch"):
        rddc_sidecar._fetch(tmp_path)


def test_a_cached_validator_with_another_digest_is_built_again(cache):
    built = rddc_sidecar.binary(TARGET)
    built.write_bytes(BINARY[:4])
    assert rddc_sidecar.binary(TARGET).read_bytes() == BINARY
    assert cache["build"] == 2


def test_a_built_validator_with_another_digest_is_an_error(cache, monkeypatch):
    monkeypatch.setitem(rddc_sidecar.BINARY_SHA256, TARGET, "0" * 64)
    with pytest.raises(RuntimeError, match="has sha256 [0-9a-f]{64}, but BINARY_SHA256 has 0{64}"):
        rddc_sidecar.binary(TARGET)


def test_the_class_table_is_written_again_on_every_call(cache):
    files = rddc_sidecar.prepare_files(TARGET)
    (files / "rddc_classes.json").write_text("{}")
    rddc_sidecar.prepare_files(TARGET)
    table = json.loads((files / "rddc_classes.json").read_text())
    assert table["rddcSidecarSha"] == rddc_sidecar.SHA
    assert table["rddcModelRef"] == rddc_sidecar.model_ref()


def _schema(classes: dict) -> dict:
    """A sidecar schema whose distribution accepts each {class name: its @type}."""
    return {
        "properties": {
            "distribution": {"items": {"anyOf": [{"$ref": f"#/$defs/{c}"} for c in classes]}}
        },
        "$defs": {
            name: {
                "properties": {
                    "@type": {"const": kind},
                    "additionalType": {"enum": [f"rddc:{name}"]},
                }
            }
            for name, kind in classes.items()
        },
    }


def test_each_file_class_gets_its_modality_sensitivity_and_file_set_class():
    schema = _schema({"TabularFile": "cr:FileObject", "FhirFileSet": "cr:FileSet"})
    notes = {
        "modality": "tabular",
        "containsDates": "always",
        "containsFreeText": "n/a",
        "containsSubStateGeography": "false",
        "biometric": "true",
        "fileSetClass": "FhirFileSet",
    }
    table = rddc_sidecar.class_table(
        schema, {"classes": {"TabularFile": {"annotations": notes}}}, "v0"
    )
    assert table["rddcModelRef"] == "v0"
    # A file set is not a file class
    assert table["fileClasses"] == {
        "rddc:TabularFile": {
            "modality": "tabular",
            "fixedSensitivity": {
                "containsDates": True,
                "containsFreeText": False,
                "containsBiometricIdentifiers": True,
            },
            "defaultSensitivity": {"containsSubStateGeography": False},
            "fileSetClass": "rddc:FhirFileSet",
        }
    }


def test_a_sensitivity_annotation_the_table_cannot_express_is_an_error():
    data = {
        "classes": {
            "TabularFile": {"annotations": {"modality": "tabular", "containsDates": "sometimes"}}
        }
    }
    with pytest.raises(ValueError, match="TabularFile .*'containsDates': 'sometimes'"):
        rddc_sidecar.class_table(_schema({"TabularFile": "cr:FileObject"}), data, "v0")


def test_the_validator_targets_only_linux(monkeypatch):
    monkeypatch.setattr(rddc_sidecar.platform, "system", lambda: "Darwin")
    with pytest.raises(RuntimeError, match="runs only on Linux, not Darwin"):
        rddc_sidecar.linux_target()
