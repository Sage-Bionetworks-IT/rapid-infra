"""
Contribute the mock FHIR dataset to the dev provider project with contribute.py. Each run is a
batch of its own, <source_id>/<timestamp>/ in dev's bucket, so runs never clash.

    pip install synapseclient boto3
    export SYNAPSE_AUTH_TOKEN=<personal access token>
    python tools/contribute_mock_data.py
"""

import datetime
import json
import sys
import tempfile
from pathlib import Path

import synapseclient
import synapseutils
from contribute import contribute

PROJECT = "RAPID dev provider examples"  # config/synapse/dev.yaml's project
SERVICE_ACCOUNT = "3631461"  # config/aws/dev.yaml's service account, which creates the project
BUCKET = "rapid-dev-provider-example"  # config/aws/dev.yaml's bucket
SOURCE_ID = "example-source-dev"  # its source_id, which each of its sidecars names
CONTRIBUTOR_ID = "example-contributor-dev"  # its contributor_id, which each of its sidecars names
FOLDERS = ["syn78593045", "syn78593053", "syn78593202"]  # docs/, fhir/, model/
FILES = ["syn78592994", "syn78592993", "syn78813627"]  # manifest.json, manifest.sig, sidecar.json


def main():
    # 1. Log in, and find the dev project's `sts` folder
    syn = synapseclient.Synapse()
    syn.login()
    run = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    project_id = syn.findEntityId(PROJECT)
    if not project_id or syn.get(project_id).createdBy != SERVICE_ACCOUNT:
        sys.exit(f"Synapse has no project {PROJECT!r} that the dev deploy made")
    sts_folder_id = syn.findEntityId("sts", parent=project_id)

    with tempfile.TemporaryDirectory() as tmp:
        local_dir = Path(tmp)

        # 2. Download the dataset: each folder into a subfolder of the same name, the files at
        #    the top, matching the paths in manifest.json
        for folder_id in FOLDERS:
            name = syn.get(folder_id, downloadFile=False).name
            synapseutils.syncFromSynapse(
                syn, folder_id, path=str(local_dir / name), manifest="suppress"
            )
            # synapseclient 4.15 writes a manifest.csv even with manifest="suppress"
            (local_dir / name / "manifest.csv").unlink(missing_ok=True)
        for file_id in FILES:
            syn.get(file_id, downloadLocation=tmp)

        # 3. Make the dataset's sidecar.json this run's batch's _sidecar.json, then upload the
        #    batch, the sidecar last
        sidecar = json.loads((local_dir / "sidecar.json").read_text())
        sidecar.update(
            sourceId=SOURCE_ID,
            contributorId=CONTRIBUTOR_ID,
            batchId=run,
            url=f"s3://{BUCKET}/{SOURCE_ID}/{run}/",
        )
        (local_dir / "_sidecar.json").write_text(json.dumps(sidecar, indent=2))
        (local_dir / "sidecar.json").unlink()
        contribute(syn, sts_folder_id, local_dir, f"{SOURCE_ID}/{run}")


if __name__ == "__main__":
    main()
