# tflint --recursive --config "$PWD/.tflint.hcl" (pre-commit): the core rules and AWS's, such as
# an invalid value for an AWS resource
plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}
