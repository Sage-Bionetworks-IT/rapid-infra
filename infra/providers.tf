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
