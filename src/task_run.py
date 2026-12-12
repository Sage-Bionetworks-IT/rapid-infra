"""
The executor's half of Synapse's TaskRun contract, which every executor's functions share: one
source, copied into each Lambda bundle by infra/executor.py and into the apply image, as
telemetry.py is. Plain urllib, since the Invoke bundle has no synapseclient.

tokens() reads the run's tokens from its secret (tokenRef). synapse() is a call to Synapse's
API with the run's access token (T2); status() reports the run's progress and complete() its
outcome.

No function here logs or records a token, and no error it raises carries one.
"""

import json
import logging
import os
import time
import urllib.error
import urllib.request

import boto3

import telemetry

logger = logging.getLogger()

secrets = boto3.client("secretsmanager")

SYNAPSE = os.environ["SYNAPSE_ENDPOINT"]
TIMEOUT = 10
# A complete that Synapse answers with 429 or 5xx, or not at all, is tried this many times in all
COMPLETE_ATTEMPTS = 3


class SynapseError(Exception):
    """Synapse's error answer to a call: its status, never the request."""

    def __init__(self, method: str, path: str, status: int):
        super().__init__(f"Synapse answered {status} to {method} {path}")
        self.status = status


def tokens(token_ref: str) -> dict:
    """The run's {access_token, refresh_token}, from its secret."""
    # ponytail: nothing refreshes T2, so a run must finish within its lifetime (72 h), or its
    # complete is refused and it stays RUNNING; a refresh broker (R, a conditional write) is
    # the upgrade path
    return json.loads(secrets.get_secret_value(SecretId=token_ref)["SecretString"])


def path(task_id, run_id) -> str:
    """The run's path in Synapse's API."""
    return f"/curation/task/{task_id}/run/{run_id}"


def synapse(access_token: str, method: str, api_path: str, body: dict | None = None) -> dict:
    """A Synapse API call (/repo/v1) as the run's user; SynapseError for an error answer."""
    request = urllib.request.Request(
        f"{SYNAPSE}/repo/v1{api_path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        raise SynapseError(method, api_path, e.code) from None


def status(access_token: str, task_id, run_id, progress: int, message: str) -> None:
    """
    Report the run's progress to Synapse. Only a heartbeat: a failed one is logged, and the run
    goes on.
    """
    try:
        synapse(
            access_token,
            "PUT",
            f"{path(task_id, run_id)}/status",
            {"progress": progress, "message": message},
        )
    except Exception as e:
        logger.warning(
            json.dumps(
                {
                    "event": "heartbeat_failed",
                    "taskId": task_id,
                    "taskRunId": run_id,
                    "error": telemetry.error_text(e),
                }
            )
        )


def complete(
    access_token: str, task_id, run_id, outcome: str, result_file_handle_id: str | None = None
) -> None:
    """
    Complete the run with the outcome and, if any, its result file. Synapse revokes the run's
    tokens when it records an outcome, so 401 means the run was completed already, and 409 that
    it is not RUNNING: either way, it is done.
    """
    body = {"outcome": outcome}
    if result_file_handle_id:
        body["resultFileHandleId"] = result_file_handle_id
    for attempt in range(1, COMPLETE_ATTEMPTS + 1):
        try:
            synapse(access_token, "POST", f"{path(task_id, run_id)}/complete", body)
            return
        except SynapseError as e:
            if e.status in (401, 409):
                return
            if (e.status != 429 and e.status < 500) or attempt == COMPLETE_ATTEMPTS:
                raise
        except OSError:
            # No answer: a refused connection or a timeout
            if attempt == COMPLETE_ATTEMPTS:
                raise
        time.sleep(attempt)
