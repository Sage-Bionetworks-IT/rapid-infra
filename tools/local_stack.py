"""
The local environment (docs/develop/local.md): rapid-infra's executors on a synapse-in-a-box
sandbox with `./sandbox.sh lambda on`, whose LocalStack runs the functions and whose AWS emulator
every other service, invoked by the sandbox's Synapse. SYNAPSE_LOCAL_ADMIN_BASIC_AUTH is the
sandbox's admin:<build/admin-secret>.

    python tools/local_stack.py up       setup, `pulumi up --stack local`, register, project,
                                          then the Upload Task as the data manager; safe to run
                                          again
    python tools/local_stack.py verify   a batch the contributor submits to the Upload Task
                                          completes SUCCEEDED, and so does the QC run it chains
                                          to; the contributor reads both runs, the report and
                                          the files
    python tools/local_stack.py down     `pulumi destroy --stack local`, the project and the
                                          registrations, then clears .local/

and up's steps one by one:

    python tools/local_stack.py setup    verified OAuth clients and their secrets, the sidecar
                                          schema, the Pulumi state bucket and key; writes
                                          config/aws/local.yaml and config/synapse/local.yaml
    (cd infra && pulumi up --stack local)
                                          deploys the executors to the sandbox
    python tools/local_stack.py register writes each executor client's exchange policy as ACT,
                                          then registers the executors with Synapse, at the
                                          local stack's localhost URLs
    python tools/local_stack.py project  creates the provider's project and folders as its data
                                          manager, which the apply executor does on AWS (it is
                                          an image, and the sandbox's LocalStack has no ECR)

Every step sets LOCAL_ENV for itself and its commands, so it reaches only the sandbox and the
local Pulumi state.

Everything is fake and local: the account 000000000000 and the keys `test`, and users that setup
makes in the local Synapse. Their tokens and passwords and the clients' secrets go to
.local/state.json (mode 0600, gitignored), never to a config file. synapse-web-monorepo's
recording reads that file too (its RAPID_DEMO_STATE): the users by role, the clients and
executors as intake and cirro, the sidecar schema, and the project and its folders.
"""

import argparse
import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import boto3
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENV = "local"
PREFIX = f"rapid-{ENV}"
ACCOUNT = "000000000000"
# The local stack's own URL; its functions reach it on the Docker network instead
SYNAPSE = "http://localhost:8080/services-repository-develop-SNAPSHOT"
# Its web client, at 127.0.0.1, where the sandbox's sign-in site sends people back
WEB = "http://127.0.0.1:8888"
SYNAPSE_FROM_FUNCTIONS = "http://backend:8080/services-repository-develop-SNAPSHOT"
# Where the local Synapse reaches a LocalStack function URL: its front door's route to LocalStack
LAMBDA_URL = "http://localhost:8082/lambda-url/{url_id}/"
# The AWS emulator, every service but Lambda's (infra/Pulumi.local.yaml)
LOCALSTACK = "http://localhost:4566"
# The bootstrap admin's basic credentials: the sandbox makes its own secret, never admin:admin
ADMIN_BASIC_AUTH = os.environ.get("SYNAPSE_LOCAL_ADMIN_BASIC_AUTH", "admin:admin")
BUCKET = f"{PREFIX}-provider"
SOURCE_ID, CONTRIBUTOR_ID = "example-source-local", "example-contributor-local"
SIDECAR_SCHEMA = "rapid.local-Sidecar-1.1.0"
ACT_TEAM_ID = "464532"
UPLOAD = "org.sagebionetworks.repo.model.curation.execution.UploadTaskProperties"
EXTERNAL = "org.sagebionetworks.repo.model.curation.execution.ExternalExecutionTaskProperties"
# Each executor client's exchange policy, which ACT writes before the registration
# (docs/develop/deploy.md#register-the-executors), and which alone holds its scopes: reporting and
# completing a run take view and modify, and the stub reads no file. allowRefresh is false since
# nothing refreshes a run's access token, so a refresh token in the run's secret would only be one
# more token to leak; the intake's access token outlasts the longest run, SYNC.run_timeout_hours
EXCHANGE_POLICIES = {
    "intake": {
        "maxScopes": ["view", "download", "modify"],
        "subjectTokenLifetimeSeconds": 300,
        "accessTokenLifetimeSeconds": 25 * 3600,
        "allowRefresh": False,
        "maxDelegationLifetimeSeconds": 25 * 3600,
        "allowExecutionConsent": True,
    },
    "cirro": {
        "maxScopes": ["view", "modify"],
        "subjectTokenLifetimeSeconds": 300,
        "accessTokenLifetimeSeconds": 3600,
        "allowRefresh": False,
        "maxDelegationLifetimeSeconds": 3600,
        "allowExecutionConsent": True,
    },
}
STATE = ROOT / ".local/state.json"
# The project's attestation_text_version (config/synapse/local.yaml), which verify accepts
ATTESTATION = "intake-attestation-v1"
# The sandbox's fake keys, the state bucket that setup makes, and the empty passphrase of
# infra/Pulumi.local.yaml, which holds no secret
LOCAL_ENV = {
    "AWS_ACCESS_KEY_ID": "test",
    "AWS_SECRET_ACCESS_KEY": "test",
    "AWS_REGION": "us-east-1",
    "AWS_ENDPOINT_URL": LOCALSTACK,
    # S3 Control calls go to <account ID>.<the endpoint's host>, a name that only LocalStack's
    # wildcard domain resolves
    "AWS_ENDPOINT_URL_S3_CONTROL": "http://localhost.localstack.cloud:4566",
    "PULUMI_BACKEND_URL": f"s3://{PREFIX}-pulumi-state-{ACCOUNT}/aws?region=us-east-1&use_path_style=true",
    "PULUMI_CONFIG_PASSPHRASE": "",
}
# The state file's names of the users (their roles in create_users()) and of the executors
ROLES = {"dm": "dataManager", "contributor": "contributor", "act": "act"}
EXECUTORS = {
    "intake": {
        "executorId": "rapid-intake",
        "description": "Registers a contributor's batch (rapid-infra, local)",
    },
    "cirro": {
        "executorId": "cirro-qc-stub",
        "description": "QC on Cirro (rapid-infra's stub, local)",
    },
}


class Synapse:
    """
    One caller of the local Synapse: a bearer token, or none for the bootstrap admin's basic
    credentials.
    """

    def __init__(self, token=None):
        self.token = token

    def call(self, method, path, body=None, query=""):
        if self.token:
            auth = "Bearer " + self.token
        else:
            auth = "Basic " + base64.b64encode(ADMIN_BASIC_AUTH.encode()).decode()
        request = urllib.request.Request(
            f"{SYNAPSE}{path}{query}",
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            status, text = response.status, response.read()
        return status, (json.loads(text) if text else None)

    def get(self, path, query=""):
        return self.call("GET", path, query=query)[1]

    def post(self, path, body=None):
        return self.call("POST", path, body)[1]

    def put(self, path, body=None, query=""):
        return self.call("PUT", path, body, query)[1]


def create_users():
    """
    The local Synapse's users by role, each {"userName", "userId", "accessToken", "password"}:
    admin, act (a member of the ACT), dataManager and contributor, certified. Made with the
    bootstrap admin's basic credentials (ADMIN_BASIC_AUTH) when missing.
    """
    root = Synapse(Synapse().get("/repo/v1/admin/user/1/token")["accessToken"])
    users = {"admin": {"userName": "admin", "userId": "1", "accessToken": root.token}}
    for state_name, role in ROLES.items():
        name = f"rapid-local-{state_name}"
        # Known only when this call creates the user; setup keeps an earlier run's
        password = None
        try:
            principal_id = root.post(
                "/repo/v1/principal/alias", {"alias": name, "type": "USER_NAME"}
            )["principalId"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            password = "Aa1!" + secrets.token_hex(12)
            root.post(
                "/repo/v1/admin/user",
                {
                    "email": f"{name}@example.org",
                    "username": name,
                    "password": password,
                    "tou": True,
                },
            )
            principal_id = root.post(
                "/repo/v1/principal/alias", {"alias": name, "type": "USER_NAME"}
            )["principalId"]
        root.put(
            f"/repo/v1/admin/user/{principal_id}/certificationStatus", query="?isCertified=true"
        )
        token = Synapse().get(f"/repo/v1/admin/user/{principal_id}/token")["accessToken"]
        users[role] = {
            "userName": name,
            "userId": str(principal_id),
            "accessToken": token,
            "password": password,
        }
    root.put(f"/repo/v1/team/{ACT_TEAM_ID}/member/{users['act']['userId']}")
    return users


def aws(service):
    return boto3.client(
        service,
        endpoint_url=LOCALSTACK,
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def verified_client(admin, owner, name, earlier=None):
    """
    The owner's verified OAuth client, with its secret: the earlier one, if Synapse still has it,
    since an executor's client never changes; else a new one.
    """
    if earlier:
        try:
            owner.get(f"/auth/v1/oauth2/client/{earlier['client_id']}")
            return earlier
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    client = owner.post(
        "/auth/v1/oauth2/client",
        {"client_name": name, "redirect_uris": ["https://executor.example.org/callback"]},
    )
    admin.put(
        f"/repo/v1/admin/oauth2/client/{client['client_id']}/verified",
        query=f"?status=true&etag={client['etag']}",
    )
    secret = owner.post(f"/auth/v1/oauth2/client/secret/{client['client_id']}")["client_secret"]
    return {"client_id": client["client_id"], "client_secret": secret}


def sidecar_schema(dm):
    """
    A permissive sidecar schema: rapid-infra's Prepare validates the full RDDC sidecar itself. Its
    per-file arrays are declared with items, so Synapse validates them an entry at a time and a
    sidecar may hold more than the 1 MiB that Synapse validates whole.
    """
    try:
        dm.get(f"/repo/v1/schema/type/registered/{SIDECAR_SCHEMA}")
        return
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    organization = SIDECAR_SCHEMA.split("-")[0]
    try:
        dm.post("/repo/v1/schema/organization", {"organizationName": organization})
    except urllib.error.HTTPError as e:
        if e.code != 400:  # it exists already
            raise
    token = dm.post(
        "/repo/v1/schema/type/create/async/start",
        {
            "concreteType": "org.sagebionetworks.repo.model.schema.CreateSchemaRequest",
            "schema": {
                "$id": SIDECAR_SCHEMA,
                "type": "object",
                "required": ["batchId"],
                "properties": {
                    "batchId": {"type": "string"},
                    "distribution": {"type": "array", "items": {"type": "object"}},
                    "subjects": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
    )["token"]
    for _ in range(60):
        status, _body = dm.call("GET", f"/repo/v1/schema/type/create/async/get/{token}")
        if status != 202:
            return
        time.sleep(1)
    raise TimeoutError("the sidecar schema was not created")


def write_private(path, data):
    path.parent.mkdir(exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f, indent=2)


def local_configs(users: dict, clients: dict) -> tuple[dict, dict]:
    """
    The local stack's AWS config and Synapse template, for these users ({name: {"id"}}) and
    executor clients ({name: {"client_id"}}).
    """
    contributor = int(users["contributor"]["id"])
    aws_config = {
        "AWS_ACCOUNT": ACCOUNT,
        "SYNAPSE": {
            "endpoint": SYNAPSE,
            "api_url": SYNAPSE_FROM_FUNCTIONS,
            "web_url": WEB,
            "aws_account_ids": [ACCOUNT],
            "executors": {
                EXECUTORS[name]["executorId"]: {"client_id": c["client_id"]}
                for name, c in clients.items()
            },
        },
        "TELEMETRY": {"enabled": False},
        "BUCKETS": [
            {
                "bucket_name": BUCKET,
                "data_manager_id": users["dm"]["id"],
                "source_id": SOURCE_ID,
                "contributor_id": CONTRIBUTOR_ID,
            }
        ],
    }
    template = {
        "projects": [
            {
                "name": f"RAPID local provider {users['dm']['id']}",
                "bucket": f"$ref.BucketName.{BUCKET}",
                "sidecar_schema_id": SIDECAR_SCHEMA,
                # The contributor submits, and reads its runs' reports (_folder_grants())
                "assignee": users["contributor"]["id"],
                "attestation_text_version": ATTESTATION,
                "next_task_template": {
                    "data_type": "qc:${sourceId}:${batchId}",
                    "executor_id": "cirro-qc-stub",
                },
                # Synapse shows a task's runs to a principal that can read its project
                "project_acl": {"view": {"user_ids": [contributor]}},
                "sts_acl": {"edit_delete": {"user_ids": [contributor]}},
            }
        ]
    }
    return aws_config, template


def setup(_args):
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    by_role = create_users()
    users = {
        name: {
            "id": str(by_role[role]["userId"]),
            "username": by_role[role]["userName"],
            "token": by_role[role]["accessToken"],
            # A user an earlier setup made keeps the password it saved; None if none did
            "password": by_role[role]["password"]
            or state.get("users", {}).get(name, {}).get("password"),
        }
        for name, role in ROLES.items()
    }
    root = Synapse(by_role["admin"]["accessToken"])
    dm = Synapse(users["dm"]["token"])
    earlier = state.get("clients", {})
    clients = {
        name: verified_client(
            root, dm, f"{PREFIX}-{e['executorId']}-{secrets.token_hex(3)}", earlier.get(name)
        )
        for name, e in EXECUTORS.items()
    }
    sidecar_schema(dm)

    # The state bucket that infra/state.yaml makes on AWS, versioned as there
    s3, sm = aws("s3"), aws("secretsmanager")
    state_bucket = f"{PREFIX}-pulumi-state-{ACCOUNT}"
    s3.create_bucket(Bucket=state_bucket)
    s3.put_bucket_versioning(Bucket=state_bucket, VersioningConfiguration={"Status": "Enabled"})
    # Each executor's client secret, which its front door reads ({prefix}/executor/{executorId})
    for executor_name, client in clients.items():
        name = f"{PREFIX}/executor/{EXECUTORS[executor_name]['executorId']}"
        try:
            sm.create_secret(Name=name, SecretString=client["client_secret"])
        except sm.exceptions.ResourceExistsException:
            sm.put_secret_value(SecretId=name, SecretString=client["client_secret"])

    schema = "# yaml-language-server: $schema=../../schema/rapid-config.schema.json#/definitions/"
    note = "# Written by tools/local_stack.py setup for this machine's local stack (docs/develop/local.md)\n"
    aws_config, template = local_configs(users, clients)
    for path, kind, config in (
        ("config/aws/local.yaml", "AwsEnvConfig", aws_config),
        ("config/synapse/local.yaml", "SynapseTemplate", template),
    ):
        (ROOT / path).write_text(
            f"{schema}{kind}\n{note}" + yaml.safe_dump(config, sort_keys=False)
        )
    write_private(
        STATE,
        {
            "users": users,
            "clients": clients,
            "executors": EXECUTORS,
            "sidecarSchemaId": SIDECAR_SCHEMA,
        },
    )
    print(
        f"data manager {users['dm']['id']}, contributor {users['contributor']['id']}, ACT {users['act']['id']}"
    )
    print("wrote config/aws/local.yaml, config/synapse/local.yaml and .local/state.json")


def outputs(check=True) -> dict:
    """The local Pulumi stack's outputs; {} for a stack with none, unless check."""
    out = subprocess.run(
        ["pulumi", "stack", "output", "--json", "--stack", ENV],
        cwd=ROOT / "infra",
        check=check,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out or "{}")


def register(_args):
    state = json.loads(STATE.read_text())
    stack = outputs()

    def local_url(function_url):
        return LAMBDA_URL.format(url_id=function_url.split("//")[1].split(".")[0])

    registrations = {
        "intake": {
            **EXECUTORS["intake"],
            "oauthClientId": state["clients"]["intake"]["client_id"],
            "endpointUrl": local_url(stack["invokeUrl"]),
            "supportedTaskProperties": [UPLOAD],
        },
        "cirro": {
            **EXECUTORS["cirro"],
            "oauthClientId": state["clients"]["cirro"]["client_id"],
            "launch": {"launchUrl": local_url(stack["cirroStubUrl"]), "pipelineId": "qc-local"},
            "supportedTaskProperties": [EXTERNAL],
        },
    }
    _register(Synapse(state["users"]["act"]["token"]), registrations)
    write_private(STATE, {**state, "executors": registrations})


def _register(act, registrations: dict) -> None:
    """
    As ACT, each executor client's exchange policy (EXCHANGE_POLICIES), then its registration:
    Synapse registers no executor whose client has no policy.
    """
    for name, registration in registrations.items():
        policy_path = f"/auth/v1/oauth2/client/{registration['oauthClientId']}/exchangePolicy"
        policy = dict(EXCHANGE_POLICIES[name])
        try:
            # A replace carries the current policy's etag, a create none
            policy["etag"] = act.get(policy_path)["etag"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        act.put(policy_path, policy)
        path = f"/repo/v1/curation/executor/{registration['executorId']}"
        try:
            act.get(path)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            act.post("/repo/v1/curation/executor", registration)
        else:
            act.put(path, registration)
        print(f"registered {registration['executorId']}")


def project_stack():
    """The Pulumi stack, in .local/, of the provider's project (src/synapse_stack.py)."""
    import synapseformation.providers

    if not hasattr(synapseformation.providers, "ENDPOINT_ENV_VAR"):
        sys.exit(
            "This synapseformation ignores SYNAPSEFORMATION_ENDPOINT, so it would send the data "
            "manager's token to production Synapse: install requirements.txt's"
        )
    from src import synapse_stack
    from src.synapse_template import compile_projects, load_template
    from src.utils import load_context_config

    config = load_context_config(ENV, config_dir=str(ROOT / "config/aws"))
    compiled = compile_projects(
        load_template(ROOT / f"config/synapse/{ENV}.yaml"), config["BUCKETS"]
    )
    (ROOT / ".local/synapseformation").mkdir(parents=True, exist_ok=True)
    # Not the infra stack's state bucket: LOCAL_ENV's passphrase, which encrypts nothing here
    return synapse_stack.stack(
        ENV,
        BUCKET,
        compiled[BUCKET]["template"],
        endpoint=SYNAPSE,
        backend_url=f"file://{ROOT / '.local/synapseformation'}",
        secrets_provider="passphrase",
    )


def project(_args):
    from src import synapse_stack

    state = json.loads(STATE.read_text())
    result = synapse_stack.apply(project_stack(), state["users"]["dm"]["token"], SYNAPSE)
    ids = {name: output.value for name, output in result.outputs.items()}
    folders = {
        "data": ids["data_folder"],
        "submissions": ids["submissions_folder"],
        "reports": ids["report_folder"],
        "sts": ids["sts_folder"],
    }
    write_private(STATE, {**state, "projectId": ids["project"], "folders": folders})
    print(f"project {ids['project']}, folders {folders}: {result.summary.resource_changes}")


def pulumi(*args):
    subprocess.run(
        ["pulumi", *args, "--stack", ENV, "--non-interactive"], cwd=ROOT / "infra", check=True
    )


def synapse_client(token):
    import synapseclient

    syn = synapseclient.Synapse(
        repoEndpoint=f"{SYNAPSE}/repo/v1",
        authEndpoint=f"{SYNAPSE}/auth/v1",
        fileHandleEndpoint=f"{SYNAPSE}/file/v1",
        skip_checks=True,
        silent=True,
    )
    syn.login(authToken=token, silent=True)
    return syn


def up(args):
    setup(args)
    pulumi("stack", "select", "--create", "--secrets-provider", "passphrase")
    pulumi("up", "--yes", "--skip-preview")
    register(args)
    project(args)
    # The data manager's consent, which tools/data_manager.py saves on AWS
    import data_manager

    from src.synapse_template import load_template

    state = json.loads(STATE.read_text())
    [template] = load_template(ROOT / f"config/synapse/{ENV}.yaml")["projects"]
    syn = synapse_client(state["users"]["dm"]["token"])
    task = data_manager.save(
        syn, data_manager.upload_task(syn, template, SOURCE_ID, int(state["users"]["dm"]["id"]))
    )
    write_private(STATE, {**state, "uploadTaskId": task["taskId"]})
    print(f"Upload Task {task['taskId']}")


def follow(reader, task_id, run_id):
    """The run once it completes, printing each state, outcome and message it passes through."""
    seen = None
    for _ in range(600):
        run = reader.get(f"/repo/v1/curation/task/{task_id}/run/{run_id}")["run"]
        now = (run["state"], run.get("outcome"), run.get("message"))
        if now != seen:
            print(f"run {run_id}: {' '.join(str(part) for part in now if part)}")
            seen = now
        if run["state"] == "COMPLETED":
            return run
        if run["state"] == "NEEDS_ATTENTION":
            sys.exit(f"run {run_id} needs attention: {run.get('message')}")
        time.sleep(1)
    sys.exit(f"run {run_id} did not complete in 10 minutes")


def chained_run(reader, project_id, data_type):
    """(taskId, runId) of the task the run chained to, of that dataType, once its run starts."""
    for _ in range(60):
        tasks = reader.post("/repo/v1/curation/task/list", {"projectId": project_id})
        for task in tasks.get("page", []):
            if task["dataType"] == data_type:
                runs = reader.post(f"/repo/v1/curation/task/{task['taskId']}/run/list", {}).get(
                    "page", []
                )
                if runs:
                    return task["taskId"], runs[0]["runId"]
        time.sleep(1)
    sys.exit(f"no run of a task {data_type}")


def child(reader, parent_id, name):
    """The ID of the parent's child of that name."""
    return reader.post("/repo/v1/entity/child", {"parentId": parent_id, "entityName": name})["id"]


def files_under(reader, folder_id):
    """The names of the files under the folder, at any depth."""
    names, folders = [], [folder_id]
    while folders:
        body = {"parentId": folders.pop(), "includeTypes": ["file", "folder"]}
        while True:
            page = reader.post("/repo/v1/entity/children", body)
            for entity in page["page"]:
                if entity["type"].endswith(".Folder"):
                    folders.append(entity["id"])
                else:
                    names.append(entity["name"])
            if not page.get("nextPageToken"):
                break
            body["nextPageToken"] = page["nextPageToken"]
    return names


def report_text(reader, folders, batch_id):
    """The text of the batch's report, as its RecordSet's CSV downloads."""
    record_set = child(reader, folders["reports"], f"intake-report {SOURCE_ID} {batch_id}")
    # Synapse answers the CSV's presigned URL as text
    where = urllib.request.Request(
        f"{SYNAPSE}/repo/v1/entity/{record_set}/file?redirect=false",
        headers={"Authorization": f"Bearer {reader.token}"},
    )
    with urllib.request.urlopen(where, timeout=30) as response:
        url = response.read().decode()
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode()


def verify(_args):
    from contribute import contribute

    from src.synapse_template import load_template

    state = json.loads(STATE.read_text())
    [project] = load_template(ROOT / f"config/synapse/{ENV}.yaml")["projects"]
    attestation = project["attestation_text_version"]
    batch_id = f"verify-{time.strftime('%Y%m%d-%H%M%S')}"
    # The contributor submits, then reads the runs, the report and the files: what project_acl's
    # view, and the reports folder's download, let them read
    contributor = Synapse(state["users"]["contributor"]["token"])
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools/make_fixtures.py"),
                "--bucket",
                BUCKET,
                "--source-id",
                SOURCE_ID,
                "--contributor-id",
                CONTRIBUTOR_ID,
                "--out",
                f"{out}/fixtures",
                "--batch-id",
                batch_id,
            ],
            check=True,
            capture_output=True,
        )
        syn = synapse_client(state["users"]["contributor"]["token"])
        run = contribute(
            syn, state["folders"]["sts"], state["uploadTaskId"], attestation, f"{out}/fixtures/good"
        )
    intake = follow(contributor, state["uploadTaskId"], run["runId"])
    if intake.get("outcome") != "SUCCEEDED":
        sys.exit(f"run {run['runId']} completed {intake.get('outcome')}")
    rows = report_text(contributor, state["folders"], batch_id).splitlines()[1:]
    batch = child(contributor, child(contributor, state["folders"]["data"], SOURCE_ID), batch_id)
    print(
        f"the report: {len(rows)} rows; the files: {', '.join(sorted(files_under(contributor, batch)))}"
    )
    qc_task, qc_run = chained_run(contributor, state["projectId"], f"qc:{SOURCE_ID}:{batch_id}")
    qc = follow(contributor, qc_task, qc_run)
    if qc.get("outcome") != "SUCCEEDED":
        sys.exit(f"run {qc_run} completed {qc.get('outcome')}")
    print(
        f"OK: batch {batch_id}, run {run['runId']} SUCCEEDED, then QC task {qc_task}'s run {qc_run} SUCCEEDED"
    )


def down(_args):
    stack = outputs(check=False)
    # Buckets with objects are not destroyed: these are the emulator's, so their objects go first
    s3 = aws("s3")
    for bucket in [
        *stack.get("providerBuckets", []),
        stack.get("resultsBucket"),
    ]:
        if bucket:
            for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
                for version in page.get("Versions", []) + page.get("DeleteMarkers", []):
                    s3.delete_object(
                        Bucket=bucket, Key=version["Key"], VersionId=version["VersionId"]
                    )
    pulumi("destroy", "--yes", "--skip-preview")
    if STATE.exists():
        state = json.loads(STATE.read_text())
        if "projectId" in state:
            from src import synapse_stack

            with synapse_stack.as_user(state["users"]["dm"]["token"], SYNAPSE):
                project_stack().destroy(on_output=print)
        act = Synapse(state["users"]["act"]["token"])
        for executor in EXECUTORS.values():
            try:
                act.call("DELETE", f"/repo/v1/curation/executor/{executor['executorId']}")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
    shutil.rmtree(ROOT / ".local", ignore_errors=True)
    print("destroyed the local stack, its project and its registrations, and cleared .local/")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    steps = {
        "up": up,
        "verify": verify,
        "down": down,
        "setup": setup,
        "register": register,
        "project": project,
    }
    parser.add_argument("step", choices=steps)
    args = parser.parse_args(argv)
    os.environ.update(LOCAL_ENV)
    steps[args.step](args)


if __name__ == "__main__":
    main()
