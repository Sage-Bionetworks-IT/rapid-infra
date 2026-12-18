# One provider bucket (bucket.tf) and its Synapse project, made as the bucket's service account,
# whose provider instance (infra/providers.tf) refuses any other user's token:
#
# - the project, with a non-STS external S3 location on the bucket as its only upload
#   destination, so nothing uploaded through Synapse lands outside the bucket;
# - the sts folder, empty, with an STS location on the whole bucket as its only upload
#   destination: its principals with edit and delete access get read-write STS credentials
#   (upload credentials) for the bucket;
# - the intake-reports folder, where each sync run puts its batch's report;
# - the sharing settings of the project, the sts folder and the intake-reports folder, exactly
#   project_acl's, sts_acl's, and project_acl's with report_acl's, set once the bucket is the
#   project's upload destination.
#
# Synapse checks that owner.txt lists the service account when it makes a storage location, so
# both locations wait for the bucket, its policy and owner.txt, and the project waits for both
# locations: a project is never made without its upload destination. Only a storage location's
# creator may register files in it, which is what the sync pipeline does as the same account.
# Every resource is kept in Synapse when config drops it (lifecycle { destroy = false }): a
# retired provider's project keeps its files.

# A new name renames the project in place. Project names are global in Synapse, so the apply fails
# when another project has the name
resource "synapse_project" "this" {
  name = var.project_name
  # Every other Synapse resource is in this project, so none is made before the S3 side and both
  # storage locations are in place
  depends_on = [
    module.provider_bucket,
    aws_s3_object.owner_txt,
    synapse_storage_location.bucket,
    synapse_storage_location.sts,
  ]

  lifecycle {
    destroy = false
  }
}

# Synapse returns the service account's identical location if it has one, under the same ID
resource "synapse_storage_location" "bucket" {
  bucket = var.bucket
  # Synapse reads owner.txt through the bucket policy's grant to its accounts
  depends_on = [module.provider_bucket, aws_s3_object.owner_txt]

  lifecycle {
    destroy = false
    postcondition {
      condition     = self.created_by == var.service_account_id
      error_message = "Storage location ${self.id} is user ${self.created_by}'s, not the service account's: only its creator may register files in it."
    }
  }
}

resource "synapse_upload_setting" "project" {
  entity_id = synapse_project.this.id
  locations = [synapse_storage_location.bucket.id]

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
  # Synapse reads owner.txt through the bucket policy's grant to its accounts
  depends_on = [module.provider_bucket, aws_s3_object.owner_txt]

  lifecycle {
    destroy = false
    postcondition {
      condition     = self.created_by == var.service_account_id
      error_message = "Storage location ${self.id} is user ${self.created_by}'s, not the service account's."
    }
  }
}

# Synapse puts an STS location only on an empty folder, as its only location. It waits for the
# folder's own sharing settings, so only sts_acl's principals ever get upload credentials
resource "synapse_upload_setting" "sts" {
  entity_id  = synapse_folder.sts.id
  locations  = [synapse_storage_location.sts.id]
  depends_on = [synapse_acl.sts_folder]

  lifecycle {
    destroy = false
  }
}

# Each sharing setting is exactly its config's, plus the service account as administrator: a
# synapse_acl is the entity's whole ACL, so anyone shared by hand, or public access, is removed
# by the next apply, and the service account keeps the access every apply needs. Config never
# lists the service account (infra/modules/config)
locals {
  # The admin level of infra/modules/config
  administrator = ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE", "CHANGE_PERMISSIONS", "CHANGE_SETTINGS", "MODERATE"]
  service_account_access = {
    principal_id = var.service_account_id
    access_type  = local.administrator
  }
}

# The sts folder's own sharing settings, set only once the bucket is the project's upload
# destination
resource "synapse_acl" "sts_folder" {
  entity_id = synapse_folder.sts.id
  dynamic "resource_access" {
    for_each = concat([local.service_account_access], var.sts_acl)
    content {
      principal_id = resource_access.value.principal_id
      access_type  = resource_access.value.access_type
    }
  }
  depends_on = [synapse_upload_setting.project]

  lifecycle {
    destroy = false
  }
}

# Each sync run's report, a RecordSet in Synapse's own storage (src/lambda_sync/report.py)
resource "synapse_folder" "intake_reports" {
  name      = "intake-reports"
  parent_id = synapse_project.this.id

  lifecycle {
    destroy = false
  }
}

# The intake-reports folder's own sharing settings: project_acl's principals, with report_acl's,
# who see the reports and not the files
resource "synapse_acl" "intake_reports" {
  entity_id = synapse_folder.intake_reports.id
  dynamic "resource_access" {
    for_each = concat([local.service_account_access], var.report_acl)
    content {
      principal_id = resource_access.value.principal_id
      access_type  = resource_access.value.access_type
    }
  }
  depends_on = [synapse_upload_setting.project]

  lifecycle {
    destroy = false
  }
}

# The project's sharing settings, set only once the bucket is its upload destination, so no
# upload through Synapse lands outside the bucket, and once the sts and intake-reports folders
# have their own, so project_acl's principals never inherit access to the sts folder
resource "synapse_acl" "project" {
  entity_id = synapse_project.this.id
  dynamic "resource_access" {
    for_each = concat([local.service_account_access], var.project_acl)
    content {
      principal_id = resource_access.value.principal_id
      access_type  = resource_access.value.access_type
    }
  }
  depends_on = [synapse_upload_setting.project, synapse_acl.sts_folder, synapse_acl.intake_reports]

  lifecycle {
    destroy = false
  }
}
