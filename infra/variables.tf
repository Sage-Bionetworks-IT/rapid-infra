variable "env" {
  description = "The environment, whose config is config/aws/<env>.yaml and config/synapse/<env>.yaml"
  type        = string
}

# Ephemeral: tofu writes it to no state or plan file, so every plan and apply is given it again.
# infra/deploy.sh gives it on a pipe, so no process's environment holds it
variable "synapse_tokens" {
  description = "By Synapse user ID, each service account's personal access token (SYNAPSE_SERVICE_ACCOUNT_TOKENS)"
  type        = map(string)
  ephemeral   = true
  sensitive   = true
  nullable    = false

  # An empty token would make the provider fall back to SYNAPSE_AUTH_TOKEN, then to
  # ~/.synapseConfig: another user's credential
  validation {
    condition     = alltrue([for token in values(var.synapse_tokens) : length(token) > 0])
    error_message = "Every token in synapse_tokens must be non-empty."
  }
}

variable "config_dir" {
  description = "The directory that holds aws/ and synapse/, relative to infra/: config/, or a test's own"
  type        = string
  default     = "../config"
}
