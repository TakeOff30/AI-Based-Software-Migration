# Changelog

## Unreleased

### Changed

- **`FilePatch` no longer includes `new_content`.** Patches are applied only via `unified_diff` in `execute_migration_node`, which removes the failure mode where a placeholder string (e.g. literal `"null"`) overwrote entire files. Migration plan and ADK executor prompts were updated; unit tests construct patches with `compute_diff` only.
