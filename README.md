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

This is the fabric-ops path. A feature branch gets its own Fabric workspaces. Merging the pull request deletes those workspaces. It does not update `dev`, `tst`, or `prd`.

Both feature workflows must be on `main` before the demo. They share `.github/scripts/fabric-branch-workspace.sh`. Besides the service principal secrets, they need `FABRIC_GIT_CONNECTION_ID` (the Fabric connection that can read this GitHub repo). The capacity id is `capacity_id` in `automation/resources/environments/feature.json`.

Branch shapes:

```text
feature/<initials>-<issueKey>-<slug>
feature/reporting/<initials>-<issueKey>-<slug>
```

Example: `feature/kr-DEMO-1-sample_orders` creates `branch-data-stores-DEMO-1`, `branch-ingestion-DEMO-1`, and `branch-orchestration-DEMO-1`. Each is connected to that layer's `solution/` directory on the same branch. `feature/reporting/kr-DEMO-1-sample_orders` creates only `branch-reporting-DEMO-1`. A later push to the same branch updates those workspaces from Git.

Approve the pull request, then merge it into `main`. `fabric-feature-cleanup.yml` deletes the `branch-*` workspaces for that feature. Closing the pull request without merging does not delete them. The merge does not update `dev-*`, `tst-*`, or `prd-*`.

A pipeline committed from a feature workspace stores that workspace's notebook ids. A lakehouse attached by hand is stored the same way: the notebook keeps the feature data-stores lakehouse id. Source control Update on `dev-orchestration` or `dev-ingestion` cannot rebind those ids. Run **Solution deploy dev** after the merge. It publishes `data-stores`, then `ingestion`, then `orchestration`, points each notebook or pipeline activity at the dev item of the same name, and points a notebook's default lakehouse at the dev lakehouse of the same name (`Landing`, `Base`, or `Curated` in `dev-data-stores`). The same rewrite runs for a `tst` or `prd` release.

Test is the `tst` environment (`tst-ingestion`, `tst-data-stores`, `tst-orchestration`, `tst-reporting`). Run `solution-release-single.yml` (default target `tst`), or push `releases/release*` so `solution-release-multistage.yml` publishes to `tst` and then `prd`. Those workspaces must already exist (`solution-setup.yml`).

## GitHub Actions

Setup, cleanup, and release use `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`, and `FABRIC_CLIENT_SECRET`. Setup also uses the secret `GIT_PAT` when it creates the GitHub connection. The feature workflows also use `FABRIC_GIT_CONNECTION_ID`.

| Workflow | When it runs |
|----------|----------------|
| `fabric-feature-branch.yml` | Push to `feature/<initials>-<issueKey>-<slug>` or `feature/reporting/...` |
| `fabric-feature-cleanup.yml` | Pull request merged into `main`. Deletes the feature `branch-*` workspaces |
| `solution-setup.yml` | Manual |
| `solution-cleanup.yml` | Manual. Deletes the `dev` / `tst` / `prd` workspaces you list |
| `solution-deploy-dev.yml` | Manual. Publishes `main` into the `dev-*` workspaces and rebinds cross-workspace notebook and pipeline ids |
| `solution-release-single.yml` | Manual. Default target `tst` |
| `solution-release-multistage.yml` | Push to `releases/release*`, or manual. Releases `tst`, then `prd` |
| `solution-release-octopus.yml` | Manual. Merges open `feature/*` pull requests and starts the single-stage release |

`build-solution.yml` and `release-solution.yml` are called by the release workflows. They do not appear as separate runs.

## Naming

Pattern: `<prefix>_poc_<layer>_<source/purpose>[_<entity>]` (lowercase, underscores).

See [`docs/NAMING.md`](docs/NAMING.md) and [`docs/fabric_naming_conventions.md`](docs/fabric_naming_conventions.md).

## Agent instructions

See [`AGENTS.md`](AGENTS.md) for AI-assisted development rules.
