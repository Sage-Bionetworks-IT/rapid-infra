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

variable "synapse_aws_account_ids" {
  description = "The AWS accounts of the Synapse stacks that read and write the provider buckets"
  type        = list(string)
}

variable "buckets" {
  description = "The provider buckets (BUCKETS), by bucket_name"
  type = map(object({
    # The Synapse user that creates the bucket's storage locations, so owner.txt lists it
    service_account_id = string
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
