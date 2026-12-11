# Fabric POC naming registry

Concrete names for this POC. The rules behind them are in [`fabric_naming_conventions.md`](fabric_naming_conventions.md).

## Project token

Use **`poc`** as the project identifier in item names (not a customer or product brand).

```
<prefix>_poc_<layer>_<source/purpose>[_<entity>]
```

## Workspaces

Automation creates `{environment}-{layer}`:

| Workspace | Dev example | Git folder |
|-----------|-------------|------------|
| `ingestion` | `dev-ingestion` | `solution/ingestion` |
| `data-stores` | `dev-data-stores` | `solution/data-stores` |
| `orchestration` | `dev-orchestration` | `solution/orchestration` |
| `reporting` | `dev-reporting` | `solution/reporting` |

Environments: `dev`, `tst`, `prd` (so test is `tst-ingestion`).

Do not add a separate prepare, model, or core workspace. A new source is a new notebook in `ingestion`.

Feature work uses a short-lived workspace, not `dev-*`:

```text
feature/<initials>-<issueKey>-<slug>
feature/reporting/<initials>-<issueKey>-<slug>
```

Example: branch `feature/kr-DEMO-1-sample_orders` creates `branch-data-stores-DEMO-1`, `branch-ingestion-DEMO-1`, and `branch-orchestration-DEMO-1`. Branch `feature/reporting/kr-DEMO-1-sample_orders` creates `branch-reporting-DEMO-1`. Those workspaces are deleted when the pull request is merged.

## Lakehouses (`data-stores`)

| Name | Schema(s) | Purpose |
|------|-----------|---------|
| Landing | `bronze`, `control` | Raw ingestion |
| Base | `silver` | Cleansed / standardized |
| Curated | `dbo` (default) | Star schema / gold |

## Code items

| Type | Prefix | Example |
|------|--------|---------|
| Notebook bronze | `nb_poc_bronze_` | `nb_poc_bronze_sample` |
| Notebook silver | `nb_poc_silver_` | `nb_poc_silver_sample` |
| Notebook gold | `nb_poc_gold_` | `nb_poc_gold_fact_orders` |
| Pipeline | `pl_poc_` | `pl_poc_master` |
| Dataflow | `df_poc_bronze_` | `df_poc_bronze_erp_orders` |
| Copy job | `cj_poc_bronze_` | `cj_poc_bronze_sql_customers` |
| Spark env | `poc-*-env` | `poc-ingest-env`, `poc-prepare-env` (both in `ingestion`) |
| Semantic model | `sm-poc-` / `sm_poc_` | `sm-poc-sample` |

## Tables

| Layer | Pattern | Example |
|-------|---------|---------|
| Bronze | `{source}_{entity}` in `bronze` | `sample_orders` |
| Silver | same name in `silver` | `sample_orders` |
| Gold dim | `dim_{entity}` | `dim_customer` |
| Gold fact | `fact_{entity}` / `fct_{entity}` | `fact_orders` |
| Gold bridge | `bridge_{a}_{b}` | `bridge_account_reportline` |
| Control | `control.*` on Landing | `control.watermarks` |

## Audit columns

- `_pipeline_name` — notebook / pipeline display name
- `_load_timestamp` — UTC load time
- Bronze may also use `_ingestion_time`, `_source_system`
