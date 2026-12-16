# The environment's config, rendered from config/aws/ by src/tfvars.py (infra/deploy.sh). The
# JSON Schemas in schema/src/ validate it there, so these types repeat none of their rules.

variable "env" {
  description = "The environment: dev, prod or sandbox"
  type        = string
}

variable "aws_account" {
  description = "The AWS account the environment deploys to (AWS_ACCOUNT)"
  type        = string
}

variable "tags" {
  description = "Tags on every resource (TAGS)"
  type        = map(string)
}

variable "data_store_tags" {
  description = "Tags on every bucket that holds contributed data or its file paths (DATA_STORE_TAGS)"
  type        = map(string)
}

variable "synapse_endpoint" {
  description = "The Synapse stack's base URL (SYNAPSE.endpoint), which the sync pipeline indexes into"
  type        = string
}

variable "synapse_aws_account_ids" {
  description = "The AWS accounts of the Synapse stacks that read and write the provider buckets"
  type        = list(string)
}

variable "buckets" {
  description = "The provider buckets (BUCKETS), by bucket_name"
  type = map(object({
    # The Synapse user that creates the bucket's storage locations, so owner.txt lists it, and
    # that the sync pipeline signs in as
    service_account_id = string
    # The bucket's Synapse project (config/synapse/), which the sync pipeline indexes into
    project_name = string
    # owner.txt's other principals: synapse_owners' team IDs, then its user IDs
    owner_ids = list(string)
  }))
}

variable "audit" {
  description = "The provider buckets' audit trail (AUDIT)"
  type = object({
    object_lock_mode = string
    retention_days   = number
  })
}

variable "sync" {
  description = "How the sync pipeline indexes a batch (SYNC)"
  type = object({
    sidecar_filename             = string
    max_concurrency              = number
    tolerated_failure_percentage = number
    results_retention_days       = number
  })
}

variable "alarm_email" {
  description = "Where the sync pipeline's alarms are emailed (ALARM_EMAIL); empty for no email"
  type        = string
}

variable "lambda_errors_per_5_minutes" {
  description = "The errors in 5 minutes at which a Lambda function's Errors alarm goes off (LAMBDA_ERROR_ALARMS)"
  type        = number
}

variable "lambda_zips" {
  description = "The sync pipeline's Lambda bundles, which infra/deploy.sh builds"
  type = object({
    prepare = string
    sync    = string
  })
}
