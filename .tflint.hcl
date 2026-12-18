# tflint --recursive --config "$PWD/.tflint.hcl" (pre-commit): the core rules and AWS's, such as
# an invalid value for an AWS resource
plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}

# It reads a module's providers argument as Terraform's, which cannot select an instance of a
# provider with for_each (infra/buckets.tf), and fails; versions.tf pins every provider
rule "terraform_required_providers" {
  enabled = false
}
