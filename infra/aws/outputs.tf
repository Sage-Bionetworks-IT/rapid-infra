output "synapse_pat_secrets" {
  description = "By service account ID, the secret infra/deploy.sh puts its token into, which the sync pipeline signs in with"
  value       = length(module.sync_pipeline) > 0 ? module.sync_pipeline[0].pat_secrets : {}
}
