---
applyTo: "solution/**/*.Notebook/**"
---

# Fabric notebook conventions

- Use Fabric cell markers (`# CELL`, `# META`), never Databricks `# MAGIC`.
- Naming: `nb_poc_{bronze|silver|gold}_*`.
- Preserve `.platform` `logicalId` when renaming display names.
- Bind lakehouses in the top METADATA block.
- Include `_pipeline_name` and `_load_timestamp` audit columns on writes.
