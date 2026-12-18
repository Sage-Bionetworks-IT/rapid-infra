import pytest

import sync


@pytest.fixture(autouse=True)
def env(monkeypatch):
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

    def fake_index(syn, **kwargs):
        calls["index"].append((syn.token, kwargs))
        if kwargs["key"].endswith("boom.csv"):
            raise RuntimeError("Synapse 503 at a path")
        return {"message": "created", "entityId": "syn9.1"}

    monkeypatch.setattr(sync, "secrets", FakeSecrets())
    monkeypatch.setattr(sync.synapseclient, "Synapse", FakeSynapse)
    monkeypatch.setattr(sync, "resolve_synapse_storage", fake_resolve)
    monkeypatch.setattr(sync, "index_file", fake_index)
    yield calls
    sync._reset()


SECRET = "rapid-test-synapse-pat-3"


def _batch(*keys, pat_secret=SECRET):
    batch = {
        "bucket": "provider-a",
        "project_id": "syn1",
        "storage_location_id": 42,
        "pat_secret": pat_secret,
    }
    return {"Items": [{"key": k, "size": 5, "md5": "m"} for k in keys], "BatchInput": batch}


def test_resolve_storage_signs_in_as_the_buckets_service_account(env):
    prepared = {
        "bucket": "provider-a",
        "prefix": "b/",
        "sidecar_key": "b/_sidecar.json",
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


def test_indexes_each_file_of_its_batch_with_the_sidecars_md5_and_size(env):
    assert sync.handler(_batch("b/1.csv", "b/2.csv"), None) == {
        "results": [
            {"key": "b/1.csv", "status": "REGISTERED", "message": "created", "entityId": "syn9.1"},
            {"key": "b/2.csv", "status": "REGISTERED", "message": "created", "entityId": "syn9.1"},
        ]
    }
    assert env["index"][0] == (
        f"token in {SECRET}",
        {
            "bucket": "provider-a",
            "key": "b/1.csv",
            "size": 5,
            "md5": "m",
            "project_id": "syn1",
            "storage_location_id": 42,
        },
    )
    assert env["resolve"] == []  # resolved once per run, not per file
    # One sign-in for the warm container
    assert env["logins"] == [f"token in {SECRET}"]


def test_each_service_account_signs_in_with_its_own_secret(env):
    sync.handler(_batch("b/1.csv"), None)
    sync.handler(_batch("b/2.csv", pat_secret="rapid-test-synapse-pat-4"), None)
    assert [token for token, _ in env["index"]] == [
        f"token in {SECRET}",
        "token in rapid-test-synapse-pat-4",
    ]


def test_a_failed_file_is_an_error_result_and_the_batch_goes_on_signed_in_again(env):
    results = sync.handler(_batch("b/1.csv", "b/boom.csv", "b/2.csv"), None)["results"]
    assert [r["status"] for r in results] == ["REGISTERED", "ERROR", "REGISTERED"]
    # The exception's message stays out of the result
    assert results[1] == {
        "key": "b/boom.csv",
        "status": "ERROR",
        "message": "indexing failed (RuntimeError)",
    }
    assert len(env["logins"]) == 2
