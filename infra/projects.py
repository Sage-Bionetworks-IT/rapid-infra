"""
Applies the Synapse project of each bucket as the bucket's service account (service_account_id):
the project's synapseformation template (src/synapse_template.py), as the Pulumi stack
<env>-<bucket_name> (src/synapse_stack.py), with that service account's token.
infra/deploy.sh runs it after `pulumi up`, which made each bucket and its owner.txt:

    SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}' \\
    PULUMI_BACKEND_URL=s3://rapid-<env>-pulumi-state-<account>/synapse \\
    PULUMI_SECRETS_PROVIDER='awskms://alias/rapid-<env>-pulumi?region=<region>' \\
        python projects.py <env>

SYNAPSE_SERVICE_ACCOUNT_TOKENS holds each service account's token, by its Synapse user ID; in CI
it is the GitHub environment's secret of that name. A token must be its account's: each one is
checked against Synapse first.

Each project is applied even when another fails in Pulumi; the run then fails, naming each
bucket whose project failed. Any other error stops the run at once, such as a stack whose state
holds its token (synapse_stack.StateHoldsToken).
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

from pulumi.automation import CommandError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import synapse_stack  # noqa: E402
from src.synapse_template import compile_projects, load_template  # noqa: E402
from src.utils import load_context_config  # noqa: E402


def token_user(endpoint: str, token: str) -> str:
    """The Synapse user ID a token is of."""
    request = urllib.request.Request(
        f"{endpoint}/repo/v1/userProfile", headers={"Authorization": f"Bearer {token}"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return str(json.load(response)["ownerId"])


def main(env: str) -> None:
    config = load_context_config(env, config_dir=str(ROOT / "config/aws"))
    projects = compile_projects(
        load_template(ROOT / f"config/synapse/{env}.yaml"), config.get("BUCKETS") or []
    )
    if not projects:
        print("No bucket in config: no Synapse project to apply")
        return
    tokens = json.loads(os.environ.get("SYNAPSE_SERVICE_ACCOUNT_TOKENS") or "{}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Masks each token on its own: the secret's whole value is masked already
        for token in tokens.values():
            print(f"::add-mask::{token}")
    accounts = sorted({p["serviceAccountId"] for p in projects.values()})
    missing = [a for a in accounts if a not in tokens]
    if missing:
        sys.exit(f"SYNAPSE_SERVICE_ACCOUNT_TOKENS has no token of {', '.join(missing)}")
    endpoint = config["SYNAPSE"]["endpoint"]
    for account in accounts:
        if token_user(endpoint, tokens[account]) != account:
            sys.exit(f"SYNAPSE_SERVICE_ACCOUNT_TOKENS' token of {account} is another user's")
    failed = []
    for bucket, project in projects.items():
        account = project["serviceAccountId"]
        print(f"{bucket}: applying its project as service account {account}")
        try:
            up = synapse_stack.apply(
                synapse_stack.stack(
                    env,
                    bucket,
                    project["template"],
                    endpoint=endpoint,
                    backend_url=os.environ["PULUMI_BACKEND_URL"],
                    secrets_provider=os.environ["PULUMI_SECRETS_PROVIDER"],
                ),
                tokens[account],
                endpoint,
            )
        except CommandError as e:
            # One project's failure holds back no other project's change, such as an ACL that
            # removes access
            print(f"{bucket}: its project failed to apply: {e}", file=sys.stderr)
            failed.append(bucket)
            continue
        print(f"{bucket}: project {up.outputs['project'].value}, {up.summary.resource_changes}")
    if failed:
        sys.exit(f"These buckets' projects failed to apply: {', '.join(failed)}")


if __name__ == "__main__":
    main(sys.argv[1])
