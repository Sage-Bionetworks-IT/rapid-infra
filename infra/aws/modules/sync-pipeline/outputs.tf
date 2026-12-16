output "pat_secrets" {
  description = "By service account ID, the name of the secret that holds its token"
  value       = local.pat_secrets
}
