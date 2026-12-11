# Fabric POC setup guide

## Prerequisites

- Microsoft Fabric capacity (F-SKU)
- Entra ID app registration (SPN) with Fabric admin / workspace create rights
- GitHub repo for Git integration
- Python 3.12+

## 1. Credentials

```bash
cp automation/credentials/credentials_template.json automation/credentials/credentials.json
```

Fill `tenant_id`, `client_id`, `client_secret`, and `github_pat` (if using GitHub Git connection).

## 2. Infrastructure config

Edit:

- `automation/resources/environments/infrastructure.json` — `capacity_name`, Admin group id, workspace name template
- `infrastructure.dev.json` — Git owner/repo, primary env flags
- `infrastructure.tst.json` / `infrastructure.prd.json` — env-specific overrides

## 3. Create workspaces and store items

```bash
cd automation/resources
python -m pip install -r requirements.txt
python ../scripts/fabric_setup.py --environment dev --credentials ../credentials/credentials.json
```

This creates the four workspaces and the data-store lakehouses (`Landing`, `Base`, `Curated`).

## 4. Git connect

In Fabric portal, connect each workspace to this repo with directory:

| Workspace | Git directory |
|-----------|---------------|
| `{env}-ingestion` | `solution/ingestion` |
| `{env}-data-stores` | `solution/data-stores` |
| `{env}-orchestration` | `solution/orchestration` |
| `{env}-reporting` | `solution/reporting` |

## 5. Bind lakehouses and run sample

1. Open `nb_poc_bronze_sample` → default lakehouse `Landing` → run
2. Open `nb_poc_silver_sample` → default lakehouse `Base` (also needs Landing) → run
3. Run gold notebooks in order: `dim_date`, `dim_customer`, `fact_orders`
4. Or run `pl_poc_master` after pipeline activity IDs are remapped to live item GUIDs

## 6. Feature branch demo

Add these repository secrets before the first feature push:

| Secret | Value |
|--------|--------|
| `FABRIC_TENANT_ID` | Entra tenant id |
| `FABRIC_CLIENT_ID` | Service principal application id |
| `FABRIC_CLIENT_SECRET` | Service principal secret |
| `FABRIC_GIT_CONNECTION_ID` | Existing Fabric GitHub connection id for this repo |

The feature capacity id is `capacity_id` in `automation/resources/environments/feature.json`.

Merge `.github/workflows/fabric-feature-branch.yml` and `.github/workflows/fabric-feature-cleanup.yml` to `main` first. Then:

1. Push `feature/kr-DEMO-1-sample_orders`.
2. In the Actions log, confirm `branch-data-stores-DEMO-1`, `branch-ingestion-DEMO-1`, and `branch-orchestration-DEMO-1`, each connected to its `solution/` directory.
3. Open a pull request into `main`, approve it, and merge it.
4. `fabric-feature-cleanup.yml` deletes those three workspaces. The merge does not update `dev` or publish to `tst`. The feature workspaces remain until the merge. Closing the pull request without merging does not delete them.

`feature/reporting/kr-DEMO-1-sample_orders` creates only `branch-reporting-DEMO-1`. The script refuses any workspace whose name does not start with `branch-ingestion-`, `branch-data-stores-`, `branch-orchestration-`, or `branch-reporting-`.

## 7. Other workflows

These stay manual, except the multistage release, which also runs on `releases/release*`. Test in this repo is the `tst` environment.

| Workflow | Run it when |
|----------|-------------|
| `solution-setup.yml` | Create `dev`, `tst`, and/or `prd` workspaces. Input defaults to `dev,tst,prd`. |
| `solution-cleanup.yml` | Delete those long-lived workspaces. Same input. This does not delete `branch-*` workspaces. |
| `solution-release-single.yml` | Publish the solution to one environment. Default `tst`. |
| `solution-release-multistage.yml` | Publish to `tst`, then `prd`. Also runs on a push to `releases/release*`. |
| `solution-release-octopus.yml` | Merge every open `feature/*` pull request into a temporary branch and start the single-stage release. |

Setup, cleanup, and release read `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`, and `FABRIC_CLIENT_SECRET`. Setup also reads the secret `GIT_PAT`.

## 8. Parameter.yml / fabric-cicd

After setup, capture DEV item/workspace GUIDs into `automation/resources/parameters/parameter.yml` find/replace entries so releases remap IDs for `tst` / `prd`.

Use `automation/resources/release/bundles.yml` for selective releases.
