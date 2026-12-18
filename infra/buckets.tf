# Each provider bucket and its Synapse project (modules/provider-bucket), made as the bucket's
# service account through that account's own provider instance
module "provider_bucket" {
  source   = "./modules/provider-bucket"
  for_each = module.config.buckets
  providers = {
    synapse = synapse.service_account[each.value.service_account_id]
  }

  bucket                  = each.key
  service_account_id      = each.value.service_account_id
  owner_ids               = each.value.owner_ids
  project_name            = each.value.project_name
  sts_folder              = each.value.sts_folder
  project_acl             = each.value.project_acl
  sts_acl                 = each.value.sts_acl
  report_acl              = each.value.report_acl
  synapse_aws_account_ids = local.config.SYNAPSE.aws_account_ids
  sidecar_filename        = local.config.SYNC.sidecar_filename
  data_store_tags         = local.config.DATA_STORE_TAGS
  prepare_role            = module.sync_pipeline[0].prepare_role
  # The audit trail records the bucket's objects before any grant or Synapse setup reaches them
  depends_on = [aws_cloudtrail.audit]
}

# dev's bucket, rapid-dev-provider-example, was made before OpenTofu: the plan adopts it instead of
# failing to make it again. An import block does nothing once its bucket is in state
import {
  for_each = setintersection(["rapid-dev-provider-example"], local.config.BUCKETS[*].bucket_name)

  to = module.provider_bucket[each.value].module.provider_bucket.aws_s3_bucket.this
  id = each.value
}
