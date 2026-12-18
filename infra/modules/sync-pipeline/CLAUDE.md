# infra/modules/sync-pipeline/

- No shared resource lists every bucket, the dashboard included. Each bucket's wiring is its own `for_each = var.buckets` resources (both sidecar rules, their targets and the SSM parameter), the only ones a dropped bucket destroys.
- Shared IAM policies match by name pattern instead of listing buckets: secrets `${var.prefix}-synapse-pat-*`, parameters `${local.bucket_parameters}/*`, rules `${local.rule_name}-*`. Prepare's access to each bucket is in that bucket's own policy, `infra/modules/provider-bucket/bucket.tf`.
- ARNs are built from names in `locals` (`function_arns`, `results_arn`, ...), never read from resource attributes, because the policies that name them come first.
- Every alarm's name starts with `var.prefix`, because the alarm topic's policy accepts only those alarms.
- Vanta's AWS tests require an Errors alarm on every Lambda function, an age alarm of 5000 s or less on every SQS queue, and 365 days' retention on every log group.
- Only X-Ray can make `aws/spans` (CloudWatch Logs reserves `aws/`), so `tracing.tf` keeps it only once it exists, and `infra/pipeline.tf` imports it.
