# Fabric POC

Microsoft Fabric medallion platform proof-of-concept: **Landing (bronze) → Base (silver) → Curated (gold)**, in four Fabric workspaces.

This repo follows the same solution layout and automation approach as a production Fabric Git + fabric-cicd platform, with a small sample end-to-end path you can run and extend.

## Architecture

Four workspaces. Do not add a prepare, model, core, or present workspace. Bronze, silver, and gold notebooks share ingestion. Semantic models and reports share reporting.

| Workspace | Git path | What lives here |
|-----------|----------|-----------------|
| `{env}-ingestion` | `solution/ingestion/` | Notebooks, Copy Jobs, dataflows, Spark environments (bronze, silver, and gold) |
| `{env}-data-stores` | `solution/data-stores/` | Lakehouses `Landing`, `Base`, `Curated` |
| `{env}-orchestration` | `solution/orchestration/` | Pipelines only (`pl_poc_*`) |
| `{env}-reporting` | `solution/reporting/` | Semantic models and Power BI reports |

`{env}` is `dev`, `tst`, or `prd` (for example `dev-ingestion`).

## Solution layout

```
solution/
  ingestion/      # bronze, silver, and gold notebooks, Spark envs, SCD2 helper
  data-stores/    # lakehouses (created by fabric_setup, not notebooks)
  orchestration/  # layer and master pipelines
  reporting/      # semantic models and reports
automation/
  scripts/       # fabric_setup, fabric_release, parameter builders
  resources/     # infrastructure JSON, parameters, release bundles
docs/            # naming, setup, lineage
.github/workflows/  # GitHub Actions
```

## Sample path

1. `nb_poc_bronze_sample` → `Landing.bronze.sample_orders`
2. `nb_poc_silver_sample` → `Base.silver.sample_orders`
3. `nb_poc_gold_dim_date` / `dim_customer` / `fact_orders` → `Curated.dbo.*`
4. `pl_poc_master` invokes bronze → silver → gold pipelines

## Quick start

1. Copy `automation/credentials/credentials_template.json` → `credentials.json` and fill SPN + Git values.
2. Set `capacity_name` and Admin group id in `automation/resources/environments/infrastructure*.json`.
3. Create workspaces / items:
   ```bash
   cd automation/resources && pip install -r requirements.txt
   python ../scripts/fabric_setup.py --environment dev --credentials ../credentials/credentials.json
   ```
4. In Fabric, connect each workspace to GitHub using the directory in the table above (`solution/ingestion`, `solution/data-stores`, `solution/orchestration`, `solution/reporting`).
5. Open notebooks in Fabric, bind lakehouses, run bronze → silver → gold (or `pl_poc_master`).

## Feature branch demo

This is the fabric-ops path. A feature branch gets its own Fabric workspace. Merging the pull request deletes that workspace. It does not update `dev`, `tst`, or `prd`.

Both feature workflows must be on `main` before the demo. They share `.github/scripts/fabric-branch-workspace.sh`. Besides the service principal secrets, they need `FABRIC_CAPACITY_ID` and `FABRIC_GIT_CONNECTION_ID` (the Fabric connection that can read this GitHub repo).

Branch shape:

```text
feature/<workspace>/<initials>-<issueKey>-<slug>
```

`<workspace>` is `ingestion`, `data-stores`, `orchestration`, or `reporting`.

Example: `feature/ingestion/kr-DEMO-1-sample_orders` creates `branch-ingestion-DEMO-1` and connects it to `solution/ingestion` on that branch. A later push to the same branch updates the workspace from Git.

Approve the pull request, then merge it into `main`. `fabric-feature-cleanup.yml` deletes `branch-*` when the branch is `feature/<workspace>/...`. Closing the pull request without merging does not delete it. The merge does not update `dev-*`, `tst-*`, or `prd-*`.

Test is the `tst` environment (`tst-ingestion`, `tst-data-stores`, `tst-orchestration`, `tst-reporting`). Run `solution-release-single.yml` (default target `tst`), or push `releases/release*` so `solution-release-multistage.yml` publishes to `tst` and then `prd`. Those workspaces must already exist (`solution-setup.yml`).

## GitHub Actions

Setup, cleanup, and release use `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`, and `FABRIC_CLIENT_SECRET`. Setup also uses the secret `GIT_PAT` when it creates the GitHub connection. The feature workflows also use `FABRIC_CAPACITY_ID` and `FABRIC_GIT_CONNECTION_ID`.

| Workflow | When it runs |
|----------|----------------|
| `fabric-feature-branch.yml` | Push to `feature/<workspace>/...` |
| `fabric-feature-cleanup.yml` | Pull request merged into `main`. Deletes `branch-*` |
| `solution-setup.yml` | Manual |
| `solution-cleanup.yml` | Manual. Deletes the `dev` / `tst` / `prd` workspaces you list |
| `solution-release-single.yml` | Manual. Default target `tst` |
| `solution-release-multistage.yml` | Push to `releases/release*`, or manual. Releases `tst`, then `prd` |
| `solution-release-octopus.yml` | Manual. Merges open `feature/*` pull requests and starts the single-stage release |

`build-solution.yml` and `release-solution.yml` are called by the release workflows. They do not appear as separate runs.

## Naming

Pattern: `<prefix>_poc_<layer>_<source/purpose>[_<entity>]` (lowercase, underscores).

See [`docs/NAMING.md`](docs/NAMING.md) and [`docs/fabric_naming_conventions.md`](docs/fabric_naming_conventions.md).

## Agent instructions

See [`AGENTS.md`](AGENTS.md) for AI-assisted development rules.
