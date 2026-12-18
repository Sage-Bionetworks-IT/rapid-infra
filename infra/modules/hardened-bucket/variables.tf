variable "name" {
  description = "The bucket's name"
  type        = string
}

variable "tags" {
  description = "Tags on the bucket, besides the provider's default tags"
  type        = map(string)
}

variable "statements" {
  description = "The bucket policy's statements after DenyInsecureTransport"
  type        = any
}

variable "object_lock_enabled" {
  description = "Whether the bucket can lock objects (S3 Object Lock), which only a new bucket can be given"
  type        = bool
  default     = false
}
