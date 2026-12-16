"""
Check that no token appears anywhere an executor run leaves data: every recent execution's
history (inputs and outputs included) of both state machines, the executors' log groups,
aws/spans, every object under runs/ in the results bucket, the apply executor's Pulumi state, and
the run secrets left (there should be none).

A run's tokens are known only to Synapse and the run's secret, so they are found by shape
(leaks()): a JWT, as the subject token (T1) and the run's access token (T2) are, and a refresh
token (R). The tester's own token, read from ~/.synapseConfig (or SYNAPSE_AUTH_TOKEN), is also
found by its value, which is only compared here, in this process: it is never sent anywhere, so
no query (whose text CloudTrail keeps) carries any of it. Prints a count per place and exits 1 if
any is not 0, or 2 if no execution started in the window, since then nothing was checked.

    AWS_PROFILE=dpe-prod-admin python tools/check_no_token.py --env poc [--hours 24]
"""

import argparse
import configparser
import os
import re
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# Three base64url segments, the first a JSON header ({" is eyJ)
JWT = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
# 32 random bytes in base64url without padding (Synapse's PBKDF2Utils.generateSecureRandomString):
# 43 characters with upper and lower case letters, as random ones all but always have, and not
# part of a longer run of base64 or a dotted name
REFRESH_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_+/.-])(?=[A-Za-z0-9_-]{0,42}[A-Z])(?=[A-Za-z0-9_-]{0,42}[a-z])"
    r"[A-Za-z0-9_-]{43}(?![A-Za-z0-9_+/=.-])"
)


def token() -> str:
    if os.environ.get("SYNAPSE_AUTH_TOKEN"):
        return os.environ["SYNAPSE_AUTH_TOKEN"]
    config = configparser.ConfigParser()
    config.read(Path.home() / ".synapseConfig")
    for section in ("authentication", "default"):
        # An empty one is no token: counting "" would find one in every text
        if config.get(section, "authtoken", fallback="").strip():
            return config.get(section, "authtoken").strip()
    sys.exit("No Synapse token: set SYNAPSE_AUTH_TOKEN or authtoken in ~/.synapseConfig")


def leaks(text: str, secret: str) -> int:
    """How many tokens the text holds: JWTs, refresh tokens, and the tester's own token."""
    return len(JWT.findall(text)) + len(REFRESH_TOKEN.findall(text)) + text.count(secret)


def _absent(e: ClientError) -> bool:
    """A state machine or log group the stack does not have, such as one with no apply executor."""
    return e.response["Error"]["Code"] in ("StateMachineDoesNotExist", "ResourceNotFoundException")


def _executions(sfn, arn: str, since: float, secret: str) -> tuple[int, int]:
    """(hits, executions scanned) in the executions' descriptions and full histories."""
    hits = scanned = 0
    try:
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
                hits += leaks(text, secret)
    except ClientError as e:
        if not _absent(e):
            raise
    return hits, scanned


def _log_events(logs, group: str, since: float, secret: str) -> tuple[int, int]:
    """(hits, events scanned) in a log group's events since `since`."""
    hits = events = 0
    try:
        for page in logs.get_paginator("filter_log_events").paginate(
            logGroupName=group, startTime=int(since * 1000)
        ):
            for event in page["events"]:
                events += 1
                hits += leaks(event["message"], secret)
    except ClientError as e:
        if not _absent(e):
            raise
    return hits, events


def _objects(s3, bucket: str, prefix: str, secret: str) -> tuple[int, int]:
    """(hits, objects scanned) in every object under the prefix."""
    hits = objects = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            objects += 1
            body = s3.get_object(Bucket=bucket, Key=item["Key"])["Body"].read()
            hits += leaks(body.decode(errors="replace"), secret)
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
    executions = 0
    for kind in ("apply", "intake"):
        arn = f"arn:aws:states:{sfn.meta.region_name}:{account}:stateMachine:{prefix}-{kind}"
        hits, scanned = _executions(sfn, arn, since, secret)
        executions += scanned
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
    if any(found.values()):
        return 1
    if not executions:
        print(f"No execution started in the last {args.hours:g} hours: nothing was checked")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
