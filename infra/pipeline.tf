# The sync pipeline (modules/sync-pipeline), which indexes each batch into its bucket's Synapse
# project when the batch's sidecar arrives. An environment with no provider bucket has none.
module "sync_pipeline" {
  source = "./modules/sync-pipeline"
  count  = length(module.config.buckets) > 0 ? 1 : 0

  prefix  = "rapid-${var.env}"
  account = local.config.AWS_ACCOUNT
  region  = local.region
  buckets = {
    for name, b in module.config.buckets : name => {
      project_name       = b.project_name
      service_account_id = b.service_account_id
      source_id          = b.source_id
      contributor_id     = b.contributor_id
      notify             = b.notify
    }
  }
  synapse_endpoint            = local.config.SYNAPSE.endpoint
  synapse_aws_account_ids     = local.config.SYNAPSE.aws_account_ids
  sync                        = local.config.SYNC
  alarm_email                 = local.config.ALARM_EMAIL
  lambda_errors_per_5_minutes = local.config.LAMBDA_ERROR_ALARMS.errors_per_5_minutes
  lambda_zips = {
    for name, zip in data.archive_file.lambda : name => { path = zip.output_path, hash = zip.output_base64sha256 }
  }
  data_store_tags        = local.config.DATA_STORE_TAGS
  spans_log_group_exists = local.spans_log_group_exists
}

# Only X-Ray makes aws/spans, when an account's Transaction Search is first turned on, so a group
# that exists becomes the pipeline's (modules/sync-pipeline/tracing.tf)
data "aws_cloudwatch_log_groups" "spans" {
  # One while config has a bucket, as module.sync_pipeline's count is
  count = length(module.config.buckets) > 0 ? 1 : 0

  log_group_name_prefix = "aws/spans"
}

locals {
  spans_log_group_exists = contains(flatten(data.aws_cloudwatch_log_groups.spans[*].log_group_names), "aws/spans")
}

import {
  for_each = local.spans_log_group_exists ? toset(["aws/spans"]) : toset([])
  to       = module.sync_pipeline[0].aws_cloudwatch_log_group.spans[0]
  id       = each.value
}

# The functions' bundles, in build/<env>/lambda/, which the apply job gets with the plan: the
# folders infra/deploy.sh puts in build/lambda/<env>/, so that deploys of two environments never
# share them. prepare holds src/lambda_prepare with its wheels and the rddc-sidecar validator,
# sync src/lambda_sync with its wheels, each with src/telemetry.py, and explorer
# src/lambda_explorer with src/web. A zip of the same files is the same bytes every time, so a plan
# changes a function only when its code, the validator or a pinned wheel does. Every file can be
# run, as the validator must be
data "archive_file" "lambda" {
  for_each = toset(["prepare", "sync", "explorer"])

  type             = "zip"
  source_dir       = "${path.root}/../build/lambda/${var.env}/${each.key}"
  excludes         = ["__pycache__"]
  output_path      = "${path.root}/../build/${var.env}/lambda/${each.key}.zip"
  output_file_mode = "0755"
}
