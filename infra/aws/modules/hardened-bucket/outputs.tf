output "bucket" {
  description = "The bucket's name"
  value       = aws_s3_bucket.this.bucket
}

output "policy" {
  description = "The bucket policy's JSON"
  value       = local.policy
}

output "versioning" {
  description = "The bucket's versioning, which Object Lock settings must wait for"
  value       = aws_s3_bucket_versioning.this.id
}

output "tags" {
  description = "The bucket's own tags"
  value       = aws_s3_bucket.this.tags
}
