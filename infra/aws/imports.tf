# dev's bucket, rapid-dev-provider-example, was made before this root module: the plan adopts it
# instead of failing to make it again. An import block does nothing once its bucket is in state
import {
  for_each = toset([for name in ["rapid-dev-provider-example"] : name if contains(keys(var.buckets), name)])

  to = module.provider_bucket[each.key].aws_s3_bucket.this
  id = each.key
}
