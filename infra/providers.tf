locals {
  region = "us-east-1"
}

provider "aws" {
  region = local.region
  # Credentials for any other account fail the plan
  allowed_account_ids = [local.config.AWS_ACCOUNT]

  default_tags {
    tags = merge(local.config.TAGS, { Environment = var.env, ManagedBy = "opentofu:rapid-infra" })
  }
}

# One instance per service account, which only its buckets use (buckets.tf). Each gets that
# account's token only, and refuses it, at every plan and apply, unless Synapse says it is that
# account's: a token stored under the wrong account changes nothing. Dropping the last bucket of a
# service account drops its instance, which OpenTofu needs to forget the bucket's resources: take
# them out of the state first (docs/develop/deploy.md)
provider "synapse" {
  alias    = "service_account"
  for_each = local.service_accounts

  auth_token       = var.synapse_tokens[each.key]
  allowed_user_ids = [each.key]
  repo_endpoint    = "${local.config.SYNAPSE.endpoint}/repo/v1"
  # A stack's file API is on its file- host, such as file-prod.prod.sagebase.org: the provider
  # refuses a repo_endpoint and a file_endpoint that it does not know as one stack's pair
  file_endpoint = "${replace(local.config.SYNAPSE.endpoint, "//repo-", "//file-")}/file/v1"
}
