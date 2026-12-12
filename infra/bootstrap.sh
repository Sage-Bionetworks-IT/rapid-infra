#!/usr/bin/env bash
# One-time setup of an environment's account, before its first `pulumi up` (docs/develop/deploy.md):
#   AWS_PROFILE=<profile> infra/bootstrap.sh <env>
# - the Pulumi state bucket, {PROJECT_NAME}-<env>-pulumi-state-<account>: versioned, Block Public
#   Access, owner-enforced, SSE-S3, HTTPS only (the stack adds its replication); the AWS half's
#   stack is under /aws, the apply executor's Synapse stacks under /synapse
# - the KMS key (alias/{PROJECT_NAME}-<env>-pulumi, rotated yearly) of both halves' Pulumi secrets
# - 365-day retention on aws/spans, the account's OpenTelemetry spans (Vanta: "Server logs
#   retained for 365 days"); X-Ray Transaction Search must already send spans there
# Safe to run again: each step leaves what exists alone.
set -euo pipefail
env_name=${1:?usage: bootstrap.sh <env>}
region=${AWS_REGION:-us-east-1}
account=$(aws sts get-caller-identity --query Account --output text)
prefix=rapid-${env_name}
bucket=${prefix}-pulumi-state-${account}
alias=alias/${prefix}-pulumi

if ! aws s3api head-bucket --bucket "$bucket" 2>/dev/null; then
  aws s3api create-bucket --bucket "$bucket" --region "$region" >/dev/null
fi
aws s3api put-public-access-block --bucket "$bucket" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-ownership-controls --bucket "$bucket" \
  --ownership-controls 'Rules=[{ObjectOwnership=BucketOwnerEnforced}]'
aws s3api put-bucket-encryption --bucket "$bucket" --server-side-encryption-configuration \
  '{"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}'
aws s3api put-bucket-versioning --bucket "$bucket" --versioning-configuration Status=Enabled
aws s3api put-bucket-policy --bucket "$bucket" --policy "{\"Version\": \"2012-10-17\", \"Statement\": [{
  \"Sid\": \"DenyInsecureTransport\", \"Effect\": \"Deny\", \"Principal\": {\"AWS\": \"*\"},
  \"Action\": \"s3:*\", \"Resource\": [\"arn:aws:s3:::$bucket\", \"arn:aws:s3:::$bucket/*\"],
  \"Condition\": {\"Bool\": {\"aws:SecureTransport\": \"false\"}}}]}"
aws s3api put-bucket-tagging --bucket "$bucket" --tagging \
  "TagSet=[{Key=Environment,Value=$env_name},{Key=ManagedBy,Value=infra/bootstrap.sh},{Key=VantaContainsUserData,Value=false},{Key=VantaDescription,Value=Pulumi state of rapid-infra $env_name}]"

key=$(aws kms describe-key --key-id "$alias" --query KeyMetadata.Arn --output text 2>/dev/null || true)
if [ -z "$key" ]; then
  key=$(aws kms create-key --description "rapid-infra $env_name: Pulumi secrets" \
    --tags TagKey=Environment,TagValue="$env_name" --query KeyMetadata.Arn --output text)
  aws kms create-alias --alias-name "$alias" --target-key-id "$key"
fi
aws kms enable-key-rotation --key-id "$key"

aws logs put-retention-policy --log-group-name aws/spans --retention-in-days 365 --region "$region"
destination=$(aws xray get-trace-segment-destination --region "$region" --query Destination --output text)
[ "$destination" = CloudWatchLogs ] || echo "warning: X-Ray Transaction Search is off ($destination): no spans reach aws/spans" >&2

echo "state: s3://$bucket   secrets key: $key"
echo "next:  cd infra && pulumi login s3://$bucket/aws"
echo "       pulumi stack init $env_name --secrets-provider 'awskms://$alias?region=$region'  (once)"
echo "       pulumi config set aws:region $region && pulumi config set rapid:pulumiKeyArn $key"
