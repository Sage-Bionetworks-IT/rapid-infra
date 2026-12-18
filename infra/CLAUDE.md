# infra/

One OpenTofu root and one state per environment. The rules of the code, with their reasons: [docs/develop/deploy.md#the-opentofu-code](../docs/develop/deploy.md#the-opentofu-code).

## Retained resources

- Every `resource` block has `lifecycle { destroy = false }`, except each bucket's sidecar rules, their targets and its SSM parameter, and the alarm email's subscription, all in `infra/modules/sync-pipeline/main.tf`; `tests/unit/test_tofu.py` fails on any other block without it, and on any of those with it.
- A module call's `lifecycle` takes no `destroy`, so every retained resource is a `resource` block of `infra/` or of a local module under `infra/modules/`; a registry module suits only resources that config may destroy.
- Adding back a forgotten resource, or adopting one made outside OpenTofu, takes an `import` block ([how](../docs/develop/deploy.md#add-a-retained-resource-back)).
- Every `import` block's `for_each` must be empty with the test config, `infra/tests/config/`, because `tofu test` panics on an import ("Importing is not supported in testing context").

## Checked by tests/unit/test_tofu.py

- Every S3 bucket is an `infra/modules/hardened-bucket` call, and every `synapse_*` resource is in `infra/modules/provider-bucket`.
- `tests/unit/test_tofu.py` asserts exact `depends_on` lists, bucket policy statements and ACLs from the plans of `infra/tests/*.tftest.hcl`: change the test in the same commit as any of them.

## Synapse

- Synapse tokens exist only as the ephemeral `var.synapse_tokens`, which `infra/deploy.sh` passes to tofu on a pipe: never put a token in state, a plan, an output, an environment variable or a process's arguments. `infra/deploy.sh apply` fails when the state holds a token.
- Each service account has its own `synapse.service_account` provider instance (`for_each`, `allowed_user_ids = [each.key]`), which refuses any other user's token; `infra/buckets.tf` passes each bucket's module its account's instance.
- A plan that drops a service account's last bucket fails with `Provider instance not present`: run `tofu state rm 'module.provider_bucket["<bucket>"]'` first ([steps](../docs/develop/deploy.md#drop-a-service-accounts-last-bucket)).
- The Synapse provider has no registry release ([its build](../docs/develop/deploy.md#the-synapse-provider)). A new provider commit changes `commit` and `version` in `infra/synapse-provider.sh`, since a build already in the mirror under the same version is reused, `version` in `infra/versions.tf`, and the lock file's `h1:` hashes for linux_amd64, linux_arm64, darwin_arm64 and darwin_amd64; `tests/unit/test_tofu.py` checks that the three agree.

## Evaluation order

- OpenTofu evaluates the backend and the provider blocks before anything else, so they read only `var.env`, `var.config_dir` and the locals decoded from the config files in `infra/config.tf`, never a resource, a data source or a module output.
- `.tflint.hcl` turns off `terraform_required_providers`, because tflint cannot parse `providers = { synapse = synapse.service_account[...] }`; `infra/versions.tf` pins every provider instead.
