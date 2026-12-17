# One BUCKETS entry and its project, as infra/modules/config gives them

variable "bucket" {
  description = "The provider bucket's name (BUCKETS bucket_name)"
  type        = string
}

variable "service_account_id" {
  description = "The Synapse user ID of the bucket's service account, which every Synapse resource here is made as"
  type        = string
}

variable "owner_ids" {
  description = "owner.txt's principals but the service account: synapse_owners' team IDs, then its user IDs"
  type        = list(string)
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

variable "report_acl" {
  description = "The intake-reports folder's sharing settings: each principal's access types, from project_acl's and report_acl's levels"
  type = list(object({
    principal_id = string
    access_type  = list(string)
  }))
}

variable "synapse_aws_account_ids" {
  description = "The AWS accounts of the Synapse stacks that read and write the bucket (SYNAPSE.aws_account_ids)"
  type        = list(string)
}

variable "sidecar_filename" {
  description = "The name of the file whose upload starts a sync run (SYNC.sidecar_filename), which Prepare may read"
  type        = string
}

variable "data_store_tags" {
  description = "Tags on the bucket, which holds contributed data (DATA_STORE_TAGS)"
  type        = map(string)
}

variable "prepare_role" {
  description = "The ARN of the sync pipeline's Prepare role, which the bucket's policy grants its sidecars and its listing"
  type        = string
}
