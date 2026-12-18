# infra/tests/

- `mock_provider "synapse"` repeats the root's `alias` and `for_each`, but a mock's defaults cannot use `each.key` ("Variables not allowed"): give one instance's values with an `override_resource` on `module.provider_bucket["<bucket>"].<resource>`, as `infra/tests/root.tftest.hcl` does.
- A resource whose ARN another resource takes needs a `mock_resource` default with a valid ARN, because the aws provider validates ARNs and rejects the mock's random strings.
- Config scenarios, such as a dropped bucket or no bucket, are an `override_module` of `module.config`'s `buckets` output.
- `tests/unit/test_tofu.py` and `tests/unit/test_pipeline.py` read the plans of runs here by run name (`_test_plans(...)["<run>"]`), so a renamed run needs the new name there too.
