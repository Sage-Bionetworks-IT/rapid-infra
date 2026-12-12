"""
Start an executor run the way Synapse will (INTAKE 10 §4): invoke the Invoke function with
{taskId, runId, subjectToken}, then follow the execution to its end. Until Synapse mints T1 and
invokes executors itself, this stands in for it, and the tester's own Synapse token stands in
for T2 (docs/design/executor-model.md, "Proof of concept").

The token is read from ~/.synapseConfig (or SYNAPSE_AUTH_TOKEN), never from the command line,
and goes only in the invocation, over HTTPS; Invoke writes it to the run's own secret. It is
never printed.

    AWS_PROFILE=dpe-prod-admin python tools/invoke.py --env poc apply-<bucket>
    AWS_PROFILE=dpe-prod-admin python tools/invoke.py --env poc intake-<bucket> \\
        --sidecar syn123 --version 1
"""

import argparse
import configparser
import json
import os
import sys
import time
import uuid
from pathlib import Path

import boto3

TERMINAL = {"SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"}


def token() -> str:
    if os.environ.get("SYNAPSE_AUTH_TOKEN"):
        return os.environ["SYNAPSE_AUTH_TOKEN"]
    config = configparser.ConfigParser()
    config.read(Path.home() / ".synapseConfig")
    for section in ("authentication", "default"):
        if config.has_option(section, "authtoken"):
            return config.get(section, "authtoken")
    sys.exit("No Synapse token: set SYNAPSE_AUTH_TOKEN or authtoken in ~/.synapseConfig")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("task", help="the task ID: apply-<bucket> or intake-<bucket>")
    parser.add_argument("--env", required=True, help="the environment (its Pulumi stack)")
    parser.add_argument("--sidecar", help="intake: the sidecar's Synapse ID in submissions/")
    parser.add_argument("--version", type=int, help="intake: the sidecar's version")
    parser.add_argument("--no-wait", action="store_true", help="do not follow the execution")
    args = parser.parse_args(argv)

    event = {"taskId": args.task, "runId": f"tr-{uuid.uuid4().hex[:12]}", "subjectToken": token()}
    if args.sidecar:
        event["submission"] = {"sidecarEntityId": args.sidecar, "versionNumber": args.version}
    response = boto3.client("lambda").invoke(
        FunctionName=f"rapid-{args.env}-invoke", Payload=json.dumps(event).encode()
    )
    answer = json.loads(response["Payload"].read())
    print(json.dumps(answer))
    if answer.get("status") != 202 or args.no_wait:
        return 0 if answer.get("status") == 202 else 1

    sfn = boto3.client("stepfunctions")
    while True:
        execution = sfn.describe_execution(executionArn=answer["executionArn"])
        if execution["status"] in TERMINAL:
            break
        time.sleep(5)
    print(json.dumps({k: execution.get(k) for k in ("name", "status", "error", "cause")}))
    return 0 if execution["status"] == "SUCCEEDED" else 1


if __name__ == "__main__":
    sys.exit(main())
