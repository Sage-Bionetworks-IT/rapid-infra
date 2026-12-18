import pytest

import sync


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SIDECAR_FILENAME", "sidecar.json")
    monkeypatch.setenv("SYNAPSE_ENDPOINT", "https://repo-prod.prod.sagebase.org")
    sync._reset()
    calls = {"logins": [], "resolve": [], "index": []}

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            return {"SecretString": f"token in {SecretId}"}

    class FakeSynapse:
        def __init__(self, **kwargs):
            assert kwargs["repoEndpoint"] == "https://repo-prod.prod.sagebase.org/repo/v1"
            assert kwargs["fileHandleEndpoint"] == "https://file-prod.prod.sagebase.org/file/v1"
            self.token = None

        def login(self, authToken, silent):
            self.token = authToken
            calls["logins"].append(authToken)

    def fake_resolve(syn, project_name, bucket):
        calls["resolve"].append((syn.token, project_name, bucket))
        if bucket == "broken":
            raise RuntimeError("Synapse 503")
        return "syn1", 42

    def fake_index(syn, s3, **kwargs):
        calls["index"].append((syn.token, kwargs))
        if kwargs["key"].endswith("boom.csv"):
            raise RuntimeError("Synapse 503")
        return {"status": "created", "entity_id": "syn9"}

    monkeypatch.setattr(sync, "secrets", FakeSecrets())
    monkeypatch.setattr(sync.synapseclient, "Synapse", FakeSynapse)
    monkeypatch.setattr(sync, "resolve_synapse_storage", fake_resolve)
    monkeypatch.setattr(sync, "index_object", fake_index)
    yield calls
    sync._reset()


SECRET = "rapid-test-synapse-pat-3"


def _item(key, pat_secret=SECRET):
    return {
        "bucket": "provider-a",
        "key": key,
        "project_id": "syn1",
        "storage_location_id": 42,
        "pat_secret": pat_secret,
    }


def test_resolve_storage_signs_in_as_the_buckets_service_account(env):
    prepared = {
        "bucket": "provider-a",
        "prefix": "b/",
        "sidecar_key": "b/sidecar.json",
        "project_name": "RAPID A",
        "pat_secret": SECRET,
    }
    assert sync.resolve_storage(prepared, None) == {"project_id": "syn1", "storage_location_id": 42}
    assert env["resolve"] == [(f"token in {SECRET}", "RAPID A", "provider-a")]


def test_resolve_storage_error_resets_login(env):
    prepared = {"bucket": "broken", "project_name": "RAPID A", "pat_secret": SECRET}
    with pytest.raises(RuntimeError):
        sync.resolve_storage(prepared, None)
    sync.resolve_storage({**prepared, "bucket": "provider-a"}, None)
    assert len(env["logins"]) == 2


def test_indexes_a_file_with_the_given_location(env):
    assert sync.handler(_item("b/data.csv"), None) == {
        "key": "b/data.csv",
        "status": "created",
        "entity_id": "syn9",
    }
    assert env["index"] == [
        (
            f"token in {SECRET}",
            {
                "bucket": "provider-a",
                "key": "b/data.csv",
                "project_id": "syn1",
                "storage_location_id": 42,
            },
        )
    ]
    assert env["resolve"] == []  # resolved once per execution, not per file


@pytest.mark.parametrize(
    "key, reason",
    [("b/", "folder marker"), ("b/sidecar.json", "sidecar"), ("b/nested/sidecar.json", "sidecar")],
)
def test_skips(env, key, reason):
    assert sync.handler(_item(key), None) == {"key": key, "status": "skipped", "reason": reason}
    assert env["index"] == []


def test_login_reused_while_warm(env):
    sync.handler(_item("b/1.csv"), None)
    sync.handler(_item("b/2.csv"), None)
    assert env["logins"] == [f"token in {SECRET}"]


def test_each_service_account_signs_in_with_its_own_secret(env):
    sync.handler(_item("b/1.csv"), None)
    sync.handler(_item("b/2.csv", pat_secret="rapid-test-synapse-pat-4"), None)
    assert [token for token, _ in env["index"]] == [
        f"token in {SECRET}",
        "token in rapid-test-synapse-pat-4",
    ]


def test_error_resets_login(env):
    sync.handler(_item("b/1.csv"), None)
    with pytest.raises(RuntimeError):
        sync.handler(_item("b/boom.csv"), None)
    sync.handler(_item("b/2.csv"), None)
    assert len(env["logins"]) == 2
