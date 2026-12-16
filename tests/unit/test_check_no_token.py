import base64
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from tests.unit.fakes import ACCESS_TOKEN, Signer

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import check_no_token  # noqa: E402

TESTER = "the-testers-own-token"
# As Synapse makes a refresh token: 32 random bytes in base64url, without padding
REFRESH_TOKEN = base64.urlsafe_b64encode(bytes(range(7, 39))).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "text",
    [
        Signer().subject_token(42, 7, "100001"),
        f"Bearer {ACCESS_TOKEN}",
        json.dumps({"access_token": "x", "refresh_token": REFRESH_TOKEN}),
        f"grant_type=refresh_token&refresh_token={REFRESH_TOKEN}",
        f"failed: {TESTER}",
    ],
    ids=["T1", "T2", "R in JSON", "R in a form", "the tester's token"],
)
def test_leaks_with_a_token_counts_it(text):
    assert check_no_token.leaks(text, TESTER) >= 1


@pytest.mark.parametrize(
    "text",
    [
        "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
        "a77db2bf-404f-41bd-9475-b9e7e6a212ef",
        "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a28c3",
        "arn:aws:secretsmanager:us-east-1:111111111111:secret:rapid-poc/run/rapid-intake/7-0a1b2c3d-AbCdEf",
        "src-01/fx-01/registry/subject_0001_visit_2026_12_12_measurement.csv",
        "subject_0001_visit_2026_12_12_measurements_",
        base64.b64encode(bytes(range(200))).decode(),
        "Pz9yk5x2ZaaqJdrP3vL0W2_4.bZqkqFh",
    ],
    ids=[
        "traceparent",
        "UUID",
        "SHA-256",
        "secret ARN",
        "S3 key",
        "43 characters of one case",
        "base64",
        "S3 version ID",
    ],
)
def test_leaks_with_what_runs_record_counts_nothing(text):
    assert check_no_token.leaks(text, TESTER) == 0


ACCOUNT, PREFIX = "111111111111", "rapid-poc"
# Every place main() reads, with the key FakeAws plants its text under
PLACES = {
    "apply executions (1): history, input, output": "apply",
    "intake executions (1): history, input, output": "intake",
    f"/aws/lambda/{PREFIX}-invoke (1 events)": f"/aws/lambda/{PREFIX}-invoke",
    f"/aws/lambda/customWidget-{PREFIX}-explorer (1 events)": (
        f"/aws/lambda/customWidget-{PREFIX}-explorer"
    ),
    f"/aws/vendedlogs/states/{PREFIX}-apply (1 events)": f"/aws/vendedlogs/states/{PREFIX}-apply",
    f"/aws/vendedlogs/states/{PREFIX}-intake (1 events)": (
        f"/aws/vendedlogs/states/{PREFIX}-intake"
    ),
    "aws/spans (1 events)": "aws/spans",
    f"s3://{PREFIX}-results-{ACCOUNT}/runs/ (1 objects)": f"{PREFIX}-results-{ACCOUNT}",
    f"s3://{PREFIX}-pulumi-state-{ACCOUNT}/synapse/ (1 objects)": f"{PREFIX}-pulumi-state-{ACCOUNT}",
}
TOKENS = [
    Signer().subject_token(42, 7, "100001"),
    f"Bearer {ACCESS_TOKEN}",
    json.dumps({"access_token": "x", "refresh_token": REFRESH_TOKEN}),
    f"failed: {TESTER}",
]


class FakeAws:
    """
    Every AWS client main() makes, as one object (their operations' names differ): one
    execution of each state machine unless there are none, one executor log group besides the
    fixed ones, one log event per group, one object under each prefix, and the run secrets left.
    Each holds what planted gives its key in PLACES, else a record with no token.
    """

    meta = SimpleNamespace(region_name="us-east-1")

    def __init__(self, planted=None, executions=True, secrets_left=(), absent=()):
        self.planted, self.executions, self.secrets_left = planted or {}, executions, secrets_left
        self.absent = absent

    def _exists(self, name, code):
        if name in self.absent:
            raise ClientError({"Error": {"Code": code}}, "operation")

    def get_caller_identity(self):
        return {"Account": ACCOUNT}

    def get_paginator(self, operation):
        return SimpleNamespace(paginate=getattr(self, f"_{operation}"))

    def _list_executions(self, stateMachineArn):
        kind = stateMachineArn.rpartition("-")[2]
        self._exists(kind, "StateMachineDoesNotExist")
        started = datetime.now(timezone.utc)
        executions = [{"executionArn": kind, "startDate": started}] if self.executions else []
        return [{"executions": executions}]

    def describe_execution(self, executionArn):
        return {"executionArn": executionArn, "status": "SUCCEEDED"}

    def _get_execution_history(self, executionArn, includeExecutionData):
        assert includeExecutionData
        return [{"events": [{"input": self.planted.get(executionArn, "{}")}]}]

    def _describe_log_groups(self, logGroupNamePrefix):
        return [{"logGroups": [{"logGroupName": f"{logGroupNamePrefix}invoke"}]}]

    def _filter_log_events(self, logGroupName, startTime):
        self._exists(logGroupName, "ResourceNotFoundException")
        return [{"events": [{"message": self.planted.get(logGroupName, "START RequestId")}]}]

    def _list_objects_v2(self, Bucket, Prefix):
        return [{"Contents": [{"Key": f"{Prefix}x.json"}]}]

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.planted.get(Bucket, "{}").encode())}

    def list_secrets(self, Filters):
        assert Filters == [{"Key": "name", "Values": [f"{PREFIX}/run/"]}]
        return {"SecretList": [{"Name": name} for name in self.secrets_left]}


def _scan(monkeypatch, capsys, aws):
    """main()'s exit code, and the count it printed for each place."""
    monkeypatch.setenv("SYNAPSE_AUTH_TOKEN", TESTER)
    monkeypatch.setattr(check_no_token.boto3, "client", lambda service: aws)
    # call under test
    code = check_no_token.main(["--env", "poc"])
    lines = [line for line in capsys.readouterr().out.splitlines() if line[:4].strip().isdigit()]
    return code, {line[6:]: int(line[:4]) for line in lines}


def test_main_with_a_token_in_every_place_counts_each_and_exits_1(monkeypatch, capsys):
    planted = {key: TOKENS[i % len(TOKENS)] for i, key in enumerate(PLACES.values())}
    aws = FakeAws(planted, secrets_left=[f"{PREFIX}/run/rapid-intake/7-0a1b2c3d"])

    code, counts = _scan(monkeypatch, capsys, aws)

    assert code == 1
    assert counts == {**dict.fromkeys(PLACES, 1), "run secrets left": 1}


def test_main_with_no_token_anywhere_exits_0(monkeypatch, capsys):
    code, counts = _scan(monkeypatch, capsys, FakeAws())

    assert code == 0
    assert counts == {**dict.fromkeys(PLACES, 0), "run secrets left": 0}


def test_main_with_no_apply_executor_checks_the_rest_and_exits_0(monkeypatch, capsys):
    absent = ["apply", f"/aws/vendedlogs/states/{PREFIX}-apply", "aws/spans"]

    code, counts = _scan(monkeypatch, capsys, FakeAws(absent=absent))

    assert code == 0
    assert counts["apply executions (0): history, input, output"] == 0
    assert counts["intake executions (1): history, input, output"] == 0
    assert counts["aws/spans (0 events)"] == 0


def test_main_with_no_execution_in_the_window_exits_2(monkeypatch, capsys):
    code, counts = _scan(monkeypatch, capsys, FakeAws(executions=False))

    assert code == 2
    assert counts["apply executions (0): history, input, output"] == 0


@pytest.mark.parametrize(
    "config, found",
    [
        ("[authentication]\nauthtoken = the-token\n", "the-token"),
        # An empty one in [authentication]: the next section's
        ("[authentication]\nauthtoken =\n[default]\nauthtoken = other\n", "other"),
    ],
)
def test_the_testers_token_is_the_first_one_that_is_set(tmp_path, monkeypatch, config, found):
    monkeypatch.delenv("SYNAPSE_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(check_no_token.Path, "home", lambda: tmp_path)
    (tmp_path / ".synapseConfig").write_text(config)
    assert check_no_token.token() == found


def test_an_empty_token_is_no_token(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(check_no_token.Path, "home", lambda: tmp_path)
    (tmp_path / ".synapseConfig").write_text("[authentication]\nauthtoken =\n")
    with pytest.raises(SystemExit, match="No Synapse token"):
        check_no_token.token()
