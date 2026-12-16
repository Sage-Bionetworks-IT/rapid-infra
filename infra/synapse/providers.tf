# Every request goes to the configured Synapse stack, with the service account's token only
provider "synapse" {
  auth_token    = var.synapse_token
  repo_endpoint = var.repo_endpoint
  file_endpoint = var.file_endpoint
}
