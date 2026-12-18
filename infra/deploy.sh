#!/usr/bin/env bash
# Plans, then applies, one environment in one OpenTofu root (infra/): its audit trail, its sync
# pipeline, and each provider bucket with its Synapse project. CI does it
# (.github/workflows/aws-deploy.yaml), and a laptop does:
#   export AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}'
#   infra/deploy.sh plan <env>     # review the plan it shows, then
#   infra/deploy.sh apply <env>
#
# Both first put the functions' bundles in build/lambda/<env>/, which infra/pipeline.tf zips:
# prepare/, src/lambda_prepare with its wheels and the rddc-sidecar validator; sync/,
# src/lambda_sync with its wheels, each with src/telemetry.py; and explorer/, src/lambda_explorer
# with src/web. Then:
# plan:
#   1. Plans into build/<env>/infra.tfplan and shows it. In CI, it also writes the plan to the job
#      summary and sets the step output changes to true or false
#   2. Sets the step output secret_changes: true when a sync pipeline secret differs from its
#      service account's token, which a rotated token does
# apply:
#   1. Applies build/<env>/infra.tfplan: exactly the changes plan showed. When the state has moved
#      on since, tofu refuses the plan, and plan must run again
#   2. Puts each service account's token into the secret the sync pipeline signs in with, where
#      it differs, once Synapse says the token is that account's
#   3. Plans again, which must show no change, and checks that the state holds no token
#
# Each service account's Synapse provider gets its token only, and refuses it unless Synapse says
# it is that account's (infra/providers.tf). tofu gets the tokens on a pipe, as an ephemeral
# variable that no state or plan file holds, so no process's environment holds them. The state
# is in infra/state.yaml's bucket, which is deployed by hand, once per account. The Synapse
# provider is built from its repository (infra/synapse-provider.sh), with Go.
set -euo pipefail
usage="usage: infra/deploy.sh plan|apply <env>"
command=${1:?$usage}
env_name=${2:?$usage}
[[ $command == plan || $command == apply ]] || { echo "$usage" >&2; exit 1; }
cd "$(dirname "$0")/.."
[ -f "config/aws/${env_name}.yaml" ] || { echo "no config/aws/${env_name}.yaml" >&2; exit 1; }
build="$PWD/build/$env_name"
tokens=${SYNAPSE_SERVICE_ACCOUNT_TOKENS:-"{}"}
unset SYNAPSE_SERVICE_ACCOUNT_TOKENS SYNAPSE_AUTH_TOKEN
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  # GitHub masks the secret's whole JSON value, not each token in it
  jq -r '.[] | "::add-mask::\(.)"' <<< "$tokens"
fi
export AWS_REGION=us-east-1 TF_VAR_env=$env_name TF_IN_AUTOMATION=1
# An assignment, so a failed build stops the deploy
provider_config=$(infra/synapse-provider.sh "$PWD/build/providers")
eval "$provider_config"

# tofu with the tokens, as synapse_tokens on a pipe, after the subcommand
tofu_with_tokens() {
  tofu -chdir=infra "$1" -input=false -var-file=<(jq -r '"synapse_tokens = \(tojson)"' <<< "$tokens") "${@:2}"
}

# Of the map {"<service account>": "<secret>"} on stdin, each "<service account> <secret>" whose
# secret differs from the service account's token, as a secret with no value yet does
stale_secrets() {
  jq -r 'to_entries[] | "\(.key) \(.value)"' |
    while read -r service_account secret; do
      token=$(jq -er --arg a "$service_account" '.[$a]' <<< "$tokens") ||
        { echo "SYNAPSE_SERVICE_ACCOUNT_TOKENS has no token of $service_account" >&2; exit 1; }
      current=$(aws secretsmanager get-secret-value --secret-id "$secret" \
        --query SecretString --output text 2> /dev/null || true)
      [ "$current" = "$token" ] || echo "$service_account $secret"
    done
}

# A run function's bundle: the wheels of its requirements.txt, for Python 3.13 on arm64 Linux, each
# checked against its pinned hash, then its modules and src/telemetry.py
bundle() {
  rm -rf "$1"
  python3 -m pip install --quiet --no-cache-dir --no-compile --require-hashes --no-deps \
    --platform manylinux2014_aarch64 --platform manylinux_2_28_aarch64 --implementation cp \
    --python-version 3.13 --only-binary=:all: --target "$1" -r "$2/requirements.txt"
  # synapseclient's wheel installs a sample home/runner/.synapseConfig data file. The console
  # scripts in bin/, and each RECORD that hashes them, name the Python that ran pip, so a build by
  # another Python, such as the apply job's after a long approval wait, would zip differently
  rm -rf "$1/home" "$1/bin" "$1"/*.dist-info/RECORD
  cp "$2"/*.py src/telemetry.py "$1"
}
sync_bundle="$PWD/build/lambda/$env_name/sync"
bundle "$sync_bundle" src/lambda_sync
# Prepare's bundle, with the validator's arm64 Linux build, checked against its pinned hash
prepare_bundle="$PWD/build/lambda/$env_name/prepare"
bundle "$prepare_bundle" src/lambda_prepare
infra/rddc-sidecar.sh "$prepare_bundle" aarch64-unknown-linux-musl
# The run explorer's modules, and the theme and logo it inlines
explorer_bundle="$PWD/build/lambda/$env_name/explorer"
rm -rf "$explorer_bundle"
mkdir -p "$explorer_bundle"
cp src/lambda_explorer/*.py "$explorer_bundle"
cp -r src/web "$explorer_bundle/web"

tofu -chdir=infra init -input=false -reconfigure -lockfile=readonly > /dev/null

case $command in
plan)
  mkdir -p "$build"
  rc=0
  tofu_with_tokens plan -detailed-exitcode -out="$build/infra.tfplan" || rc=$?
  [ "$rc" -ne 1 ] || exit 1
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    { echo "### Plan ($env_name)"; echo '```'; tofu -chdir=infra show -no-color "$build/infra.tfplan"; echo '```'; } \
      >> "$GITHUB_STEP_SUMMARY"
  fi
  # The service accounts the plan leaves, so a new one's secret is in it and a retired one's is not
  stale=$(tofu -chdir=infra show -json "$build/infra.tfplan" |
    jq '.planned_values.outputs.synapse_pat_secrets.value // {}' | stale_secrets)
  [ -z "$stale" ] || echo "These sync pipeline secrets differ from their tokens: $(cut -d' ' -f2 <<< "$stale" | tr '\n' ' ')"
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "changes=$([ "$rc" -eq 2 ] && echo true || echo false)" >> "$GITHUB_OUTPUT"
    echo "secret_changes=$([ -n "$stale" ] && echo true || echo false)" >> "$GITHUB_OUTPUT"
  fi
  ;;
apply)
  tofu_with_tokens apply "$build/infra.tfplan"
  stale=$(tofu -chdir=infra output -json synapse_pat_secrets | stale_secrets)
  endpoint=$(tofu -chdir=infra output -raw synapse_endpoint)
  while read -r service_account secret; do
    [ -n "$service_account" ] || continue
    token=$(jq -jr --arg a "$service_account" '.[$a]' <<< "$tokens")
    # The pipeline signs in with it as the service account, so it must be that account's. The
    # header goes to curl on stdin, so the token is never in a process's arguments
    owner=$(printf 'Authorization: Bearer %s\n' "$token" |
      curl -fsS -H @- "$endpoint/repo/v1/userProfile" | jq -r .ownerId)
    [ "$owner" = "$service_account" ] ||
      { echo "SYNAPSE_SERVICE_ACCOUNT_TOKENS' token of $service_account is user $owner's" >&2; exit 1; }
    printf %s "$token" | aws secretsmanager put-secret-value --secret-id "$secret" \
      --secret-string file:///dev/stdin > /dev/null
    echo "Put the token of $service_account into $secret"
  done <<< "$stale"
  rc=0
  tofu_with_tokens plan -detailed-exitcode || rc=$?
  [ "$rc" -eq 0 ] || { echo "The plan after the apply is not empty (exit code $rc)" >&2; exit 1; }
  state=$(tofu -chdir=infra state pull)
  ! grep -qFf <(jq -r '.[]' <<< "$tokens") <<< "$state" || { echo "The state holds a token" >&2; exit 1; }
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    tofu -chdir=infra output -json projects | jq -r --arg env "$env_name" \
      '"### Synapse projects (\($env))", "| Bucket | Project | sts folder |", "|---|---|---|",
       (to_entries[] | "| `\(.key)` | \(.value.project_id) | \(.value.sts_folder_id) |")' >> "$GITHUB_STEP_SUMMARY"
  fi
  ;;
esac
