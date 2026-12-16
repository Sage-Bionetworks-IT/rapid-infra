"""src/tokens.py: each bucket's service account has a token of its own, checked before a plan."""

import pytest

from src import tokens

CONFIG = {
    "BUCKETS": [
        {"bucket_name": "rapid-test-a", "service_account_id": "3000001"},
        {"bucket_name": "rapid-test-b", "service_account_id": "3000001"},
        {"bucket_name": "rapid-test-c", "service_account_id": "3000002"},
    ]
}
TOKENS = {"3000001": "token-1", "3000002": "token-2", "3000009": "unused"}
USERS = {"token-1": "3000001", "token-2": "3000002", "token-of-someone-else": "3000003"}


def test_each_service_account_once_with_its_own_token():
    assert tokens.check(CONFIG, TOKENS, USERS.get) == ["3000001", "3000002"]


def test_a_missing_token_is_named():
    with pytest.raises(ValueError, match="no token of 3000002"):
        tokens.check(CONFIG, {"3000001": "token-1", "3000002": ""}, USERS.get)


def test_another_users_token_is_named():
    with pytest.raises(ValueError, match="token of 3000002 is another user's"):
        tokens.check(CONFIG, {**TOKENS, "3000002": "token-of-someone-else"}, USERS.get)


def test_no_bucket_needs_no_token():
    assert tokens.check({"BUCKETS": []}, {}, USERS.get) == []


def test_in_github_actions_each_token_is_masked(monkeypatch, capsys):
    # GitHub masks the secret's whole JSON value only
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv(
        "SYNAPSE_SERVICE_ACCOUNT_TOKENS", '{"3000001": "token-1", "3000002": "token-2"}'
    )
    assert tokens.load() == {"3000001": "token-1", "3000002": "token-2"}
    out = capsys.readouterr().out
    assert "::add-mask::token-1\n" in out and "::add-mask::token-2\n" in out
