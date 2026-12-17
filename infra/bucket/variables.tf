# One provider bucket and its Synapse project, rendered from config/aws/ and config/synapse/ by
# src/tfvars.py (bucket_vars) into build/<env>/buckets/<bucket>.tfvars.json. Loading the config
# validates it against schema/src/, so these types repeat none of its rules.

variable "env" {
  description = "The environment: dev, prod or sandbox"
  type        = string
}

variable "aws_account" {
  description = "The AWS account the environment deploys to (AWS_ACCOUNT)"
  type        = string
}

variable "tags" {
  description = "Tags on every AWS resource (TAGS)"
  type        = map(string)
}

variable "data_store_tags" {
  description = "Tags on the bucket, which holds contributed data (DATA_STORE_TAGS)"
  type        = map(string)
}

variable "synapse_aws_account_ids" {
  description = "The AWS accounts of the Synapse stacks that read and write the bucket"
  type        = list(string)
}

variable "repo_endpoint" {
  description = "The Synapse stack's repository service URL, as https://<host>/repo/v1"
  type        = string
}

variable "file_endpoint" {
  description = "The Synapse stack's file service URL, as https://<host>/file/v1"
  type        = string
}

# Ephemeral: tofu writes it to no state or plan file, so every plan and apply is given it again
variable "synapse_token" {
  description = "The personal access token of the bucket's service account"
  type        = string
  ephemeral   = true
  sensitive   = true
  nullable    = false

  # An empty auth_token would make the provider fall back to SYNAPSE_AUTH_TOKEN, then to
  # ~/.synapseConfig: another user's credential
  validation {
    condition     = length(var.synapse_token) > 0
    error_message = "synapse_token must be the service account's token."
  }
}

variable "service_account_id" {
  description = "The Synapse user ID of the bucket's service account, which every resource here is made as"
  type        = string
}

variable "bucket" {
  description = "The provider bucket's name (BUCKETS bucket_name)"
  type        = string
}

variable "owner_ids" {
  description = "owner.txt's principals but the service account: synapse_owners' team IDs, then its user IDs"
  type        = list(string)
}

variable "sidecar_filename" {
  description = "The name of the file whose upload starts a sync run (SYNC.sidecar_filename), which Prepare may read"
  type        = string
}

variable "synapse_in_a_box" {
  description = "Whether the environment is a synapse-in-a-box sandbox (SYNAPSE_IN_A_BOX), whose AWS emulator is one account that is also Synapse's"
  type        = bool
  default     = false
}

variable "project_name" {
  description = "The bucket's Synapse project's name"
  type        = string
}

variable "sts_folder" {
  description = "The name of the project's folder that issues upload credentials"
  type        = string
}

variable "project_acl" {
  description = "The project's sharing settings: each principal's access types, from project_acl's levels"
  type = list(object({
    principal_id = string
    access_type  = list(string)
  }))
}

variable "sts_acl" {
  description = "The sts folder's sharing settings: each principal's access types, from sts_acl's levels"
  type = list(object({
    principal_id = string
    access_type  = list(string)
  }))
}
