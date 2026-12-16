# Every request goes to the configured Synapse stack, with the service account's token only
provider "synapse" {
  auth_token    = var.synapse_token
  repo_endpoint = var.repo_endpoint
  file_endpoint = var.file_endpoint
}

provider "aws" {
  region = "us-east-1"
  # Credentials for any other account fail the plan
  allowed_account_ids = [var.aws_account]

  default_tags {
    tags = merge(var.tags, { Environment = var.env, ManagedBy = "opentofu:rapid-infra" })
  }
}
