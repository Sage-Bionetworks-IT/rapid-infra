# dev's bucket, rapid-dev-provider-example, was made before this root module: the plan adopts it
# instead of failing to make it again. An import block does nothing once its bucket is in state
import {
  for_each = setintersection(["rapid-dev-provider-example"], keys(var.buckets))

  to = module.provider_bucket[each.key].aws_s3_bucket.this
  id = each.key
}
