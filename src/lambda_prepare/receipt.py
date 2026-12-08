"""
The RDDC model's own validator, rddc-sidecar, checks each sidecar against its JSON Schema and
against the model rules that JSON Schema cannot express. Its files come from the commit that
src/rddc_sidecar.py pins: the binary, the schema it bundles (rddc_sidecar.schema.json, which
gives each file class's fields) and the class table (rddc_classes.json: each file class's
modality and sensitivity). Bundling puts them beside this module; RDDC_FILES names another
directory that has them.
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

SIDECAR_SUFFIX = "_sidecar.json"

_RDDC_FILES = Path(os.environ.get("RDDC_FILES") or Path(__file__).parent)
VALIDATOR = _RDDC_FILES / "rddc-sidecar"
SCHEMA = json.loads((_RDDC_FILES / "rddc_sidecar.schema.json").read_text())
# Only the pinned schema's own version is accepted
SUPPORTED_VERSION = SCHEMA["version"]
# {"rddcSidecarSha", "rddcModelRef", "fileClasses"}
CLASS_TABLE = json.loads((_RDDC_FILES / "rddc_classes.json").read_text())


def validator_errors(body: bytes) -> list:
    """
    The errors rddc-sidecar's validator finds in the sidecar's uploaded bytes: its JSON Schema
    and its model rules, without the files (Prepare reads none) or the source descriptor. The
    validator's findings name rules and JSON pointers, never data values. It runs with an empty
    environment, so it gets none of the Lambda's AWS credentials.
    """
    with tempfile.NamedTemporaryFile(suffix=SIDECAR_SUFFIX) as sidecar:
        sidecar.write(body)
        sidecar.flush()
        return _errors(
            subprocess.run(
                [str(VALIDATOR), "validate", sidecar.name, "--no-data", "--format", "json"],
                capture_output=True,
                text=True,
                env={},
            )
        )


def _errors(result: subprocess.CompletedProcess) -> list:
    """
    The error findings of one validator run. Warnings do not reject a batch and are left out.
    Exit status 0 means no errors and 1 means errors; any other (2: a usage or I/O failure,
    101: a panic) is a failure of the validator itself.
    """
    if result.returncode not in (0, 1):
        raise RuntimeError(f"rddc-sidecar exited {result.returncode}: {result.stderr.strip()}")
    return [
        f"{f['rule']} at `{f['path'] or '/'}`: {f['message']}"
        for f in json.loads(result.stdout)["findings"]
        if f["severity"] == "error"
    ]
