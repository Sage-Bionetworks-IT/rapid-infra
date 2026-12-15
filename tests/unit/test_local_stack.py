import io
import sys
import urllib.error
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parents[2] / "tools"))
import local_stack  # noqa: E402
from src.utils import VALID_ENVS, load_context_config  # noqa: E402


def test_every_aws_call_of_the_local_stack_goes_to_localstack():
    endpoints = {k: v for k, v in local_stack.LOCAL_ENV.items() if k.startswith("AWS_ENDPOINT_URL")}
    assert endpoints == {
        "AWS_ENDPOINT_URL": "http://localhost:4566",
        # S3 Control's host is <account ID>.<this host>: LocalStack's domain resolves any of them
        "AWS_ENDPOINT_URL_S3_CONTROL": "http://localhost.localstack.cloud:4566",
    }
    assert {urlsplit(url).port for url in endpoints.values()} == {4566}
    # And with LocalStack's fake keys only
    assert (local_stack.LOCAL_ENV["AWS_ACCESS_KEY_ID"], local_stack.ACCOUNT) == ("test", "0" * 12)


def test_the_local_configs_follow_their_schemas_and_compile():
    from src.synapse_template import compile_projects, validate_template
    from src.utils import _deep_merge, _read_file, validate_config

    users = {name: {"id": str(2000001 + i)} for i, name in enumerate(local_stack.ROLES)}
    clients = {name: {"client_id": str(100001 + i)} for i, name in enumerate(local_stack.EXECUTORS)}

    aws, template = local_stack.local_configs(users, clients)

    validate_config(_deep_merge(_read_file(Path("config/aws/base.yaml")), aws))
    validate_template(template)
    [project] = compile_projects(template, aws["BUCKETS"]).values()
    # The contributor submits, reads its runs (the project) and its reports, and uploads
    contributor = int(users["contributor"]["id"])
    acls = {
        name: r["properties"]["grants"]
        for name, r in project["template"]["resources"].items()
        if r["type"] == "acl"
    }
    assert {g["principal"] for g in acls["project_acl"]} == {contributor}
    assert {"READ", "DOWNLOAD"} <= set(
        *[g["access_type"] for g in acls["report_folder_acl"] if g["principal"] == contributor]
    )


class FakeSynapse:
    """
    The local Synapse as local_stack calls it: every call, nothing but what existing holds (by
    path, what a GET answers), and each asynchronous job done at once.
    """

    def __init__(self, token=None, existing=None):
        self.token, self.calls, self.existing = token, [], existing or {}

    def call(self, method, path, body=None, query=""):
        self.calls.append((self.token, method, path, body))
        if method == "GET" and path in self.existing:
            return 200, self.existing[path]
        if method == "GET" and "/async/get/" not in path:
            raise urllib.error.HTTPError(path, 404, "Not Found", {}, io.BytesIO(b"{}"))
        return 201, {"token": "job-1"} if path.endswith("/async/start") else {}

    get = local_stack.Synapse.get
    post = local_stack.Synapse.post
    put = local_stack.Synapse.put


def test_the_sidecar_schema_declares_each_per_file_array_with_items():
    dm = FakeSynapse("dm-token")

    # call under test
    local_stack.sidecar_schema(dm)

    [schema] = [b["schema"] for *_, b in dm.calls if b and "schema" in b]
    assert schema["$id"] == local_stack.SIDECAR_SCHEMA
    # Synapse validates such an array an entry at a time, past the 1 MiB it validates whole: no
    # keyword may see the array as a whole
    for name in ("distribution", "subjects"):
        assert schema["properties"][name] == {"type": "array", "items": {"type": "object"}}


REGISTRATIONS = {
    "intake": {"executorId": "rapid-intake", "oauthClientId": "100001"},
    "cirro": {"executorId": "cirro-qc-stub", "oauthClientId": "100002"},
}
POLICY = "/auth/v1/oauth2/client/{}/exchangePolicy"


def test_register_writes_each_executor_clients_exchange_policy_then_registers_it():
    # The stub's client has a policy already, which a replace names by its etag
    act = FakeSynapse("act-token", existing={POLICY.format("100002"): {"etag": "e1"}})

    # call under test
    local_stack._register(act, REGISTRATIONS)

    assert [(token, method, path) for token, method, path, _ in act.calls] == [
        ("act-token", "GET", POLICY.format("100001")),
        ("act-token", "PUT", POLICY.format("100001")),
        ("act-token", "GET", "/repo/v1/curation/executor/rapid-intake"),
        ("act-token", "POST", "/repo/v1/curation/executor"),
        ("act-token", "GET", POLICY.format("100002")),
        ("act-token", "PUT", POLICY.format("100002")),
        ("act-token", "GET", "/repo/v1/curation/executor/cirro-qc-stub"),
        ("act-token", "POST", "/repo/v1/curation/executor"),
    ]
    _, intake, _, registered_intake, _, cirro, _, registered_cirro = (b for *_, b in act.calls)
    # A create carries no etag
    assert intake == local_stack.EXCHANGE_POLICIES["intake"]
    assert cirro == {**local_stack.EXCHANGE_POLICIES["cirro"], "etag": "e1"}
    assert (registered_intake, registered_cirro) == tuple(REGISTRATIONS.values())


def test_each_exchange_policy_follows_synapses_rules_and_lasts_its_runs():
    longest_run = max(
        load_context_config(env)["SYNC"]["run_timeout_hours"] for env in VALID_ENVS - {"local"}
    )
    for name, policy in local_stack.EXCHANGE_POLICIES.items():
        scopes = set(policy["maxScopes"])
        # Synapse's bounds (OAuthClientTokenExchangePolicy)
        assert scopes <= {"view", "download", "modify"}, name
        assert 1 <= policy["subjectTokenLifetimeSeconds"] <= 3600, name
        assert 60 <= policy["accessTokenLifetimeSeconds"] <= 259200, name
        assert policy["maxDelegationLifetimeSeconds"] >= policy["accessTokenLifetimeSeconds"], name
        # Synapse registers only an executor whose client allows execution consent
        assert policy["allowExecutionConsent"] is True, name
        # Every executor reads its run, reports its progress and completes it
        assert {"view", "modify"} <= scopes, name
        # Nothing refreshes a run's access token
        assert policy["allowRefresh"] is False, name
    # So an intake run's access token outlasts the longest run, and Cleanup can complete a run
    # that timed out; the stub's run is one invocation
    intake = local_stack.EXCHANGE_POLICIES["intake"]
    assert intake["accessTokenLifetimeSeconds"] > longest_run * 3600
    # The stub reads no file
    assert "download" not in local_stack.EXCHANGE_POLICIES["cirro"]["maxScopes"]
