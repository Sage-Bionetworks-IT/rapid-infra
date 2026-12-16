# A bucket dropped from config is forgotten, never destroyed: tests/unit/test_tofu.py reads this
# file's plans from `tofu test -json -verbose` and checks every planned action

mock_provider "aws" {}

variables {
  env                     = "test"
  aws_account             = "111111111111"
  tags                    = {}
  data_store_tags         = {}
  audit                   = { object_lock_mode = "GOVERNANCE", retention_days = 90 }
  synapse_aws_account_ids = ["325565585839"]
  buckets = {
    rapid-test-a = { service_account_id = "3000001", owner_ids = [] }
    rapid-test-b = { service_account_id = "3000002", owner_ids = [] }
  }
}

run "two_buckets" {}

run "bucket_b_dropped" {
  command = plan

  variables {
    buckets = {
      rapid-test-a = { service_account_id = "3000001", owner_ids = [] }
    }
  }
}

run "every_bucket_dropped" {
  command = plan

  variables {
    buckets = {}
  }
}
