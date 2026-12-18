# Each provider bucket of an environment's config: its BUCKETS entry (config/aws/) and its project
# (config/synapse/), which names it as $ref.BucketName.<bucket_name>. The JSON Schemas in
# schema/src/ check each file; this checks what they cannot, across entries and files, and fails
# the plan with every problem it finds.

terraform {
  required_version = ">= 1.0"
}

variable "aws" {
  description = "The AWS config: config/aws/base.yaml merged with config/aws/<env>.yaml"
  type        = any
}

variable "template" {
  description = "The Synapse template, config/synapse/<env>.yaml: null when the file is empty"
  type        = any
}

locals {
  # The permission levels of Synapse's sharing settings dialog, as access types
  permissions = {
    view        = ["READ"]
    download    = ["READ", "DOWNLOAD"]
    edit        = ["READ", "DOWNLOAD", "CREATE", "UPDATE"]
    edit_delete = ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE"]
    admin       = ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE", "CHANGE_PERMISSIONS", "CHANGE_SETTINGS", "MODERATE"]
  }
  # By bucket_name, the BUCKETS entries with that name, and the projects that name it: one each
  all_projects = try(var.template.projects, [])
  buckets      = { for b in var.aws.BUCKETS : b.bucket_name => b... }
  projects     = { for p in local.all_projects : trimprefix(p.bucket, "$ref.BucketName.") => p... }
  # Each project's principals: the ACL, the level, team or user, and the ID
  principals = {
    for bucket, ps in local.projects : bucket => flatten([
      for acl in ["project_acl", "sts_acl", "report_acl"] : [
        for level, members in coalesce(try(ps[0][acl], null), {}) : [
          for kind in ["team", "user"] : [
            for id in try(members["${kind}_ids"], []) : { acl = acl, level = level, kind = kind, id = tostring(id) }
          ]
        ]
      ]
    ])
  }
  names = [for p in local.all_projects : p.name]
  # Each project's notify lists, each the IDs of its teams then its users
  notify = {
    for bucket, ps in local.projects : bucket => {
      for list in ["contributors", "failure", "success"] : list => flatten([
        for kind in ["team", "user"] : [for id in try(ps[0].notify[list]["${kind}_ids"], []) : tostring(id)]
      ])
    }
  }

  problems = {
    "BUCKETS has more than one bucket named" = [for name, bs in local.buckets : name if length(bs) > 1]
    "More than one project names the bucket" = [for name, ps in local.projects : name if length(ps) > 1]
    "More than one project is named"         = [for name in distinct(local.names) : name if length([for n in local.names : n if n == name]) > 1]
    "These BUCKETS have no project, so nothing would set up their storage in Synapse" = [
      for name in keys(local.buckets) : name if !contains(keys(local.projects), name)
    ]
    "These projects name a bucket that is not in BUCKETS" = [
      for name, ps in local.projects : "'${ps[0].name}' (${name})" if !contains(keys(local.buckets), name)
    ]
    # The service account administers both ACLs (modules/provider-bucket): a second entry would
    # conflict with that one
    "These projects list their bucket's service account, which sets the project up and administers it already" = flatten([
      for name, ps in local.principals : [
        for p in ps : "'${local.projects[name][0].name}' lists ${p.id} in ${p.acl}.${p.level}"
        if contains(keys(local.buckets), name) && p.id == tostring(try(local.buckets[name][0].service_account_id, ""))
      ]
    ])
    "A Synapse ID is a team or a user, never both" = flatten([
      for name, ps in local.principals : [
        for id in distinct(ps[*].id) : "${id} in '${local.projects[name][0].name}'"
        if length(distinct([for p in ps : p.kind if p.id == id])) > 1
      ]
    ])
    # Synapse's most recipients of one message, counting a team as one
    "These projects' notify lists hold more than 50 distinct IDs, the most one Synapse message takes" = [
      for name, lists in local.notify : "'${local.projects[name][0].name}'" if length(distinct(flatten(values(lists)))) > 50
    ]
    # Sync reuses any folder of the project by name, so a batch would land in one of these
    "These BUCKETS' source_id names a folder the deploy makes in their project" = [
      for name, bs in local.buckets : "${name} (${bs[0].source_id})"
      if contains(["intake-reports", try(local.projects[name][0].sts_folder, "sts")], try(bs[0].source_id, ""))
    ]
    "A principal gets one level in each ACL" = flatten([
      for name, ps in local.principals : [
        for key in distinct([for p in ps : "${p.acl} ${p.id}"]) : "${split(" ", key)[1]} in '${local.projects[name][0].name}' ${split(" ", key)[0]}"
        if length([for p in ps : p if "${p.acl} ${p.id}" == key]) > 1
      ]
    ])
  }
}

output "buckets" {
  description = "By bucket_name, each provider bucket's service account, owner.txt's other principals, and its project"
  value = {
    for name, bs in local.buckets : name => {
      service_account_id = tostring(bs[0].service_account_id)
      source_id          = bs[0].source_id
      contributor_id     = bs[0].contributor_id
      # Teams, then users
      owner_ids    = flatten([for kind in ["team", "user"] : [for id in try(bs[0].synapse_owners["${kind}_ids"], []) : tostring(id)]])
      project_name = local.projects[name][0].name
      sts_folder   = try(local.projects[name][0].sts_folder, "sts")
      project_acl  = [for p in local.principals[name] : { principal_id = p.id, access_type = local.permissions[p.level] } if p.acl == "project_acl"]
      sts_acl      = [for p in local.principals[name] : { principal_id = p.id, access_type = local.permissions[p.level] } if p.acl == "sts_acl"]
      # The intake-reports folder's: project_acl's and report_acl's principals, each at the higher
      # of its levels, whose access types hold the lower level's
      report_acl = [
        for id in distinct([for p in local.principals[name] : p.id if p.acl != "sts_acl"]) : {
          principal_id = id
          access_type  = distinct(flatten([for p in local.principals[name] : local.permissions[p.level] if p.id == id && p.acl != "sts_acl"]))
        }
      ]
      notify = local.notify[name]
    }
  }

  precondition {
    condition     = alltrue([for found in values(local.problems) : length(found) == 0])
    error_message = join("\n", [for problem, found in local.problems : "${problem}: ${join(", ", found)}." if length(found) > 0])
  }
}
