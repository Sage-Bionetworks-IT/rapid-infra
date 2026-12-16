# One provider bucket's Synapse project, with mock providers

mock_provider "aws" {}

mock_provider "synapse" {
  # What Synapse returns for a location the service account makes
  mock_resource "synapse_storage_location" {
    defaults = {
      created_by          = "3000001"
      storage_location_id = 42
    }
  }
  # Synapse IDs, which the provider checks where a resource takes one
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

# The token is the service account's
override_data {
  target = data.synapse_user_profile.applier
  values = {
    id = "3000001"
  }
}

variables {
  env                     = "test"
  aws_account             = "111111111111"
  tags                    = {}
  data_store_tags         = {}
  synapse_aws_account_ids = ["325565585839"]
  repo_endpoint           = "https://repo-prod.prod.sagebase.org/repo/v1"
  file_endpoint           = "https://repo-prod.prod.sagebase.org/file/v1"
  synapse_token           = "a token"
  service_account_id      = "3000001"
  bucket                  = "rapid-test-a"
  owner_ids               = []
  sidecar_filename        = "sidecar.json"
  project_name            = "RAPID test A"
  sts_folder              = "sts"
  project_acl = [
    { principal_id = "1000001", access_type = ["READ", "DOWNLOAD", "CREATE", "UPDATE"] },
    { principal_id = "1000002", access_type = ["READ"] },
  ]
  sts_acl = [
    { principal_id = "1000003", access_type = ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE"] },
  ]
}

run "the_project_and_its_sts_folder_upload_only_to_the_bucket" {
  assert {
    condition     = synapse_project.this.name == "RAPID test A"
    error_message = "The project must be named as config says"
  }
  assert {
    condition = (
      synapse_storage_location.bucket.bucket == "rapid-test-a" && !synapse_storage_location.bucket.sts_enabled &&
      synapse_storage_location.sts.bucket == "rapid-test-a" && synapse_storage_location.sts.sts_enabled
    )
    error_message = "The project needs a non-STS location on the bucket, and the sts folder an STS one"
  }
  assert {
    condition = (
      synapse_upload_destination.project.entity_id == synapse_project.this.id &&
      synapse_upload_destination.project.locations == tolist([42])
    )
    error_message = "The bucket must be the project's only upload destination"
  }
  assert {
    condition = (
      synapse_folder.sts.name == "sts" && synapse_folder.sts.parent_id == synapse_project.this.id &&
      synapse_upload_destination.sts.entity_id == synapse_folder.sts.id
    )
    error_message = "The sts folder must be at the project's root, with its own upload destination"
  }
}

run "another_users_token_stops_the_plan" {
  command = plan

  override_data {
    target = data.synapse_user_profile.applier
    values = {
      id = "3000009"
    }
  }

  expect_failures = [data.synapse_user_profile.applier]
}

run "an_empty_token_is_refused" {
  command = plan

  variables {
    synapse_token = ""
  }

  expect_failures = [var.synapse_token]
}

run "the_project_and_the_sts_folder_each_upload_to_their_own_location" {
  command = plan

  # Synapse gives the two locations two IDs
  override_resource {
    target = synapse_storage_location.bucket
    values = {
      created_by          = "3000001"
      storage_location_id = 41
    }
  }

  assert {
    condition = (
      synapse_upload_destination.project.locations == tolist([41]) &&
      synapse_upload_destination.sts.locations == tolist([42])
    )
    error_message = "The project must upload to the non-STS location, and the sts folder to the STS one"
  }
}

run "a_location_another_user_made_stops_the_plan" {
  command = plan

  override_resource {
    target = synapse_storage_location.bucket
    values = {
      created_by          = "3000009"
      storage_location_id = 41
    }
  }

  expect_failures = [synapse_storage_location.bucket]
}

run "an_sts_location_another_user_made_stops_the_plan" {
  command = plan

  override_resource {
    target = synapse_storage_location.sts
    values = {
      created_by          = "3000009"
      storage_location_id = 42
    }
  }

  expect_failures = [synapse_storage_location.sts]
}

run "each_sharing_setting_is_its_configs_plus_the_service_account_as_administrator" {
  command = plan

  assert {
    condition = jsonencode({
      for a in synapse_acl.project.resource_access : a.principal_id => sort(a.access_type)
      }) == jsonencode({
      "3000001" = sort(["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE", "CHANGE_PERMISSIONS", "CHANGE_SETTINGS", "MODERATE"])
      "1000001" = sort(["READ", "DOWNLOAD", "CREATE", "UPDATE"])
      "1000002" = ["READ"]
    })
    error_message = "The project's ACL must be project_acl's, plus the service account as administrator"
  }
  assert {
    condition = jsonencode({
      for a in synapse_acl.sts_folder.resource_access : a.principal_id => sort(a.access_type)
      }) == jsonencode({
      "3000001" = sort(["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE", "CHANGE_PERMISSIONS", "CHANGE_SETTINGS", "MODERATE"])
      "1000003" = sort(["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE"])
    })
    error_message = "The sts folder's ACL must be sts_acl's, plus the service account as administrator"
  }
  assert {
    condition     = synapse_acl.sts_folder.entity_id == synapse_folder.sts.id && synapse_acl.project.entity_id == synapse_project.this.id
    error_message = "Each ACL must be its entity's own"
  }
}
