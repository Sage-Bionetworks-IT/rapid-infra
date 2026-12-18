variable "env" {
  description = "The environment, whose config is config/aws/<env>.yaml and config/synapse/<env>.yaml"
  type        = string
}

variable "config_dir" {
  description = "The directory that holds aws/ and synapse/, relative to infra/: config/, or a test's own"
  type        = string
  default     = "../config"
}
