# Each provider bucket (modules/provider-bucket)
module "provider_bucket" {
  source   = "./modules/provider-bucket"
  for_each = module.config.buckets

  bucket                  = each.key
  service_account_id      = each.value.service_account_id
  owner_ids               = each.value.owner_ids
  synapse_aws_account_ids = local.config.SYNAPSE.aws_account_ids
  data_store_tags         = local.config.DATA_STORE_TAGS
  # The audit trail records the bucket's objects before any grant reaches them
  depends_on = [aws_cloudtrail.audit]
}

# dev's bucket, rapid-dev-provider-example, was made before OpenTofu: the plan adopts it instead of
# failing to make it again. An import block does nothing once its bucket is in state
import {
  for_each = setintersection(["rapid-dev-provider-example"], local.config.BUCKETS[*].bucket_name)

  to = module.provider_bucket[each.value].module.provider_bucket.aws_s3_bucket.this
  id = each.value
}
