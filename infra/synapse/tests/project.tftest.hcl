# One provider bucket's Synapse project, with a mock Synapse provider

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
  env                = "test"
  repo_endpoint      = "https://repo-prod.prod.sagebase.org/repo/v1"
  file_endpoint      = "https://repo-prod.prod.sagebase.org/file/v1"
  synapse_token      = "a token"
  service_account_id = "3000001"
  bucket             = "rapid-test-a"
  project_name       = "RAPID test A"
  sts_folder         = "sts"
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
