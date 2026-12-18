# The root module, planned with mock providers, with the config in tests/config/ (env test):
#   tofu -chdir=infra test -var env=test -var config_dir=tests/config
# The backend is evaluated before any run's variables, so env and config_dir come from the
# command line.

mock_provider "aws" {}

run "the_config_merges_the_env_file_into_base_key_by_key" {
  command = plan

  assert {
    condition     = local.config.SYNC.max_concurrency == 7 && local.config.SYNC.sidecar_filename == "sidecar.json"
    error_message = "The env file's SYNC.max_concurrency must override base's, which keeps its other SYNC keys"
  }
}
