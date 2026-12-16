#!/usr/bin/env bash
# Plans, then applies, one environment's AWS resources (infra/aws), as CI does
# (.github/workflows/aws-deploy.yaml) and a laptop does:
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
#      the job summary and sets the step output changes to true or false
# apply:
#   1. Applies build/<env>/aws.tfplan: exactly the changes plan showed. When the state has moved
#      on since, tofu refuses the plan, and plan must run again
#   2. Puts each service account's token into the secret the sync pipeline signs in with, where it
#      differs
#   3. Plans again, which must show no change, and writes the root's outputs to
#      build/<env>/outputs.json
#
# The state is in infra/state.yaml's bucket and key, which a maintainer deploys once per account.
set -euo pipefail
usage="usage: infra/deploy.sh plan|apply <env>"
command=${1:?$usage}
env_name=${2:?$usage}
cd "$(dirname "$0")/.."
[ -f "config/aws/${env_name}.yaml" ] || { echo "no config/aws/${env_name}.yaml" >&2; exit 1; }
build="$PWD/build/$env_name"
# The state and plan encryption's key is the environment's, so every tofu command needs env
export AWS_REGION=us-east-1 TF_VAR_env=$env_name TF_IN_AUTOMATION=1
account=$(aws sts get-caller-identity --query Account --output text)

aws_tofu() { tofu -chdir=infra/aws "$@"; }
aws_tofu init -input=false -reconfigure -lockfile=readonly \
  -backend-config="bucket=rapid-${env_name}-tofu-state-${account}" \
  -backend-config="key=aws/${env_name}.tfstate" > /dev/null

case $command in
plan)
  mkdir -p "$build"
  python -m src.tfvars "$env_name" "$build"
  python -m src.tokens "$env_name"
  rc=0
  aws_tofu plan -input=false -detailed-exitcode -var-file="$build/aws.tfvars.json" \
    -out="$build/aws.tfplan" || rc=$?
  [ "$rc" -ne 1 ] || exit 1
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    { echo "### AWS plan ($env_name)"; echo '```'; aws_tofu show -no-color "$build/aws.tfplan"; echo '```'; } \
      >> "$GITHUB_STEP_SUMMARY"
  fi
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "changes=$([ "$rc" -eq 2 ] && echo true || echo false)" >> "$GITHUB_OUTPUT"
  fi
  ;;
apply)
  aws_tofu apply -input=false "$build/aws.tfplan"
  aws_tofu output -json synapse_pat_secrets | jq -r 'to_entries[] | "\(.key) \(.value)"' |
    while read -r service_account secret; do
      token=$(jq -er --arg a "$service_account" '.[$a]' <<< "$SYNAPSE_SERVICE_ACCOUNT_TOKENS")
      current=$(aws secretsmanager get-secret-value --secret-id "$secret" \
        --query SecretString --output text 2> /dev/null || true)
      if [ "$current" != "$token" ]; then
        # From stdin, so the token is never in a process's arguments
        printf %s "$token" | aws secretsmanager put-secret-value --secret-id "$secret" \
          --secret-string file:///dev/stdin > /dev/null
        echo "Put the token of $service_account into $secret"
      fi
    done
  rc=0
  aws_tofu plan -input=false -detailed-exitcode -var-file="$build/aws.tfvars.json" || rc=$?
  [ "$rc" -eq 0 ] || { echo "The plan after the apply is not empty (exit code $rc)" >&2; exit 1; }
  aws_tofu output -json > "$build/outputs.json"
  ;;
*)
  echo "$usage" >&2
  exit 1
  ;;
esac
