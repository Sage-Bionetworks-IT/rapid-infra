# The sync pipeline (modules/sync-pipeline), which indexes each batch into its bucket's Synapse
# project when the batch's sidecar arrives. An environment with no provider bucket has none.
module "sync_pipeline" {
  source = "./modules/sync-pipeline"
  count  = length(var.buckets) > 0 ? 1 : 0

  prefix  = "rapid-${var.env}"
  account = var.aws_account
  region  = local.region
  buckets = {
    for name, b in var.buckets : name => {
      project_name       = b.project_name
      service_account_id = b.service_account_id
    }
  }
  synapse_endpoint            = var.synapse_endpoint
  sync                        = var.sync
  alarm_email                 = var.alarm_email
  lambda_errors_per_5_minutes = var.lambda_errors_per_5_minutes
  lambda_zips                 = var.lambda_zips
  data_store_tags             = var.data_store_tags
  # Each bucket's EventBridge notification needs the bucket
  depends_on = [module.provider_bucket]
}
