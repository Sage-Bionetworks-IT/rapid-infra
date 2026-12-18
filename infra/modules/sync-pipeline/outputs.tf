output "pat_secrets" {
  description = "By service account ID, the name of the secret that holds its token"
  value       = local.pat_secrets
}

output "prepare_role" {
  description = "The ARN of Prepare's role, which each provider bucket's policy grants its sidecars and its listing"
  value       = aws_iam_role.function["prepare"].arn
}
