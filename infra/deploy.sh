#!/usr/bin/env bash
# Deploys one environment, as CI does (.github/workflows/aws-deploy.yaml) and a laptop does
# (docs/develop/deploy.md):
#   AWS_PROFILE=<profile> SYNAPSE_SERVICE_ACCOUNT_TOKENS='{"<user ID>": "<token>"}' \
#     infra/deploy.sh <env> [pulumi up options]
# 1. infra/state.yaml's CloudFormation stack, rapid-<env>-pulumi-state: the state bucket and the
#    key of the Pulumi secrets. When state.yaml is unchanged, the stack is left as it is.
# 2. pulumi up of the AWS stack named after the environment (infra/__main__.py), made on the first
#    deploy, its state under /aws. It refreshes first, so a change made by hand in AWS to a
#    resource the stack declares is put back. The backend is this process's PULUMI_BACKEND_URL, so
#    the machine's `pulumi login` stays as it is.
# 3. Each service account's Synapse projects (infra/projects.py), their state under /synapse
set -euo pipefail
env_name=${1:?usage: infra/deploy.sh <env> [pulumi up options]}
shift
cd "$(dirname "$0")"
# Before step 1, whose bucket and key outlive a deploy that fails
[ -f "../config/aws/${env_name}.yaml" ] || { echo "no config/aws/${env_name}.yaml" >&2; exit 1; }
export AWS_REGION=${AWS_REGION:-us-east-1}
region=$AWS_REGION
account=$(aws sts get-caller-identity --query Account --output text)
prefix=rapid-${env_name}
state="s3://${prefix}-pulumi-state-${account}"
secrets="awskms://alias/${prefix}-pulumi?region=${region}"

aws cloudformation deploy --region "$region" --stack-name "${prefix}-pulumi-state" \
  --template-file state.yaml --parameter-overrides "Environment=${env_name}" \
  --no-fail-on-empty-changeset

# --secrets-provider applies only when select creates the stack, and the Pulumi.<env>.yaml it
# writes stays on the machine that made it: every later deploy reads the provider from the state
export PULUMI_FALLBACK_TO_STATE_SECRETS_MANAGER=true
PULUMI_BACKEND_URL="${state}/aws" pulumi stack select --create "$env_name" --secrets-provider "$secrets"
PULUMI_BACKEND_URL="${state}/aws" pulumi up --refresh --stack "$env_name" "$@"

# synapseformation's providers run in a Python of their own, which must be the stack's
PATH="$PWD/.venv/bin:$PATH" PULUMI_BACKEND_URL="${state}/synapse" PULUMI_SECRETS_PROVIDER="$secrets" \
  python projects.py "$env_name"
