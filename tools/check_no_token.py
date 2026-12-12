"""
Check that the tester's Synapse token appears nowhere an executor run leaves data: every recent
execution's history (inputs and outputs included) of both state machines, the executors' log
groups, aws/spans, every object under runs/ in the results bucket, the apply executor's Pulumi
state, and the run secrets left (there should be none).

The token is read from ~/.synapseConfig (or SYNAPSE_AUTH_TOKEN) and only compared here, in this
process: it is never sent anywhere, so no query (whose text CloudTrail keeps) carries any of it.
Prints a count per place and exits 1 if any is not 0.

    AWS_PROFILE=dpe-prod-admin python tools/check_no_token.py --env poc [--hours 24]
"""

import argparse
import configparser
import os
import sys
import time
from pathlib import Path

import boto3


def token() -> str:
    if os.environ.get("SYNAPSE_AUTH_TOKEN"):
        return os.environ["SYNAPSE_AUTH_TOKEN"]
    config = configparser.ConfigParser()
    config.read(Path.home() / ".synapseConfig")
    for section in ("authentication", "default"):
        if config.has_option(section, "authtoken"):
            return config.get(section, "authtoken")
    sys.exit("No Synapse token: set SYNAPSE_AUTH_TOKEN or authtoken in ~/.synapseConfig")


def _executions(sfn, arn: str, since: float, secret: str) -> tuple[int, int]:
    """(hits, executions scanned) in the executions' descriptions and full histories."""
    hits = scanned = 0
    for page in sfn.get_paginator("list_executions").paginate(stateMachineArn=arn):
        for execution in page["executions"]:
            if execution["startDate"].timestamp() < since:
                continue
            scanned += 1
            text = str(sfn.describe_execution(executionArn=execution["executionArn"]))
            for history in sfn.get_paginator("get_execution_history").paginate(
                executionArn=execution["executionArn"], includeExecutionData=True
            ):
                text += str(history["events"])
            hits += text.count(secret)
    return hits, scanned


def _log_events(logs, group: str, since: float, secret: str) -> tuple[int, int]:
    """(hits, events scanned) in a log group's events since `since`."""
    hits = events = 0
    for page in logs.get_paginator("filter_log_events").paginate(
        logGroupName=group, startTime=int(since * 1000)
    ):
        for event in page["events"]:
            events += 1
            hits += event["message"].count(secret)
    return hits, events


def _objects(s3, bucket: str, prefix: str, secret: str) -> tuple[int, int]:
    """(hits, objects scanned) in every object under the prefix."""
    hits = objects = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            objects += 1
            hits += (
                s3.get_object(Bucket=bucket, Key=item["Key"])["Body"].read().count(secret.encode())
            )
    return hits, objects


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--hours", type=float, default=24)
    args = parser.parse_args(argv)
    secret = token()
    prefix = f"rapid-{args.env}"
    account = boto3.client("sts").get_caller_identity()["Account"]
    since = time.time() - args.hours * 3600
    found = {}

    sfn = boto3.client("stepfunctions")
    for kind in ("apply", "intake"):
        arn = f"arn:aws:states:{sfn.meta.region_name}:{account}:stateMachine:{prefix}-{kind}"
        hits, scanned = _executions(sfn, arn, since, secret)
        found[f"{kind} executions ({scanned}): history, input, output"] = hits

    logs = boto3.client("logs")
    groups = [
        g["logGroupName"]
        for p in logs.get_paginator("describe_log_groups").paginate(
            logGroupNamePrefix=f"/aws/lambda/{prefix}-"
        )
        for g in p["logGroups"]
    ]
    groups += [
        f"/aws/lambda/customWidget-{prefix}-explorer",
        f"/aws/vendedlogs/states/{prefix}-apply",
        f"/aws/vendedlogs/states/{prefix}-intake",
        "aws/spans",
    ]
    for group in groups:
        hits, events = _log_events(logs, group, since, secret)
        found[f"{group} ({events} events)"] = hits

    s3 = boto3.client("s3")
    for bucket, key_prefix in (
        (f"{prefix}-results-{account}", "runs/"),
        (f"{prefix}-pulumi-state-{account}", "synapse/"),
    ):
        hits, objects = _objects(s3, bucket, key_prefix, secret)
        found[f"s3://{bucket}/{key_prefix} ({objects} objects)"] = hits

    left = boto3.client("secretsmanager").list_secrets(
        Filters=[{"Key": "name", "Values": [f"{prefix}/run/"]}]
    )["SecretList"]
    found["run secrets left"] = len(left)

    for place, hits in found.items():
        print(f"{hits:>4}  {place}")
    return 1 if any(found.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
