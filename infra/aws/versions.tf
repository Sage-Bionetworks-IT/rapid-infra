terraform {
  # lifecycle { destroy = false } needs 1.12, and its replace case in a saved plan 1.13
  required_version = "~> 1.13.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.75.0"
    }
  }

  # infra/deploy.sh gives the bucket, rapid-<env>-tofu-state-<account> (infra/state.yaml), and
  # the key, aws/<env>.tfstate, with -backend-config. use_lockfile locks the state with an S3
  # object, so a laptop deploy and a CI deploy never write it at once
  backend "s3" {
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
        state = "aws/${var.env}"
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
