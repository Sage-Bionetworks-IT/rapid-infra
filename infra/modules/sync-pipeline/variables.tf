variable "prefix" {
  description = "What every name starts with: rapid-<env>"
  type        = string
}

variable "account" {
  description = "The AWS account the pipeline is in"
  type        = string
}

variable "region" {
  description = "The AWS region the pipeline is in"
  type        = string
}

variable "buckets" {
  description = "The provider buckets the pipeline indexes, by name: each one's Synapse project, service account, source and contributor"
  type = map(object({
    project_name       = string
    service_account_id = string
    source_id          = string
    contributor_id     = string
    # The IDs of each notify list
    notify = object({ contributors = list(string), failure = list(string), success = list(string) })
  }))
}

variable "synapse_endpoint" {
  description = "The Synapse stack's base URL, which the Synapse steps sign in to"
  type        = string
}

variable "synapse_aws_account_ids" {
  description = "The AWS accounts of the Synapse stacks, whose upload sessions name the Synapse user who uploads (SYNAPSE.aws_account_ids)"
  type        = list(string)
}

variable "sync" {
  description = "How the pipeline indexes a batch (SYNC)"
  type = object({
    sidecar_filename             = string
    files_per_batch              = number
    max_concurrency              = number
    tolerated_failure_percentage = number
    results_retention_days       = number
  })
}

variable "alarm_email" {
  description = "Where the alarms are emailed (ALARM_EMAIL); empty for no email"
  type        = string
}

variable "lambda_errors_per_5_minutes" {
  description = "The errors in 5 minutes at which a Lambda function's Errors alarm goes off"
  type        = number
}

variable "lambda_zips" {
  description = "The Lambda bundles' zip files and their SHA-256 (base64): prepare holds src/lambda_prepare with the rddc-sidecar validator, sync src/lambda_sync with its requirements, and explorer src/lambda_explorer with src/web"
  type = object({
    prepare  = object({ path = string, hash = string })
    sync     = object({ path = string, hash = string })
    explorer = object({ path = string, hash = string })
  })
}

variable "spans_log_group_exists" {
  description = "Whether the account's aws/spans exists: X-Ray makes it when Transaction Search is first turned on, and only then can this module keep it 365 days"
  type        = bool
}

variable "data_store_tags" {
  description = "Tags on the results bucket, whose results list file paths"
  type        = map(string)
}
