# dev's bucket, rapid-dev-provider-example, was made before this root module: the plan adopts it
# instead of failing to make it again. An import block does nothing once its bucket is in state
import {
  for_each = setintersection(["rapid-dev-provider-example"], [var.bucket])

  to = module.provider_bucket.aws_s3_bucket.this
  id = each.value
}
