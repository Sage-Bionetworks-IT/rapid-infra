output "provider_buckets" {
  description = "Each provider bucket, by name: its ARN and its service account"
  value = {
    for name, b in var.buckets : name => {
      arn                = "arn:aws:s3:::${name}"
      service_account_id = b.service_account_id
    }
  }
}

output "synapse_pat_secrets" {
  description = "By service account ID, the secret infra/deploy.sh puts its token into, which the sync pipeline signs in with"
  value       = length(module.sync_pipeline) > 0 ? module.sync_pipeline[0].pat_secrets : {}
}
