"""
A bucket's data manager's two consents, each a task saved with their own Synapse credentials
(SYNAPSE_AUTH_TOKEN, else ~/.synapseConfig), since Synapse refuses a task's runAsPrincipalId from a
run's token:

    pip install synapseclient pyyaml jsonschema
    python tools/data_manager.py --env poc --bucket <bucket_name> apply
    python tools/data_manager.py --env poc --bucket <bucket_name> upload-task

apply: the bucket's config task in the environment's control_project_id (config/synapse/{env}.yaml),
    an External Execution task of rapid-infra-apply whose dataType, config:<bucket_name>, names
    the bucket. Then a run of it, which Synapse sends to the apply executor, and which this
    prints. Run it again after each change to the bucket's config.
upload-task: once the apply run has set up the project, its Upload Task, which the intake
    executor runs: on the project's storage location and folders, found by their names, and with
    the project's config. Its heartbeatSeconds (UPLOAD_HEARTBEAT_SECONDS) outlasts a run waiting
    for Sync slots, and its onErrorNotifyPrincipalId, whom Synapse messages with the run-as user
    when a run needs attention, is the first principal of the project's notify.failure, teams
    first. Prints the task, whose ID contributors submit to (tools/contribute.py).

Each saves a new task, or updates the one of the same dataType in its project, run as the user
who runs this, who must be the bucket's data_manager_id. The Synapse stack is the environment's
SYNAPSE.endpoint (config/aws/{env}.yaml).
"""

import argparse
import json
import os
import sys
from pathlib import Path

import synapseclient
from synapseclient.operations import find_entity_id

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.synapse_template import (  # noqa: E402
    DATA_FOLDER,
    DEFAULT_SUBMISSIONS_FOLDER,
    REPORT_FOLDER,
    ids,
    load_template,
    parse_ref,
)
from src.utils import load_context_config  # noqa: E402

EXECUTION = "org.sagebionetworks.repo.model.curation.execution."
INSTRUCTIONS = (
    "Upload each batch's files to its folder of the bucket with STS credentials from the sts "
    "folder, then submit its sidecar."
)
# The Upload Task's heartbeatSeconds, in Synapse's 600 to 86400. A run whose Map batches all wait
# for Sync slots that other runs hold reports nothing until a batch starts or THROTTLE_RETRY
# (infra/executor.py) gives up, about 31 minutes, after up to 4 minutes of quiet before them
# (task_run.HEARTBEAT_SECONDS). Synapse's default 600 would revoke the queued run's tokens first,
# so the run would end with no report
UPLOAD_HEARTBEAT_SECONDS = 2700


def config_task(control_project_id: str, bucket_name: str, run_as: int) -> dict:
    return {
        "projectId": control_project_id,
        "dataType": f"config:{bucket_name}",
        "instructions": f"Set up the Synapse project of {bucket_name} from its config.",
        "taskProperties": {
            "concreteType": EXECUTION + "ExternalExecutionTaskProperties",
            "executorId": "rapid-infra-apply",
            "runAsPrincipalId": run_as,
        },
    }


def upload_task(syn, project: dict, source_id: str, run_as: int) -> dict:
    project_id = find_entity_id(project["name"], None, synapse_client=syn)
    if project_id is None:
        sys.exit(f"No project '{project['name']}': run apply first")

    def folder(name):
        return find_entity_id(name, project_id, synapse_client=syn)

    # The project's only upload destination: apply's location on the bucket, without STS
    [location_id] = syn.restGET(f"/projectSettings/{project_id}/type/upload")["locations"]
    properties = {
        "concreteType": EXECUTION + "UploadTaskProperties",
        "sourceId": source_id,
        "dataStorageLocationId": location_id,
        "dataFolderId": folder(DATA_FOLDER),
        "submissionsFolderId": folder(
            project.get("submissions_folder", DEFAULT_SUBMISSIONS_FOLDER)
        ),
        "reportFolderId": folder(REPORT_FOLDER),
        "sidecarSchemaId": project["sidecar_schema_id"],
        "executorId": "rapid-intake",
        "runAsPrincipalId": run_as,
        "heartbeatSeconds": UPLOAD_HEARTBEAT_SECONDS,
    }
    # A run that needs attention has lost its tokens, so rapid-infra cannot message its failure
    # list: Synapse messages this one principal of it, as the run-as user
    failure = ids((project.get("notify") or {}).get("failure") or {})
    if failure:
        properties["onErrorNotifyPrincipalId"] = str(failure[0])
    # Synapse refuses a submission that accepts another version of the attestation text
    if project.get("attestation_text_version"):
        properties["attestationTextVersion"] = project["attestation_text_version"]
    next_task = project.get("next_task_template")
    if next_task:
        properties["nextTaskTemplate"] = {
            "dataType": next_task["data_type"],
            "executorId": next_task["executor_id"],
            "assigneePrincipalId": next_task.get("assignee"),
        }
    return {
        "projectId": project_id,
        "dataType": f"upload:{source_id}",
        "instructions": INSTRUCTIONS,
        "assigneePrincipalId": project.get("assignee"),
        "taskProperties": properties,
    }


def save(syn, task: dict) -> dict:
    """The task saved: new, or as an update of its project's task of the same dataType."""
    request, found = {"projectId": task["projectId"]}, []
    while not found:
        page = syn.restPOST("/curation/task/list", body=json.dumps(request))
        found = [t for t in page.get("page", []) if t["dataType"] == task["dataType"]]
        if "nextPageToken" not in page:
            break
        request["nextPageToken"] = page["nextPageToken"]
    if not found:
        return syn.restPOST("/curation/task", body=json.dumps(task))
    # The task as Synapse has it carries its etag
    current = syn.restGET(f"/curation/task/{found[0]['taskId']}")
    return syn.restPUT(f"/curation/task/{current['taskId']}", body=json.dumps({**current, **task}))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--env", required=True, help="the environment")
    parser.add_argument("--bucket", required=True, help="the bucket's bucket_name")
    parser.add_argument("task", choices=["apply", "upload-task"])
    args = parser.parse_args(argv)
    config = load_context_config(args.env, config_dir=str(ROOT / "config/aws"))
    template = load_template(ROOT / f"config/synapse/{args.env}.yaml")
    [bucket] = [b for b in config["BUCKETS"] if b["bucket_name"] == args.bucket]
    [project] = [p for p in template["projects"] if parse_ref(p["bucket"]).bucket == args.bucket]
    if args.task == "apply" and not template.get("control_project_id"):
        sys.exit(
            f"config/synapse/{args.env}.yaml has no control_project_id: the Synapse project that "
            "holds the environment's config tasks, which apply saves the bucket's in"
        )

    endpoint = config["SYNAPSE"]["endpoint"]
    syn = synapseclient.Synapse(
        repoEndpoint=f"{endpoint}/repo/v1",
        authEndpoint=f"{endpoint}/auth/v1",
        fileHandleEndpoint=f"{endpoint}/file/v1",
    )
    # An exported SYNAPSE_AUTH_TOKEN wins: synapseclient would otherwise use ~/.synapseConfig
    syn.login(authToken=os.environ.get("SYNAPSE_AUTH_TOKEN"))
    run_as = int(syn.restGET("/userProfile")["ownerId"])
    if str(run_as) != bucket["data_manager_id"]:
        sys.exit(f"Only {args.bucket}'s data manager, {bucket['data_manager_id']}, may consent")

    if args.task == "apply":
        task = save(syn, config_task(template["control_project_id"], args.bucket, run_as))
        print(json.dumps(syn.restPOST(f"/curation/task/{task['taskId']}/run", body=None)))
    else:
        print(json.dumps(save(syn, upload_task(syn, project, bucket["source_id"], run_as))))


if __name__ == "__main__":
    main()
