# modules/provider-bucket's bucket, planned with mock providers: every value asserted here is
# built from config, never computed by AWS

mock_provider "aws" {}

mock_provider "synapse" {
  mock_resource "synapse_storage_location" {
    defaults = {
      created_by = "3000001"
      id         = "42"
    }
  }
  mock_resource "synapse_project" {
    defaults = {
      id = "syn100"
    }
  }
  mock_resource "synapse_folder" {
    defaults = {
      id = "syn101"
    }
  }
}

variables {
  data_store_tags         = { VantaContainsUserData = "true" }
  synapse_aws_account_ids = ["325565585839", "222222222222"]
  service_account_id      = "3000001"
  bucket                  = "rapid-test-a"
  owner_ids               = ["1000001", "2000001"]
  sidecar_filename        = "sidecar.json"
  project_name            = "RAPID test A"
  sts_folder              = "sts"
  pipeline_roles = {
    run     = "arn:aws:iam::111111111111:role/rapid-test-sync"
    prepare = "arn:aws:iam::111111111111:role/rapid-test-sync-prepare"
    file    = "arn:aws:iam::111111111111:role/rapid-test-sync-file"
  }
  project_acl = []
  sts_acl     = []
}

run "owner_txt_lists_the_owners_then_the_service_account" {
  command = plan

  module {
    source = "./modules/provider-bucket"
  }

  assert {
    condition     = aws_s3_object.owner_txt.content == "1000001,2000001,3000001"
    error_message = "owner.txt must list the owners, then the service account"
  }
  assert {
    condition     = aws_s3_object.owner_txt.key == "owner.txt"
    error_message = "owner.txt must be at the bucket's root"
  }
}

run "owner_txt_lists_each_principal_once" {
  command = plan

  module {
    source = "./modules/provider-bucket"
  }

  # The service account is listed once, where config puts it
  variables {
    owner_ids = ["3000001", "1000002"]
  }

  assert {
    condition     = aws_s3_object.owner_txt.content == "3000001,1000002"
    error_message = "owner.txt must list each principal once, in config order"
  }
}

run "synapse_reads_and_writes_but_its_sts_sessions_only_upload" {
  command = plan

  module {
    source = "./modules/provider-bucket"
  }

  assert {
    condition = {
      for s in jsondecode(module.provider_bucket.policy).Statement : s.Sid => s.Effect
      } == {
      DenyInsecureTransport     = "Deny"
      ReadAccess                = "Allow"
      WriteAccess               = "Allow"
      DenyStsRead               = "Deny"
      DenyStsDelete             = "Deny"
      DenyStsOverwrite          = "Deny"
      DenySynapseOwnerFileWrite = "Deny"
      SyncPipelineReadSidecars  = "Allow"
      SyncPipelineReadObjects   = "Allow"
      SyncPipelineList          = "Allow"
    }
    error_message = "The provider bucket's policy must have exactly these statements"
  }
  assert {
    condition = [
      for s in jsondecode(module.provider_bucket.policy).Statement : s.Principal
      if s.Sid == "WriteAccess"
    ] == [{ AWS = ["arn:aws:iam::325565585839:root", "arn:aws:iam::222222222222:root"] }]
    error_message = "Every Synapse account must be able to write the bucket's objects"
  }
  assert {
    condition = [
      for s in jsondecode(module.provider_bucket.policy).Statement : s.Condition
      if s.Sid == "DenyStsOverwrite"
      ] == [{
        StringEquals = { "aws:PrincipalAccount" = ["325565585839", "222222222222"] }
        StringLike   = { "aws:userid" = "*:sts-*" }
        Null         = { "s3:if-none-match" = "true" }
        Bool         = { "s3:ObjectCreationOperation" = "true" }
    }]
    error_message = "An STS session must create objects with If-None-Match: * only"
  }
  assert {
    condition = [
      for s in jsondecode(module.provider_bucket.policy).Statement : s.Resource
      if s.Sid == "DenySynapseOwnerFileWrite"
    ] == [["arn:aws:s3:::rapid-test-a/owner.txt", "arn:aws:s3:::rapid-test-a/*/owner.txt"]]
    error_message = "Synapse's accounts must write no owner.txt, at the root or under a prefix"
  }
}

run "each_pipeline_role_gets_only_what_its_step_needs" {
  command = plan

  module {
    source = "./modules/provider-bucket"
  }

  assert {
    condition = {
      for s in jsondecode(module.provider_bucket.policy).Statement : s.Sid => [s.Principal.AWS, s.Action, s.Resource]
      if startswith(s.Sid, "SyncPipeline")
      } == {
      SyncPipelineReadSidecars = ["arn:aws:iam::111111111111:role/rapid-test-sync-prepare", "s3:GetObject", "arn:aws:s3:::rapid-test-a/*/sidecar.json"]
      SyncPipelineReadObjects  = ["arn:aws:iam::111111111111:role/rapid-test-sync-file", "s3:GetObject", "arn:aws:s3:::rapid-test-a/*"]
      SyncPipelineList         = ["arn:aws:iam::111111111111:role/rapid-test-sync", "s3:ListBucket", "arn:aws:s3:::rapid-test-a"]
    }
    error_message = "Prepare must read only sidecars in a folder, Sync the objects, and a run list the bucket"
  }
  assert {
    condition     = aws_s3_bucket_notification.this.eventbridge
    error_message = "The bucket must send its events to EventBridge"
  }
}

run "the_bucket_carries_the_data_store_tags" {
  command = plan

  module {
    source = "./modules/provider-bucket"
  }

  assert {
    condition     = module.provider_bucket.tags == tomap({ VantaContainsUserData = "true" })
    error_message = "A provider bucket must carry DATA_STORE_TAGS"
  }
}
