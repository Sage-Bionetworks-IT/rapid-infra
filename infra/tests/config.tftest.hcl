# modules/config: each provider bucket's project from config, and every check that fails the plan

variables {
  aws = {
    BUCKETS = [
      {
        bucket_name        = "rapid-test-a"
        service_account_id = "3000001"
        source_id          = "source-a"
        contributor_id     = "contributor-a"
        synapse_owners     = { team_ids = [1000001], user_ids = [2000001] }
      },
      { bucket_name = "rapid-test-b", service_account_id = "3000002", source_id = "source-b", contributor_id = "contributor-b" },
    ]
  }
  template = {
    projects = [
      {
        name   = "RAPID test A"
        bucket = "$ref.BucketName.rapid-test-a"
        project_acl = {
          edit = { team_ids = [1000001] }
          view = { user_ids = [1000002] }
        }
        sts_acl    = { edit_delete = { team_ids = [1000003] } }
        report_acl = { download = { user_ids = [1000002] } }
        notify     = { failure = { user_ids = [2000001], team_ids = [1000001] } }
      },
      { name = "RAPID test B", bucket = "$ref.BucketName.rapid-test-b", sts_folder = "uploads" },
    ]
  }
}

run "each_bucket_gets_its_service_account_owners_and_project" {
  command = plan

  module {
    source = "./modules/config"
  }

  assert {
    condition = jsonencode(output.buckets) == jsonencode({
      rapid-test-a = {
        contributor_id     = "contributor-a"
        owner_ids          = ["1000001", "2000001"]
        project_acl        = [{ access_type = ["READ", "DOWNLOAD", "CREATE", "UPDATE"], principal_id = "1000001" }, { access_type = ["READ"], principal_id = "1000002" }]
        project_name       = "RAPID test A"
        notify             = { contributors = [], failure = ["1000001", "2000001"], success = [] }
        report_acl         = [{ access_type = ["READ", "DOWNLOAD", "CREATE", "UPDATE"], principal_id = "1000001" }, { access_type = ["READ", "DOWNLOAD"], principal_id = "1000002" }]
        service_account_id = "3000001"
        source_id          = "source-a"
        sts_acl            = [{ access_type = ["READ", "DOWNLOAD", "CREATE", "UPDATE", "DELETE"], principal_id = "1000003" }]
        sts_folder         = "sts"
      }
      rapid-test-b = {
        contributor_id     = "contributor-b"
        owner_ids          = []
        project_acl        = []
        project_name       = "RAPID test B"
        notify             = { contributors = [], failure = [], success = [] }
        report_acl         = []
        service_account_id = "3000002"
        source_id          = "source-b"
        sts_acl            = []
        sts_folder         = "uploads"
      }
    })
    error_message = "Each bucket must get its service account, source, contributor, owner.txt's teams then users, and its project's name, sts folder, grants (report_acl's at each principal's higher level) and notify lists (teams, then users)"
  }
}

run "an_empty_template_has_no_project_for_any_bucket" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [] }
    template = null
  }

  assert {
    condition     = output.buckets == {}
    error_message = "No bucket, no project"
  }
}

run "two_buckets_with_one_name_stop_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001" }, { bucket_name = "rapid-test-a", service_account_id = "3000002" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a" }] }
  }

  expect_failures = [output.buckets]
}

run "two_projects_of_one_bucket_stop_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a" }, { name = "RAPID test B", bucket = "$ref.BucketName.rapid-test-a" }] }
  }

  expect_failures = [output.buckets]
}

run "two_projects_with_one_name_stop_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    template = { projects = [{ name = "RAPID test", bucket = "$ref.BucketName.rapid-test-a" }, { name = "RAPID test", bucket = "$ref.BucketName.rapid-test-b" }] }
  }

  expect_failures = [output.buckets]
}

run "a_bucket_without_a_project_stops_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a" }] }
  }

  expect_failures = [output.buckets]
}

run "a_project_of_a_bucket_not_in_buckets_stops_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a" }, { name = "RAPID test C", bucket = "$ref.BucketName.rapid-test-c" }] }
  }

  expect_failures = [output.buckets]
}

run "an_acl_that_lists_the_service_account_stops_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a", sts_acl = { edit = { user_ids = [3000001] } } }] }
  }

  expect_failures = [output.buckets]
}

run "an_id_that_is_a_team_and_a_user_stops_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a", project_acl = { edit = { team_ids = [1000001] } }, sts_acl = { view = { user_ids = [1000001] } } }] }
  }

  expect_failures = [output.buckets]
}

run "a_principal_at_two_levels_of_an_acl_stops_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a", project_acl = { edit = { team_ids = [1000001] }, view = { team_ids = [1000001] } } }] }
  }

  expect_failures = [output.buckets]
}

run "a_principal_in_both_acls_is_fine" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001", source_id = "source-a", contributor_id = "contributor-a" }] }
    template = { projects = [{ name = "RAPID test A", bucket = "$ref.BucketName.rapid-test-a", project_acl = { view = { team_ids = [1000001] } }, sts_acl = { edit = { team_ids = [1000001] } } }] }
  }

  assert {
    condition     = length(output.buckets["rapid-test-a"].project_acl) == 1 && length(output.buckets["rapid-test-a"].sts_acl) == 1
    error_message = "A principal may have one level in each ACL"
  }
}

run "notify_lists_of_more_than_50_ids_stop_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws = { BUCKETS = [{ bucket_name = "rapid-test-a", service_account_id = "3000001", source_id = "s", contributor_id = "c" }] }
    template = { projects = [{
      name   = "RAPID test A"
      bucket = "$ref.BucketName.rapid-test-a"
      notify = { failure = { user_ids = range(2000001, 2000041) }, success = { team_ids = range(1000001, 1000012) } }
    }] }
  }

  expect_failures = [output.buckets]
}

run "a_source_id_that_names_a_folder_the_deploy_makes_stops_the_plan" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws = { BUCKETS = [
      { bucket_name = "rapid-test-a", service_account_id = "3000001", source_id = "intake-reports", contributor_id = "c" },
      { bucket_name = "rapid-test-b", service_account_id = "3000002", source_id = "uploads", contributor_id = "c" },
    ] }
  }

  expect_failures = [output.buckets]
}

# Each environment's committed config passes every check
run "dev_config_passes" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = merge(yamldecode(file("../config/aws/base.yaml")), yamldecode(file("../config/aws/dev.yaml")))
    template = yamldecode(file("../config/synapse/dev.yaml"))
  }

  assert {
    condition     = keys(output.buckets) == ["rapid-dev-provider-example"]
    error_message = "dev has one provider bucket"
  }
}

run "prod_config_passes" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = merge(yamldecode(file("../config/aws/base.yaml")), yamldecode(file("../config/aws/prod.yaml")))
    template = yamldecode(file("../config/synapse/prod.yaml"))
  }
}

run "sandbox_config_passes" {
  command = plan

  module {
    source = "./modules/config"
  }

  variables {
    aws      = merge(yamldecode(file("../config/aws/base.yaml")), yamldecode(file("../config/aws/sandbox.yaml")))
    template = yamldecode(file("../config/synapse/sandbox.yaml"))
  }
}
