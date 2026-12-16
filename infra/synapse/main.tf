# A provider bucket's Synapse project, made as the bucket's service account:
#
# - the project, with a non-STS external S3 location on the bucket as its only upload
#   destination, so nothing uploaded through Synapse lands outside the bucket;
# - the sts folder, empty, with an STS location on the whole bucket as its only upload
#   destination: its principals with edit and delete access get read-write STS credentials
#   (upload credentials) for the bucket.
#
# The bucket's owner.txt (infra/aws) lists the service account, which Synapse checks when it
# makes a storage location. Only a storage location's creator may register files in it, which is
# what the sync pipeline does as the same account. Every resource is kept in Synapse when config
# drops it (lifecycle { destroy = false }): a retired provider's project keeps its files.

# The token's user, before any change
data "synapse_user_profile" "applier" {
  lifecycle {
    postcondition {
      condition     = self.id == var.service_account_id
      error_message = "The token is user ${self.id}'s, not the bucket's service account, ${var.service_account_id}."
    }
  }
}

# A new name renames the project in place. Project names are global in Synapse, so the apply fails
# when another project has the name
resource "synapse_project" "this" {
  name = var.project_name
  # Every other resource is in this project, so nothing is made before the token's user is checked
  depends_on = [data.synapse_user_profile.applier]

  lifecycle {
    destroy = false
  }
}

# Synapse returns the service account's identical location if it has one, under the same ID
resource "synapse_storage_location" "bucket" {
  bucket = var.bucket

  lifecycle {
    destroy = false
    postcondition {
      condition     = self.created_by == var.service_account_id
      error_message = "Storage location ${self.id} is user ${self.created_by}'s, not the service account's: only its creator may register files in it."
    }
  }
}

resource "synapse_upload_destination" "project" {
  entity_id = synapse_project.this.id
  locations = [synapse_storage_location.bucket.storage_location_id]

  lifecycle {
    destroy = false
  }
}

resource "synapse_folder" "sts" {
  name      = var.sts_folder
  parent_id = synapse_project.this.id

  lifecycle {
    destroy = false
  }
}

resource "synapse_storage_location" "sts" {
  bucket      = var.bucket
  sts_enabled = true

  lifecycle {
    destroy = false
    postcondition {
      condition     = self.created_by == var.service_account_id
      error_message = "Storage location ${self.id} is user ${self.created_by}'s, not the service account's."
    }
  }
}

# Synapse puts an STS location only on an empty folder, as its only location
resource "synapse_upload_destination" "sts" {
  entity_id = synapse_folder.sts.id
  locations = [synapse_storage_location.sts.storage_location_id]

  lifecycle {
    destroy = false
  }
}
