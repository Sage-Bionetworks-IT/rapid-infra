output "bucket" {
  description = "The bucket's name"
  value       = aws_s3_bucket.this.bucket
}

output "policy" {
  description = "The bucket policy's JSON"
  value       = local.policy
}

output "tags" {
  description = "The bucket's own tags"
  value       = aws_s3_bucket.this.tags
}
