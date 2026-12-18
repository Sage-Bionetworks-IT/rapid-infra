output "pat_secrets" {
  description = "By service account ID, the name of the secret that holds its token"
  value       = local.pat_secrets
}

output "roles" {
  description = "The ARNs of the roles each provider bucket's policy grants S3 access: the run's, Prepare's and Sync's"
  value = {
    run     = aws_iam_role.state_machine.arn
    prepare = aws_iam_role.function["prepare"].arn
    file    = aws_iam_role.function["sync"].arn
  }
}
