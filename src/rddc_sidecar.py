"""
The RDDC sidecar validator, rddc-sidecar, at one pinned commit of
github.com/Sage-Bionetworks/rddc-sidecar. That commit supplies everything the pipeline takes from
the RDDC model, so nothing of it is copied into this repo:

- the validator binary, which the Prepare Lambda runs on every sidecar (receipt.py);
- the sidecar JSON Schema it bundles, from which Prepare reads each file class's fields;
- the class table: each file class's modality, sensitivity and file set class, from the
  rddc-model data.yaml it bundles;
- its fixture batches, which the tests generate real sidecars from.

prepare_files(target) writes the first three to a cache directory, per target. CDK bundling
copies the Lambda's target into the Prepare bundle, and the tests point receipt.py at the host's
(RDDC_FILES).

    python -m src.rddc_sidecar [--target aarch64-unknown-linux-musl]
"""

import argparse
import json
import os
import platform
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

import yaml

REPO = "Sage-Bionetworks/rddc-sidecar"
# A commit of REPO's develop branch (a SHA-256 repository, so 64 hex digits)
SHA = "cc8e7aa19d4442a6fc5380ed6455b08f9b8a760bfe1e7b9df32681ddc85d3687"
# The Prepare Lambda's architecture (sync_pipeline_stack._ARCH)
LAMBDA_TARGET = "aarch64-unknown-linux-musl"

CACHE = (
    Path(os.environ.get("RDDC_SIDECAR_CACHE") or Path.home() / ".cache" / "rapid-infra")
    / "rddc-sidecar"
    / SHA
)
_SCHEMA_DIR = "crates/rddc-sidecar-core/schema"
# Built in Docker with cargo-zigbuild, which links a static musl binary for either Linux
# architecture from any host
_BUILDER = "rust:1.100.1-bookworm"
_BUILD = (
    "apt-get update -qq >/dev/null && apt-get install -y -qq python3-pip >/dev/null"
    " && pip3 install -q --break-system-packages ziglang==0.13.0"
    " && cargo install -q --locked cargo-zigbuild@0.24.1"
    " && rustup target add {target} >/dev/null"
    " && cargo zigbuild --release --locked -p rddc-sidecar --target {target}"
)
FLAGS = [
    "containsDates",
    "containsSubStateGeography",
    "containsFreeText",
    "containsBiometricIdentifiers",
]


def source() -> Path:
    """REPO at SHA, downloaded once into the cache."""
    tree = CACHE / "src"
    if not tree.is_dir():
        CACHE.mkdir(parents=True, exist_ok=True)
        archive = CACHE / "src.tar.gz"
        urllib.request.urlretrieve(f"https://github.com/{REPO}/archive/{SHA}.tar.gz", archive)
        unpacked = CACHE / "unpacked"
        with tarfile.open(archive) as tar:
            tar.extractall(unpacked, filter="data")
        (top,) = unpacked.iterdir()
        top.rename(tree)
        unpacked.rmdir()
        archive.unlink()
    return tree


def schema() -> dict:
    """The sidecar JSON Schema bundled at SHA."""
    return json.loads((source() / _SCHEMA_DIR / "rddc_sidecar.schema.json").read_text())


def model_ref() -> str:
    """The rddc-model release the schema and data.yaml are bundled from."""
    return (source() / _SCHEMA_DIR / "MODEL_REF").read_text().strip()


def class_table() -> dict:
    """Modality, sensitivity and file set class of each file class the schema accepts."""
    sidecar_schema = schema()
    data = yaml.safe_load((source() / _SCHEMA_DIR / "data.yaml").read_text())
    classes = {}
    for ref in sidecar_schema["properties"]["distribution"]["items"]["anyOf"]:
        name = ref["$ref"].rsplit("/", 1)[1]
        props = sidecar_schema["$defs"][name]["properties"]
        if props["@type"]["const"] != "cr:FileObject":
            continue  # a file set
        notes = data["classes"][name]["annotations"]
        unknown = {
            f: notes[f] for f in FLAGS if notes.get(f) not in (None, "always", "n/a", "false")
        }
        if unknown:
            raise ValueError(
                f"{name} has sensitivity annotations this table cannot express: {unknown}"
            )
        fixed = {f: notes[f] == "always" for f in FLAGS if notes.get(f) in ("always", "n/a")}
        if notes.get("biometric") == "true":
            fixed["containsBiometricIdentifiers"] = True
        set_class = notes.get("fileSetClass")
        classes[props["additionalType"]["enum"][0]] = {
            "modality": notes["modality"],
            "fixedSensitivity": fixed,
            "defaultSensitivity": {f: False for f in FLAGS if notes.get(f) == "false"},
            "fileSetClass": f"rddc:{set_class}" if set_class else None,
        }
    return {
        "rddcSidecarSha": SHA,
        "rddcModelRef": model_ref(),
        "fileClasses": dict(sorted(classes.items())),
    }


def host_target() -> str:
    return f"{'aarch64' if platform.machine() in ('arm64', 'aarch64') else 'x86_64'}-unknown-linux-musl"


def binary(target: str) -> Path:
    """The validator built for target, built once into the cache."""
    built = CACHE / target / "rddc-sidecar"
    if not built.is_file():
        tree = source()
        built.parent.mkdir(parents=True, exist_ok=True)
        # The container runs as root: cargo's build tree stays in the container, which --rm
        # deletes, and only the binary comes out, owned by this user
        install = (
            f" && install -o {os.getuid()} -g {os.getgid()}"
            f" /tmp/target/{target}/release/rddc-sidecar /out/"
        )
        subprocess.run(
            [
                "docker", "run", "--rm",
                "-v", f"{tree}:/src:ro",
                "-v", f"{built.parent}:/out",
                "-e", "CARGO_TARGET_DIR=/tmp/target",
                "-w", "/src",
                _BUILDER, "sh", "-c", _BUILD.format(target=target) + install,
            ],
            check=True,
        )  # fmt: skip
    return built


def prepare_files(target: str) -> Path:
    """A directory with what receipt.py reads: the binary for target, the schema and the class table."""
    out = CACHE / target
    if not (out / "rddc_classes.json").is_file():
        binary(target)
        shutil.copy(source() / _SCHEMA_DIR / "rddc_sidecar.schema.json", out)
        (out / "rddc_classes.json").write_text(json.dumps(class_table(), indent=2) + "\n")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch and build rddc-sidecar at the pinned SHA")
    parser.add_argument("--target", default=host_target())
    print(prepare_files(parser.parse_args().target))
