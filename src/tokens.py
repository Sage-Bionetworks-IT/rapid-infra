"""
The tokens of the environment's service accounts, from SYNAPSE_SERVICE_ACCOUNT_TOKENS, a JSON
object of each account's token by its Synapse user ID (in CI, the GitHub environment's secret of
that name). infra/deploy.sh checks them before it plans any change:

    SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}' python -m src.tokens <env>

Each bucket's service account needs a token, and each token must be its account's: the deploy
puts it into the secret the sync pipeline signs in to Synapse with, as that account.
"""

import json
import os
import sys
import urllib.request

from src.utils import load_context_config

# The Synapse stack the sync pipeline indexes into
SYNAPSE = "https://repo-prod.prod.sagebase.org"


def token_user(token: str) -> str:
    """The Synapse user ID a token is of."""
    request = urllib.request.Request(
        f"{SYNAPSE}/repo/v1/userProfile", headers={"Authorization": f"Bearer {token}"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return str(json.load(response)["ownerId"])


def check(config: dict, tokens: dict, user_of=token_user) -> list:
    """
    The environment's service accounts, once each holds a token of its own; else ValueError,
    naming each account without one.
    """
    accounts = sorted({b["service_account_id"] for b in config.get("BUCKETS") or []})
    missing = [a for a in accounts if not tokens.get(a)]
    if missing:
        raise ValueError(f"SYNAPSE_SERVICE_ACCOUNT_TOKENS has no token of {', '.join(missing)}")
    wrong = [a for a in accounts if user_of(tokens[a]) != a]
    if wrong:
        raise ValueError(
            f"SYNAPSE_SERVICE_ACCOUNT_TOKENS' token of {', '.join(wrong)} is another user's"
        )
    return accounts


def main(env: str) -> None:
    tokens = json.loads(os.environ.get("SYNAPSE_SERVICE_ACCOUNT_TOKENS") or "{}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # GitHub masks the secret's whole JSON value, not each token in it
        for token in tokens.values():
            print(f"::add-mask::{token}")
    try:
        accounts = check(load_context_config(env), tokens)
    except ValueError as e:
        sys.exit(str(e))
    print(f"SYNAPSE_SERVICE_ACCOUNT_TOKENS holds the token of {', '.join(accounts) or 'no one'}")


if __name__ == "__main__":
    main(sys.argv[1])
