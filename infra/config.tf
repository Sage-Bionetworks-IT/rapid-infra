# The environment's config: config/aws/base.yaml merged with config/aws/<env>.yaml (the env file
# wins, each top-level mapping merges key by key, and anything else is replaced), and
# config/synapse/<env>.yaml. Locals, which the backend and the Synapse providers can read:
# OpenTofu evaluates those before anything else. The unit tests check each file against the JSON
# Schemas in schema/src/ (tests/unit/test_config_schema.py); modules/config checks what they
# cannot
locals {
  base    = yamldecode(file("${var.config_dir}/aws/base.yaml"))
  overlay = yamldecode(file("${var.config_dir}/aws/${var.env}.yaml"))
  config = {
    for key in setunion(keys(local.base), keys(local.overlay)) :
    key => try(merge(local.base[key], local.overlay[key]), local.overlay[key], local.base[key])
  }
  service_accounts = toset([for b in local.config.BUCKETS : tostring(b.service_account_id)])
}

module "config" {
  source = "./modules/config"

  aws      = local.config
  template = yamldecode(file("${var.config_dir}/synapse/${var.env}.yaml"))
}
