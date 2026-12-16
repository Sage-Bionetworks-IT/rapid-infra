#!/usr/bin/env bash
# Plans, then applies, one environment's audit trail and sync pipeline (infra/aws), then each
# bucket's root (infra/bucket): its bucket, then its Synapse project. CI does it
# (.github/workflows/aws-deploy.yaml), and a laptop does:
#   export AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}'
#   infra/deploy.sh plan <env>     # review the plan it shows, then
#   infra/deploy.sh apply <env>
#
# plan:
#   1. Writes build/<env>/: the root module's variables, rendered from config/aws/ (which loading
#      validates), and the sync pipeline's Lambda bundles (src/tfvars.py)
#   2. Checks that SYNAPSE_SERVICE_ACCOUNT_TOKENS holds each bucket's service account's own token
#      (src/tokens.py), before anything changes
#   3. Plans the root into build/<env>/aws.tfplan and shows it. In CI, it also writes the plan to
#      the job summary and sets the step output aws_changes to true or false
#   4. Sets the step output secret_changes: true when a sync pipeline secret differs from its
#      service account's token, which a rotated token does
#   5. Plans each bucket's root into build/<env>/buckets/ (src/projects.py), and sets the step
#      output bucket_changes
# apply:
#   1. Checks the tokens again: the apply job's are its own GitHub environment's copy
#   2. Applies build/<env>/aws.tfplan: exactly the changes plan showed. When the state has moved
#      on since, tofu refuses the plan, and plan must run again
#   3. Puts each service account's token into the secret the sync pipeline signs in with, where it
#      differs
#   4. Plans again, which must show no change
#   5. Applies each bucket's plan that changes something, with its service account's token, and
#      checks what it leaves (src/projects.py). It comes after the AWS apply: each bucket's policy
#      names the sync pipeline's roles, and S3 refuses a policy that names a role that does not
#      exist
#
# The state is in infra/state.yaml's bucket and key, which are deployed by hand, once per
# account. The Synapse provider is built from its repository (infra/synapse-provider.sh), with Go.
# Only src/tokens.py, src/projects.py and the secret writes get SYNAPSE_SERVICE_ACCOUNT_TOKENS.
set -euo pipefail
usage="usage: infra/deploy.sh plan|apply <env>"
command=${1:?$usage}
env_name=${2:?$usage}
cd "$(dirname "$0")/.."
# Before anything is built: config/aws/<env>.yaml, .yml or .json
[ -n "$(compgen -G "config/aws/${env_name}.*")" ] || { echo "no config/aws/${env_name}.yaml" >&2; exit 1; }
build="$PWD/build/$env_name"
# The state and plan encryption's key is the environment's, so every tofu command needs env
export AWS_REGION=us-east-1 TF_VAR_env=$env_name TF_IN_AUTOMATION=1
account=$(aws sts get-caller-identity --query Account --output text)
# An assignment, so a failed build stops the deploy
provider_config=$(infra/synapse-provider.sh "$PWD/build/providers")
eval "$provider_config"

aws_tofu() { env -u SYNAPSE_SERVICE_ACCOUNT_TOKENS tofu -chdir=infra/aws "$@"; }

# Each "<service account> <secret>" whose secret differs from the service account's token. A
# secret the state does not hold yet is in the plan
stale_secrets() {
  { aws_tofu output -json synapse_pat_secrets 2> /dev/null || echo '{}'; } |
    jq -r 'to_entries[] | "\(.key) \(.value)"' |
    while read -r service_account secret; do
      token=$(jq -er --arg a "$service_account" '.[$a]' <<< "$SYNAPSE_SERVICE_ACCOUNT_TOKENS") ||
        { echo "SYNAPSE_SERVICE_ACCOUNT_TOKENS has no token of $service_account" >&2; exit 1; }
      current=$(aws secretsmanager get-secret-value --secret-id "$secret" \
        --query SecretString --output text 2> /dev/null || true)
      [ "$current" = "$token" ] || echo "$service_account $secret"
    done
}
aws_tofu init -input=false -reconfigure -lockfile=readonly \
  -backend-config="bucket=rapid-${env_name}-tofu-state-${account}" \
  -backend-config="key=aws/${env_name}.tfstate" > /dev/null

case $command in
plan)
  mkdir -p "$build"
  env -u SYNAPSE_SERVICE_ACCOUNT_TOKENS python -m src.tfvars "$env_name" "$build"
  python -m src.tokens "$env_name"
  rc=0
  aws_tofu plan -input=false -detailed-exitcode -var-file="$build/aws.tfvars.json" \
    -out="$build/aws.tfplan" || rc=$?
  [ "$rc" -ne 1 ] || exit 1
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    { echo "### AWS plan ($env_name)"; echo '```'; aws_tofu show -no-color "$build/aws.tfplan"; echo '```'; } \
      >> "$GITHUB_STEP_SUMMARY"
  fi
  stale=$(stale_secrets)
  [ -z "$stale" ] || echo "These sync pipeline secrets differ from their tokens: $(cut -d' ' -f2 <<< "$stale" | tr '\n' ' ')"
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "aws_changes=$([ "$rc" -eq 2 ] && echo true || echo false)" >> "$GITHUB_OUTPUT"
    echo "secret_changes=$([ -n "$stale" ] && echo true || echo false)" >> "$GITHUB_OUTPUT"
  fi
  python -m src.projects plan "$env_name" "$build"
  ;;
apply)
  python -m src.tokens "$env_name"
  aws_tofu apply -input=false "$build/aws.tfplan"
  stale=$(stale_secrets)
  while read -r service_account secret; do
    [ -n "$service_account" ] || continue
    # From stdin, so the token is never in a process's arguments
    jq -jer --arg a "$service_account" '.[$a]' <<< "$SYNAPSE_SERVICE_ACCOUNT_TOKENS" |
      aws secretsmanager put-secret-value --secret-id "$secret" \
        --secret-string file:///dev/stdin > /dev/null
    echo "Put the token of $service_account into $secret"
  done <<< "$stale"
  rc=0
  aws_tofu plan -input=false -detailed-exitcode -var-file="$build/aws.tfvars.json" || rc=$?
  [ "$rc" -eq 0 ] || { echo "The plan after the apply is not empty (exit code $rc)" >&2; exit 1; }
  python -m src.projects apply "$env_name" "$build"
  ;;
*)
  echo "$usage" >&2
  exit 1
  ;;
esac
