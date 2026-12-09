# Fabric POC — Agent instructions

You are working in the **Fabric POC** Microsoft Fabric data platform. Follow these rules for every change.

## Platform map

| Workspace | What lives here | Git path | Item prefix |
|-----------|-----------------|----------|-------------|
| `ingestion` | Bronze, silver, and gold notebooks, dataflows, copy jobs | `solution/ingestion/` | `nb_poc_bronze_*`, `nb_poc_silver_*`, `nb_poc_gold_*`, `df_poc_*`, `cj_poc_*` |
| `data-stores` | Lakehouses `Landing`, `Base`, `Curated` | `solution/data-stores/` | lakehouse names only |
| `orchestration` | Pipelines | `solution/orchestration/` | `pl_poc_*` |
| `reporting` | Semantic models and reports (Curated DirectLake) | `solution/reporting/` | `sm_*`, reports |

There is no Core, Prepare, Model, or Present workspace. Do not add one.

**Never rename** lakehouses `Landing` / `Base` / `Curated` or capacity without an explicit migration plan.

## Naming

Pattern: `<prefix>_poc_<layer>_<source/purpose>[_<entity>]` (lowercase, underscores).

- Tables bronze/silver: `{source}_{entity}` under schemas `bronze` / `silver`
- Gold (schema-less Curated / `dbo`): `dim_*`, `fact_*` / `fct_*`, `bridge_*` — FQN `` `Curated`.`dbo`.`{table}` ``
- Registry: `docs/NAMING.md` and `docs/fabric_naming_conventions.md`

## Notebooks (Fabric Git format)

Each notebook is a folder:

```
nb_poc_silver_sample.Notebook/
├── .platform              # type Notebook, displayName, stable logicalId
└── notebook-content.py    # Fabric cell markers — NOT Databricks # MAGIC
```

Keep `# METADATA` / `# META` / `# CELL` delimiters intact. Put lakehouse binds in the top META block.

Required code style:

- Constants: `LANDING_LAKEHOUSE`, `BASE_LAKEHOUSE`, `CURATED_LAKEHOUSE`, `BRONZE_TABLE`, `TARGET_TABLE`, `PIPELINE_NAME`, `BRONZE_FQN`, `TARGET_FQN`
- Delta opts: `optimizeWrite`, `autoCompact`, `schema.autoMerge`
- Audit cols: `_pipeline_name`, `_load_timestamp`
- Silver: MERGE (incremental) / overwrite+schema when missing / full-refresh with `whenNotMatchedBySourceDelete`
- Gold dims: prefer SCD2 via `solution/ingestion/utils/scd2_utils.py` for production dims; sample dims may overwrite
- Gold facts: never overwrite with an incremental slice — MERGE on business key; full refresh uses overwrite

Clone patterns from a peer notebook in the same layer rather than inventing a new structure.

## Wiring a new notebook

1. Create `*.Notebook/` + `.platform` + `notebook-content.py`
2. Add to `pl_poc_{bronze|silver|gold}` and keep DAG deps in sync with the layer orchestrator notebook
3. Add to `automation/resources/release/bundles.yml` if selective release is used
4. Do not casually invent conflicting GUIDs — fabric-cicd remaps via `parameter.yml`

## Do / don't

**Do:** match existing notebook cell structure; preserve `.platform` `logicalId` on renames; comment `parameter.yml` find_values; edit `solution/ingestion/utils/scd2_utils.py` then copy into the prepare env CustomLibraries.

**Don't:** use Databricks `# MAGIC`; put gold tables under a `gold` schema on Curated; overwrite gold facts with incremental slices; commit secrets.
