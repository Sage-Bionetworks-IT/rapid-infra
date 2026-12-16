"""
A bucket's Synapse project as a Pulumi stack: its synapseformation template
(src/synapse_template.py), applied as one Synapse user with that user's token. CI
(infra/projects.py), the apply executor (src/lambda_apply/apply.py) and the local stack
(tools/local_stack.py) all apply a project this way, so whichever applies it, a bucket's project
is the one stack <environment>-<bucket_name> of the Pulumi project PROJECT.

The token reaches synapseformation only through this process's SYNAPSE_AUTH_TOKEN, which its
providers' process inherits with SYNAPSEFORMATION_ENDPOINT, the Synapse it is for;
SYNAPSEFORMATION_REQUIRE_TOKEN makes them refuse any other credential. The token is never a
Pulumi input, config or output, and apply() fails a stack whose state holds it.

The apply image copies this file next to apply.py, so it imports nothing from src/.
"""

import contextlib
import json
import os

from pulumi import automation as auto

PROJECT = "rapid-synapse"
TOKEN_ENV = ("SYNAPSE_AUTH_TOKEN", "SYNAPSEFORMATION_ENDPOINT", "SYNAPSEFORMATION_REQUIRE_TOKEN")


class StateHoldsToken(Exception):
    """A stack's state holds the token it was applied with."""


def stack(
    environment: str,
    bucket: str,
    template: dict,
    *,
    endpoint: str,
    backend_url: str,
    secrets_provider: str,
    work_dir: str | None = None,
    pulumi_home: str | None = None,
) -> auto.Stack:
    """
    The stack <environment>-<bucket> of the bucket's template, in backend_url, its secrets under
    secrets_provider. It records endpoint as its Synapse, which synapseformation compares with
    the one it is applied against.
    """
    from synapseformation.engine import build_program

    name = f"{environment}-{bucket}"
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
    return auto.create_or_select_stack(
        stack_name=name,
        project_name=PROJECT,
        program=build_program(template, environment=endpoint),
        opts=auto.LocalWorkspaceOptions(
            work_dir=work_dir,
            pulumi_home=pulumi_home,
            secrets_provider=secrets_provider,
            # A new work dir has no Pulumi.<stack>.yaml: the stack's settings are given every
            # time, not read from one an earlier apply wrote
            stack_settings={name: auto.StackSettings(secrets_provider=secrets_provider)},
            project_settings=auto.ProjectSettings(
                name=PROJECT, runtime="python", backend=auto.ProjectBackend(url=backend_url)
            ),
        ),
    )


@contextlib.contextmanager
def as_user(token: str, endpoint: str):
    """synapseformation's credential and Synapse, for the block only."""
    before = {name: os.environ.get(name) for name in TOKEN_ENV}
    os.environ.update(
        SYNAPSE_AUTH_TOKEN=token,
        SYNAPSEFORMATION_ENDPOINT=endpoint,
        SYNAPSEFORMATION_REQUIRE_TOKEN="1",
    )
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def apply(
    project_stack: auto.Stack,
    token: str,
    endpoint: str,
    *,
    on_event=None,
    on_output=print,
    step=lambda name: contextlib.nullcontext(),
) -> auto.UpResult:
    """
    Apply the stack as the token's user: `up`, which refreshes first so that whatever changed by
    hand is put back; then the check that Synapse matches the template, a refresh and a preview
    that each expect no changes; then the check that the state holds no trace of the token.
    step(name) wraps each of the three, as a span does.
    """
    with as_user(token, endpoint):
        with step("pulumi up"):
            up = project_stack.up(refresh=True, on_event=on_event, on_output=on_output)
        with step("check synapse matches the template"):
            project_stack.refresh(expect_no_changes=True, on_output=on_output)
            project_stack.preview(expect_no_changes=True, on_output=on_output)
    with step("check the state holds no token"):
        if token in json.dumps(project_stack.export_stack().deployment):
            raise StateHoldsToken("the stack's state holds the token it was applied with")
    return up
