locals {
  region = "us-east-1"
}

provider "aws" {
  region = local.region
  # Credentials for any other account fail the plan
  allowed_account_ids = [var.aws_account]

  default_tags {
    tags = merge(var.tags, { Environment = var.env, ManagedBy = "opentofu:rapid-infra" })
  }
}
