"""
Copy the RDDC sidecar schema into the Prepare Lambda from an rddc-model clone, at the clone's
HEAD commit:

    pip install pyyaml
    python tools/copy_rddc_schema.py --rddc-model ../rddc-model

Writes src/lambda_prepare/rddc_sidecar.schema.json byte for byte, and
src/lambda_prepare/rddc_classes.json: the facts the JSON Schema leaves out (data.yaml's class
annotations) for each concrete file class, keyed by its additionalType, with the commit's SHA.
Run it only to move to a new rddc-model commit, then update the SHA in prepare.py and the README.
"""

import argparse
import json
import subprocess
from pathlib import Path

import yaml

OUT = Path(__file__).resolve().parents[1] / "src" / "lambda_prepare"
SCHEMA = "schema/generated/rddc_sidecar.schema.json"
FLAGS = [
    "containsDates",
    "containsSubStateGeography",
    "containsFreeText",
    "containsBiometricIdentifiers",
]


def git(clone, *args) -> bytes:
    return subprocess.run(["git", "-C", str(clone), *args], check=True, capture_output=True).stdout


def class_table(schema: dict, data: dict, sha: str) -> dict:
    """Modality, sensitivity and file set class of each file class the schema accepts."""
    classes = {}
    for ref in schema["properties"]["distribution"]["items"]["anyOf"]:
        name = ref["$ref"].rsplit("/", 1)[1]
        props = schema["$defs"][name]["properties"]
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
    return {"rddcModelSha": sha, "fileClasses": dict(sorted(classes.items()))}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--rddc-model", required=True, help="path to an rddc-model clone")
    args = parser.parse_args()

    sha = git(args.rddc_model, "rev-parse", "HEAD").decode().strip()
    schema = git(args.rddc_model, "show", f"{sha}:{SCHEMA}")
    data = yaml.safe_load(git(args.rddc_model, "show", f"{sha}:schema/data.yaml"))
    (OUT / "rddc_sidecar.schema.json").write_bytes(schema)
    table = class_table(json.loads(schema), data, sha)
    (OUT / "rddc_classes.json").write_text(json.dumps(table, indent=2) + "\n")
    print(f"Copied rddc-model {sha}; record this SHA in prepare.py and the README")


if __name__ == "__main__":
    main()
