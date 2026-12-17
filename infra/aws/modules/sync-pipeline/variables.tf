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
  description = "The provider buckets the pipeline indexes, by name: each one's Synapse project and service account"
  type = map(object({
    project_name       = string
    service_account_id = string
  }))
}

variable "synapse_endpoint" {
  description = "The Synapse stack's base URL, which the Synapse steps sign in to"
  type        = string
}

variable "synapse_in_a_box" {
  description = "Whether the pipeline runs on a synapse-in-a-box sandbox: its LocalStack runs the functions, and its AWS emulator every other service"
  type        = bool
  default     = false
}

variable "sync" {
  description = "How the pipeline indexes a batch (SYNC)"
  type = object({
    sidecar_filename             = string
    max_concurrency              = number
    tolerated_failure_percentage = number
    results_retention_days       = number
    lambda_architecture          = string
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
  description = "The Lambda bundles' zip files: prepare holds src/lambda_prepare, sync src/lambda_sync with its requirements"
  type = object({
    prepare = string
    sync    = string
  })
}

variable "data_store_tags" {
  description = "Tags on the results bucket, whose results list file paths"
  type        = map(string)
}
