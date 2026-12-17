terraform {
  # lifecycle { destroy = false } needs 1.12, and its replace case in a saved plan 1.13
  required_version = "~> 1.13.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.75.0"
    }
    synapse = {
      # Built from its repository at a pinned commit (infra/synapse-provider.sh), whose hashes the
      # lock file pins
      source  = "Sage-Bionetworks/synapse"
      version = "= 0.2.0-alpha.4"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "= 2.8.1"
    }
  }

  # One state per environment, in the bootstrap's bucket (infra/state.yaml). OpenTofu evaluates
  # the backend before anything else, from var.env and the config file alone. use_lockfile locks
  # the state with an S3 object, so a laptop deploy and a CI deploy never write it at once. The
  # environment's Synapse stack (SYNAPSE.endpoint) stays the same: a state made on one stack holds
  # Synapse IDs that mean other entities, or none, on another
  backend "s3" {
    bucket       = "rapid-${var.env}-tofu-state-${local.config.AWS_ACCOUNT}"
    key          = "${var.env}.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }

  # Every state and plan file is encrypted (AES-GCM) with a data key from the environment's state
  # key (infra/state.yaml) before it is written; tofu refuses to read one that is not
  encryption {
    key_provider "aws_kms" "state" {
      kms_key_id = "alias/rapid-${var.env}-tofu-state"
      region     = "us-east-1"
      key_spec   = "AES_256"
      encryption_context = {
        state = var.env
      }
    }
    method "aes_gcm" "state" {
      keys = key_provider.aws_kms.state
    }
    state {
      method   = method.aes_gcm.state
      enforced = true
    }
    plan {
      method   = method.aes_gcm.state
      enforced = true
    }
  }
}
