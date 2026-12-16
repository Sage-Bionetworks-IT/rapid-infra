"""
The executor's half of Synapse's TaskRun contract, which every executor's functions share: one
source, copied into each Lambda bundle by infra/executor.py and into the apply image, as
telemetry.py is. Plain urllib, since the Invoke bundle has no synapseclient.

tokens() reads the run's tokens from its secret (tokenRef). synapse() is a call to Synapse's
API with the run's access token (T2) and the current span's traceparent; status() reports the
run's progress, heartbeat() reports it again and again while a stage works, and complete() its
outcome.

No function here logs or records a token, and no error it raises carries one.
"""

import contextlib
import contextvars
import json
import logging
import math
import os
import threading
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
# Synapse moves a RUNNING run that reports nothing for its task's heartbeatSeconds (default and
# minimum 600) to NEEDS_ATTENTION and revokes its tokens: report every 4 minutes, so each report
# lands within 5 minutes, half of that
HEARTBEAT_SECONDS = 240
# When this process last reported each (run, message), so that a warm Sync container reports
# once an interval, not once a Map batch
_reported = {}


class SynapseError(Exception):
    """Synapse's error answer to a call: its status, never the request."""

    def __init__(self, method: str, path: str, status: int):
        super().__init__(f"Synapse answered {status} to {method} {path}")
        self.status = status


def tokens(token_ref: str) -> dict:
    """The run's {access_token, refresh_token}, from its secret; refresh_token may be None."""
    # ponytail: nothing refreshes T2, so a run must finish within its lifetime, its client's
    # accessTokenLifetimeSeconds (25 h for rapid-intake), or its complete is refused and it stays
    # RUNNING; a refresh broker (allowRefresh, R, a conditional write) is the upgrade path
    return json.loads(secrets.get_secret_value(SecretId=token_ref)["SecretString"])


def path(task_id, run_id) -> str:
    """The run's path in Synapse's API."""
    return f"/curation/task/{task_id}/run/{run_id}"


def synapse(access_token: str, method: str, api_path: str, body: dict | None = None) -> dict:
    """
    A Synapse API call (/repo/v1) as the run's user, in the run's trace; SynapseError for an error
    answer.
    """
    request = urllib.request.Request(
        f"{SYNAPSE}/repo/v1{api_path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
    )
    telemetry.add_traceparent(request.headers)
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
        _reported[run_id, message] = time.monotonic()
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


@contextlib.contextmanager
def heartbeat(access_token: str, task_id, run_id, progress: int, message: str):
    """
    Report the run's progress every HEARTBEAT_SECONDS until the block ends, the first time now,
    unless this process made the same report for the run less than HEARTBEAT_SECONDS ago: then
    HEARTBEAT_SECONDS after that one. Each report only reads T2 and carries the block's trace.
    The last one has ended when the block has, so a status reported after the block is the
    run's latest.
    """
    since = time.monotonic() - _reported.get((run_id, message), -math.inf)
    if since >= HEARTBEAT_SECONDS:
        status(access_token, task_id, run_id, progress, message)
        since = 0
    stop = threading.Event()

    def beat():
        wait = HEARTBEAT_SECONDS - since
        while not stop.wait(wait):
            status(access_token, task_id, run_id, progress, message)
            wait = HEARTBEAT_SECONDS

    # A daemon, stopped before the handler returns: Lambda freezes the process then, and a thread
    # still beating would beat for this run in the container's next invocation
    thread = threading.Thread(target=contextvars.copy_context().run, args=(beat,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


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
