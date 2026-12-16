"""
This module pins rddc-sidecar, the RDDC model's sidecar validator, to one commit of
github.com/Sage-Bionetworks/rddc-sidecar. That commit supplies everything the pipeline takes
from the RDDC model, so no part of the model is copied into this repo:

- the validator binary, which the Prepare Lambda runs on every sidecar (receipt.py);
- the sidecar JSON Schema it bundles, from which Prepare reads each file class's fields;
- the class table: each file class's modality, sensitivity and file set class, from the
  rddc-model data.yaml it bundles;
- its fixture batches, which the tests generate real sidecars from.

prepare_files(target) writes the validator binary, the schema and the class table to
CACHE/<target>/. The Pulumi program copies those three files into the Prepare bundle, and the
tests set RDDC_FILES to the directory for linux_target().

    python -m src.rddc_sidecar [--target aarch64-unknown-linux-musl]
"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

REPO = "Sage-Bionetworks/rddc-sidecar"
# A commit on REPO's develop branch (a SHA-256 repository, so 64 hex digits); source() checks
# that develop contains it
SHA = "cc8e7aa19d4442a6fc5380ed6455b08f9b8a760bfe1e7b9df32681ddc85d3687"
# The sha256 digest of the validator that _BUILDER builds from SHA for each target; binary()
# accepts no other
BINARY_SHA256 = {
    "aarch64-unknown-linux-musl": "ba1a4469d9bdb00ad3a65e8f5dc4b07e5f1bbdf7a90c924dd649eda390ece519",
    "x86_64-unknown-linux-musl": "ebb818bd203698e2674148d1d9e764e003f2228ec91944697fa3a0df3061b625",
}

CACHE = Path.home() / ".cache" / "rapid-infra" / "rddc-sidecar" / SHA
_SCHEMA_DIR = "crates/rddc-sidecar-core/schema"
# The image the validator is built in, pinned by digest: Rust, zig and cargo-zigbuild, which
# links a static musl binary for either Linux architecture from any host
_BUILDER = (
    "ghcr.io/rust-cross/cargo-zigbuild:0.24.1"
    "@sha256:3abe26afb5537ea225c223c6790c1bf056271ef51ea52d2c4e343c569c8f129a"
)
# A git command that runs longer than this fails
_GIT_TIMEOUT_SECONDS = 600
FLAGS = [
    "containsDates",
    "containsSubStateGeography",
    "containsFreeText",
    "containsBiometricIdentifiers",
]


def source() -> Path:
    """
    REPO at SHA, fetched once into the cache. A cached tree at another commit, or with a changed
    file, is fetched again: a restored CI cache supplies the Prepare bundle's schema and table.
    """
    tree = CACHE / "src"
    if tree.is_dir() and not _at_sha(tree):
        shutil.rmtree(tree)
    if not tree.is_dir():
        CACHE.mkdir(parents=True, exist_ok=True)
        fetched = Path(tempfile.mkdtemp(prefix="src-", dir=CACHE))
        _fetch(fetched)
        try:
            fetched.rename(tree)
        except OSError:  # another process published the tree first
            shutil.rmtree(fetched)
    return tree


def _at_sha(tree: Path) -> bool:
    """Whether tree is a checkout of SHA with no file changed."""

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tree), *args], capture_output=True, text=True, check=False
        )

    head = git("rev-parse", "HEAD")
    return (
        head.returncode == 0
        and head.stdout.strip() == SHA
        and not git("status", "--porcelain").stdout
    )


def _fetch(into: Path) -> None:
    """
    Checks SHA out into the empty directory into. Git checks every object it fetches against
    its ID, so the tree is the one SHA names; the commit must also be on REPO's develop branch.
    """

    def git(*args, check=True):
        return subprocess.run(
            ["git", "-C", str(into), *args], check=check, timeout=_GIT_TIMEOUT_SECONDS
        )

    git("init", "-q", "--object-format=sha256")
    git("remote", "add", "origin", f"https://github.com/{REPO}.git")
    # develop's commits and trees; the checkout fetches the blobs it needs
    git("fetch", "-q", "--filter=blob:none", "origin", "develop")
    if git("merge-base", "--is-ancestor", SHA, "FETCH_HEAD", check=False).returncode:
        raise RuntimeError(f"{SHA} is not on {REPO}'s develop branch")
    git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", SHA)


def schema() -> dict:
    """The sidecar JSON Schema bundled at SHA."""
    return json.loads((source() / _SCHEMA_DIR / "rddc_sidecar.schema.json").read_text())


def model_ref() -> str:
    """The rddc-model release the schema and data.yaml are bundled from."""
    return (source() / _SCHEMA_DIR / "MODEL_REF").read_text().strip()


def class_table(sidecar_schema: dict, data: dict, rddc_model_ref: str) -> dict:
    """
    The modality, sensitivity and file set class of each file class that sidecar_schema
    accepts, from data (rddc-model's data.yaml) of release rddc_model_ref.
    """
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
        "rddcModelRef": rddc_model_ref,
        "fileClasses": dict(sorted(classes.items())),
    }


def linux_target() -> str:
    """
    The Linux musl target for this machine's CPU. The validator runs only on Linux, so on any
    other OS this raises: run the tests there in the dev container (.devcontainer/).
    """
    if platform.system() != "Linux":
        raise RuntimeError(
            f"the rddc-sidecar validator runs only on Linux, not {platform.system()}: run the"
            " tests in the dev container (.devcontainer/)"
        )
    return f"{platform.machine()}-unknown-linux-musl"


def binary(target: str) -> Path:
    """The validator for target, built once into the cache; its digest must be BINARY_SHA256's."""
    built = CACHE / target / "rddc-sidecar"
    if not built.is_file() or _sha256(built) != BINARY_SHA256[target]:
        _build(target, built)
        if (digest := _sha256(built)) != BINARY_SHA256[target]:
            raise RuntimeError(
                f"the {target} validator built from {SHA} has sha256 {digest}, but"
                f" BINARY_SHA256 has {BINARY_SHA256[target]}"
            )
    return built


def _build(target: str, built: Path) -> None:
    """Builds the validator for target with Docker, then moves it to built."""
    built.parent.mkdir(parents=True, exist_ok=True)
    partial = f".rddc-sidecar-{os.getpid()}"
    # The container runs as root, and --rm deletes it with cargo's build tree. Only the binary is
    # copied out, under a temporary name and owned by the user who runs this module; the rename
    # then publishes it whole, so an interrupted build leaves no partial binary at built
    copy_out = (
        f" && install -o {os.getuid()} -g {os.getgid()}"
        f" /tmp/target/{target}/release/rddc-sidecar /out/{partial}"
    )
    subprocess.run(
        [
            "docker", "run", "--rm",
            "-v", f"{source()}:/src:ro",
            "-v", f"{built.parent}:/out",
            "-e", "CARGO_TARGET_DIR=/tmp/target",
            "-w", "/src",
            _BUILDER, "sh", "-c",
            f"cargo zigbuild --release --locked -p rddc-sidecar --target {target}" + copy_out,
        ],
        check=True,
    )  # fmt: skip
    os.replace(built.parent / partial, built)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def data_files(out: Path) -> Path:
    """
    Writes the schema and the class table into out on every call, so they always match this
    module's code, and returns out.
    """
    out.mkdir(parents=True, exist_ok=True)
    schema_dir = source() / _SCHEMA_DIR
    table = class_table(
        schema(), yaml.safe_load((schema_dir / "data.yaml").read_text()), model_ref()
    )
    _write(out / "rddc_sidecar.schema.json", (schema_dir / "rddc_sidecar.schema.json").read_bytes())
    _write(out / "rddc_classes.json", (json.dumps(table, indent=2) + "\n").encode())
    return out


def _write(path: Path, data: bytes) -> None:
    """Writes path whole: a reader sees either its earlier content or data, never a part."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False) as f:
        f.write(data)
    # NamedTemporaryFile makes it 0600, and a Lambda runs as a user other than the bundle's owner
    os.chmod(f.name, 0o644)
    os.replace(f.name, path)


def prepare_files(target: str) -> Path:
    """
    CACHE/<target>/, which holds what receipt.py reads: the validator for target, the schema
    and the class table.
    """
    binary(target)
    return data_files(CACHE / target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Fetch rddc-sidecar at SHA, build its validator, and write the files that"
        " receipt.py reads"
    )
    parser.add_argument("--target", help="a Rust target (default: this machine's Linux target)")
    print(prepare_files(parser.parse_args().target or linux_target()))
