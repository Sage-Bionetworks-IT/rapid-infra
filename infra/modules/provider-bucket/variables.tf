# One BUCKETS entry, as infra/modules/config gives it

variable "bucket" {
  description = "The provider bucket's name (BUCKETS bucket_name)"
  type        = string
}

variable "service_account_id" {
  description = "The Synapse user ID of the bucket's service account, which owner.txt always lists"
  type        = string
}

variable "owner_ids" {
  description = "owner.txt's principals but the service account: synapse_owners' team IDs, then its user IDs"
  type        = list(string)
}

variable "synapse_aws_account_ids" {
  description = "The AWS accounts of the Synapse stacks that read and write the bucket (SYNAPSE.aws_account_ids)"
  type        = list(string)
}

variable "data_store_tags" {
  description = "Tags on the bucket, which holds contributed data (DATA_STORE_TAGS)"
  type        = map(string)
}
