import json
import logging
import urllib.request

import pytest

import cirro_stub
import invoke
from tests.unit.fakes import ACCESS_TOKEN, REFRESH_TOKEN, Signer, SynapseServer, traceparents
from tests.unit.test_invoke import jwks_client

CLIENT, CLIENT_SECRET = "100003", "the-stubs-client-secret"
EXECUTORS = {
    "cirro-qc-stub": {"clientId": CLIENT, "clientSecret": "rapid-dev/executor/cirro-qc-stub"}
}
TASK_ID, RUN_ID = 43, 8
RUN = f"/curation/task/{TASK_ID}/run/{RUN_ID}"
SIGNER = Signer()


@pytest.fixture
def synapse(monkeypatch):
    """Synapse with the QC task an intake run's nextTaskTemplate made, and the stub's secret."""
    server = SynapseServer({CLIENT: CLIENT_SECRET})
    server.contexts[RUN] = {
        "run": {"runId": RUN_ID, "taskId": TASK_ID, "trigger": "ON_COMPLETED"},
        "task": {
            "taskId": TASK_ID,
            "dataType": "qc:src-01:fx-01",
            "taskProperties": {
                "concreteType": "org.sagebionetworks.repo.model.curation.execution."
                "ExternalExecutionTaskProperties",
                "executorId": "cirro-qc-stub",
                "runAsPrincipalId": 1234567,
                "inputTaskId": 42,
                "inputRunId": 7,
            },
        },
    }
    server.secret_reads = []

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            server.secret_reads.append(SecretId)
            return {"SecretString": CLIENT_SECRET}

    jwks_client(monkeypatch, SIGNER)
    monkeypatch.setattr(invoke, "secrets", FakeSecrets())
    monkeypatch.setattr(invoke, "EXECUTORS", EXECUTORS)
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


def _launch(token=None):
    """Synapse's Cirro launch: no Synapse ID, which would pass through the Cirro SaaS."""
    body = {
        "subjectToken": token or SIGNER.subject_token(TASK_ID, RUN_ID, CLIENT),
        "input": "synapse-run://samplesheet.csv",
    }
    return {"body": json.dumps(body), "isBase64Encoded": False}


def test_handler_exchanges_reads_the_run_reports_progress_then_completes_it(synapse, caplog):
    caplog.set_level(logging.DEBUG)

    # call under test
    result = cirro_stub.handler(_launch(), None)

    assert (result["statusCode"], json.loads(result["body"])) == (202, {"outcome": "SUCCEEDED"})
    # The run is the verified subject token's synapse_task_id and synapse_run_id
    assert [(r.get_method(), r.full_url.rpartition("/v1")[2]) for r in synapse.requests] == [
        ("POST", "/oauth2/token"),
        ("GET", RUN),
        ("PUT", f"{RUN}/status"),
        ("POST", f"{RUN}/complete"),
    ]
    [(_, status)] = synapse.statuses
    assert status["progress"] == 50 and "run 7 of task 42" in status["message"]
    assert synapse.completions == [(RUN, {"outcome": "SUCCEEDED"})]
    # The tokens stay in memory: the only secret read is the client's, and none is logged
    assert synapse.secret_reads == ["rapid-dev/executor/cirro-qc-stub"]
    assert ACCESS_TOKEN not in caplog.text and REFRESH_TOKEN not in caplog.text


def test_handler_reports_and_completes_the_run_in_synapses_trace(synapse):
    traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    event = {**_launch(), "headers": {"traceparent": traceparent}}

    # call under test
    cirro_stub.handler(event, None)

    # Tracing is off: the exchange, the run's read, its status and its completion each carry
    # Synapse's traceparent as it came
    assert [traceparents(r) for r in synapse.requests] == [[traceparent]] * 4


def test_handler_with_a_task_that_names_no_input_run_completes_it_failed(synapse):
    del synapse.contexts[RUN]["task"]["taskProperties"]["inputRunId"]

    with pytest.raises(ValueError, match="names no run to check"):
        # call under test
        cirro_stub.handler(_launch(), None)

    assert synapse.statuses == []
    assert synapse.completions == [(RUN, {"outcome": "FAILED"})]


@pytest.mark.parametrize(
    "token",
    [
        SIGNER.subject_token(TASK_ID, RUN_ID, CLIENT, may_act={"client_id": "100001"}),
        SIGNER.subject_token(TASK_ID, RUN_ID, CLIENT, may_act=None),
        SIGNER.subject_token(TASK_ID, RUN_ID, CLIENT, synapse_run_id=None),
        Signer().subject_token(TASK_ID, RUN_ID, CLIENT),
    ],
    ids=["may_act another client", "no may_act", "no run ID", "signature"],
)
def test_handler_with_an_invalid_subject_token_is_401_without_any_call(synapse, token):
    # call under test
    result = cirro_stub.handler(_launch(token), None)

    assert result["statusCode"] == 401
    assert synapse.requests == [] and synapse.secret_reads == []


def test_handler_without_a_subject_token_is_400(synapse):
    event = {"body": json.dumps({"input": "synapse-run://samplesheet.csv"})}

    # call under test
    result = cirro_stub.handler(event, None)

    assert (result["statusCode"], json.loads(result["body"])) == (
        400,
        {"error": "the body must be {subjectToken, input}"},
    )
    assert synapse.requests == []
