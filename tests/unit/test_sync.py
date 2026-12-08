import pytest

import sync

SECRET_A, SECRET_B = "arn:secret:1234567", "arn:secret:7654321"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    sync._clients.clear()
    calls = {"login": [], "resolve": [], "index": []}

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            return {"SecretString": f"pat-{SecretId}"}

    class FakeSynapse:
        def __init__(self, **kwargs):
            # Never synapseclient's cached default client, which another account could replace
            assert kwargs["cache_client"] is False
            self.pat = None

        def login(self, authToken, silent):
            calls["login"].append(authToken)
            self.pat = authToken

    def fake_resolve(syn, project_name, bucket):
        calls["resolve"].append((syn.pat, project_name, bucket))
        if bucket == "broken":
            raise RuntimeError("Synapse 503")
        return "syn1", 42

    def fake_index(syn, s3, **kwargs):
        calls["index"].append((syn.pat, kwargs))
        if kwargs["key"].endswith("boom.csv"):
            raise RuntimeError("Synapse 503")
        return {"status": "created", "entity_id": "syn9"}

    monkeypatch.setattr(sync, "secrets", FakeSecrets())
    monkeypatch.setattr(sync.synapseclient, "Synapse", FakeSynapse)
    monkeypatch.setattr(sync, "resolve_synapse_storage", fake_resolve)
    monkeypatch.setattr(sync, "index_object", fake_index)
    yield calls
    sync._clients.clear()


def _item(key, secret_arn=SECRET_A):
    return {
        "bucket": "provider-a",
        "key": key,
        "project_id": "syn1",
        "storage_location_id": 42,
        "pat_secret_arn": secret_arn,
    }


def test_resolve_storage(env):
    # Part of Prepare's run context
    prepared = {
        "bucket": "provider-a",
        "prefix": "b/",
        "sidecarKey": "b/b_sidecar.json",
        "projectName": "RAPID A",
        "patSecretArn": SECRET_A,
    }
    assert sync.resolve_storage(prepared, None) == {
        "projectId": "syn1",
        "dataStorageLocationId": 42,
    }
    assert env["resolve"] == [(f"pat-{SECRET_A}", "RAPID A", "provider-a")]


def test_resolve_storage_error_resets_login(env):
    with pytest.raises(RuntimeError):
        sync.resolve_storage(
            {"bucket": "broken", "projectName": "RAPID A", "patSecretArn": SECRET_A}, None
        )
    sync.resolve_storage(
        {"bucket": "provider-a", "projectName": "RAPID A", "patSecretArn": SECRET_A}, None
    )
    assert len(env["login"]) == 2


def test_indexes_a_file_with_the_given_location(env):
    assert sync.handler(_item("b/data.csv"), None) == {
        "key": "b/data.csv",
        "status": "created",
        "entity_id": "syn9",
    }
    assert env["index"] == [
        (
            f"pat-{SECRET_A}",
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
    [
        ("b/", "folder marker"),
        ("b/b_sidecar.json", "sidecar"),
        ("b/_sidecar.json", "sidecar"),
        ("b/nested/other_sidecar.json", "sidecar"),
    ],
)
def test_skips(env, key, reason):
    assert sync.handler(_item(key), None) == {"key": key, "status": "skipped", "reason": reason}
    assert env["index"] == []


def test_login_reused_while_warm(env):
    sync.handler(_item("b/1.csv"), None)
    sync.handler(_item("b/2.csv"), None)
    assert len(env["login"]) == 1


def test_one_login_per_service_account(env):
    for secret_arn in (SECRET_A, SECRET_B, SECRET_A, SECRET_B):
        sync.handler(_item("b/1.csv", secret_arn), None)
    assert env["login"] == [f"pat-{SECRET_A}", f"pat-{SECRET_B}"]
    assert [pat for pat, _ in env["index"]] == [f"pat-{arn}" for arn in (SECRET_A, SECRET_B) * 2]


def test_error_resets_login(env):
    sync.handler(_item("b/1.csv"), None)
    with pytest.raises(RuntimeError):
        sync.handler(_item("b/boom.csv"), None)
    sync.handler(_item("b/2.csv"), None)
    assert len(env["login"]) == 2


def test_error_resets_only_that_accounts_login(env):
    sync.handler(_item("b/1.csv", SECRET_A), None)
    sync.handler(_item("b/1.csv", SECRET_B), None)
    with pytest.raises(RuntimeError):
        sync.handler(_item("b/boom.csv", SECRET_A), None)
    sync.handler(_item("b/2.csv", SECRET_A), None)
    sync.handler(_item("b/2.csv", SECRET_B), None)
    assert env["login"] == [f"pat-{SECRET_A}", f"pat-{SECRET_B}", f"pat-{SECRET_A}"]
