# X-Ray Transaction Search, a setting of the whole account and region, which this deploy owns. X-Ray
# keeps every span that the run functions send to its OTLP endpoint (src/telemetry.py) in the log
# group aws/spans, and indexes 1% of them, its free share, as traces. Only X-Ray can make aws/spans,
# when the account's Transaction Search is first turned on: CloudWatch Logs reserves names that start
# with aws/. So this module keeps aws/spans 365 days once it exists, imported (infra/pipeline.tf),
# and the deploy that first turns Transaction Search on leaves it to the next one

resource "aws_cloudwatch_log_group" "spans" {
  count = var.spans_log_group_exists ? 1 : 0

  name              = "aws/spans"
  retention_in_days = 365

  lifecycle {
    destroy = false
  }
}

# X-Ray writes to aws/spans, and to Application Signals' log group, only as this policy of the
# account's lets it
resource "aws_cloudwatch_log_resource_policy" "transaction_search" {
  policy_name = "${var.prefix}-transaction-search"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "TransactionSearch"
      Effect    = "Allow"
      Principal = { Service = "xray.amazonaws.com" }
      Action    = "logs:PutLogEvents"
      Resource  = [for group in ["aws/spans", "/aws/application-signals/data"] : "arn:aws:logs:${var.region}:${var.account}:log-group:${group}:*"]
      Condition = {
        ArnLike      = { "aws:SourceArn" = "arn:aws:xray:${var.region}:${var.account}:*" }
        StringEquals = { "aws:SourceAccount" = var.account }
      }
    }]
  })

  lifecycle {
    destroy = false
  }
}

resource "aws_xray_trace_segment_destination" "transaction_search" {
  destination = "CloudWatchLogs"
  depends_on  = [aws_cloudwatch_log_resource_policy.transaction_search]

  lifecycle {
    destroy = false
  }
}
