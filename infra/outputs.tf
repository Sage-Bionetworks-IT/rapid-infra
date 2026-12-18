output "synapse_endpoint" {
  description = "The Synapse stack's base URL (SYNAPSE.endpoint), where infra/deploy.sh checks each token's user"
  value       = local.config.SYNAPSE.endpoint
}

output "synapse_pat_secrets" {
  description = "By service account ID, the secret infra/deploy.sh puts its token into, which the sync pipeline signs in with"
  value       = length(module.sync_pipeline) > 0 ? module.sync_pipeline[0].pat_secrets : {}
}

output "projects" {
  description = "By bucket, its project's Synapse ID and its sts folder's, which tools/contribute.py takes"
  value       = { for name, b in module.provider_bucket : name => { project_id = b.project_id, sts_folder_id = b.sts_folder_id } }
}
