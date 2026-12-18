# schema/

- Each config object has one draft-07 JSON Schema, `schema/src/<Name>.schema.json`, whose `$ref` to another object is `#/definitions/<Name>`; `src/config_schema.py` bundles them.
- `python tools/make_schema_docs.py` writes `schema/rapid-config.schema.json` and `docs/reference/schemas.md` from `schema/src/` and the `config/*/example.yaml` files: run it after changing any of those, and never edit its outputs by hand. `test_generated_files_are_current` in `tests/unit/test_config_schema.py` fails on a stale output.
- Each `description` is Markdown for `docs/reference/schemas.md`: a long one's first sentence fills its table cell and the rest goes under the table, so that sentence must stand alone. A backticked key, enumeration value or `LINKS` entry of `tools/make_schema_docs.py` becomes a link.
- A rule about one file's shape goes in its schema. A rule across entries or files, such as unique names or each bucket having one project, goes in `local.problems` of `infra/modules/config/main.tf`, which fails the plan, with a run in `infra/tests/config.tftest.hcl`.
