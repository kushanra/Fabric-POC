# Microsoft Fabric Naming Conventions

> **Source:** [The Name Game – Naming Microsoft Fabric from tenant to table](https://data-mozart.com/the-name-game-naming-microsoft-fabric-from-tenant-to-table/) by Nikola (Data Mozart)  
> **Last updated (source):** April 20, 2026

Naming rules for this Fabric POC. General ideas below are adapted from [The Name Game](https://data-mozart.com/the-name-game-naming-microsoft-fabric-from-tenant-to-table/) (Nikola, Data Mozart, April 20, 2026). Where that article uses domain-prefixed workspaces or a `gold` schema, this repo does not. The workspace, lakehouse, and item names in the sections below are the ones to follow. Concrete examples are also listed in [`NAMING.md`](NAMING.md).

---

## Table of Contents

1. [Why Naming Matters More in Fabric](#why-naming-matters-more-in-fabric)
2. [Four Principles](#four-principles)
3. [Tenant Level: Capacities and Domains](#tenant-level-capacities-and-domains)
4. [Workspaces](#workspaces)
5. [Folders Inside Workspaces](#folders-inside-workspaces)
6. [Data Items](#data-items)
7. [Lakehouse Internals](#lakehouse-internals)
8. [Code Items](#code-items)
9. [Non-Negotiables](#non-negotiables)
10. [Wrap-up](#wrap-up)

---

## Why Naming Matters More in Fabric

Naming conventions aren't new in the data world, but Microsoft Fabric amplifies the stakes:

1. **Unified platform** — The same item can be referenced from a notebook, SQL endpoint, semantic model, pipeline, Power BI report, and Git repository. One name, many consumers.
2. **Folders are organizational only** — They don't carry permissions, and Git integration still has gaps around them. Item names must encode meaning.
3. **Hidden dependencies** — Renaming a Lakehouse can break notebook mounts; renaming a semantic model can break deployment pipeline rules.

Good names are the cheapest insurance policy you'll buy.

---

## Four Principles

### Principle 1: Pattern beats personal taste

A team following a slightly suboptimal convention outperforms a team where everyone follows their own perfect one. Pick the pattern, document it, enforce it.

### Principle 2: Read left to right, most general to most specific

`nb_poc_bronze_sample` tells you item type → project → layer → entity. `sample_bronze_poc_nb` holds the same information but sorts poorly.

### Principle 3: Optimize for sorting, not for English

You spend more time scanning alphabetical lists than reading names aloud. Prefixes matter: `lh_Sales` and `lh_customers` cluster together; `Sales_lh` and `Customers_lh` scatter.

### Principle 4: Names should describe purpose, not implementation

`pl_LoadOrdersFromADLS_v2` ages badly when the source changes. `pl_sales_bronze_orders_ingest` describes what it does and survives source changes.

---

## Tenant Level: Capacities and Domains

### Capacities

A Fabric capacity is a billing and compute boundary. The name should answer:

1. **Who owns it?** — Organization, business unit, or shared platform team
2. **What's it for?** — Production, development sandbox, or specific project
3. **(Optional) What size?** — F-SKU (helps with cost reviews)

**Pattern:**

```
fab-<org>-<purpose>-<sku>
```

**Examples:**

| Name | Description |
|------|-------------|
| `fab-contoso-prod-f64` | Main production capacity |
| `fab-contoso-dev-f8` | Shared development capacity |
| `fab-contoso-finance-f32` | Dedicated capacity for Finance domain |

Use `fab-` (not `cap-`) because a Fabric capacity is an Azure resource that appears alongside VMs, storage accounts, and Key Vaults. The prefix makes the Fabric footprint visible across the subscription.

> **Warning:** Capacity names cannot be changed in the Fabric Admin portal once set.

### Domains

Domains organize workspaces by **business meaning**, not technical structure. They should map to data mesh subjects, business units, or your governance structure.

**Business-aligned (correct):** `Finance`, `Marketing`, `Supply Chain`

**Technology-aligned (wrong):** `Lakehouses`, `PowerBI`, `Pipelines`

**Pattern:**

```
<BusinessDomain>
<BusinessDomain> – <Subdomain>
```

**Examples:**

- `Finance`
- `Finance – Treasury`
- `Marketing – Campaigns`

Keep names readable. Domains appear prominently in the OneLake catalog — avoid abbreviations.

---

## Workspaces

This repository uses **four workspaces**. Each one is a unit of access, deployment, and Git integration. Do not add a prepare, model, core, or present workspace. A new source is a new notebook in `ingestion`, not a new workspace.

**Pattern:**

```
<environment>-<workspace>
```

`<environment>` is `dev`, `tst`, or `prd`. `<workspace>` is one of the four names below.

| Workspace | Dev example | Git directory | What lives here |
|-----------|-------------|---------------|-----------------|
| `ingestion` | `dev-ingestion` | `solution/ingestion` | Notebooks, Copy Jobs, dataflows, and Spark environments. Bronze, silver, and gold transforms stay here. |
| `data-stores` | `dev-data-stores` | `solution/data-stores` | Lakehouses only: `Landing`, `Base`, `Curated`. |
| `orchestration` | `dev-orchestration` | `solution/orchestration` | Pipelines only. |
| `reporting` | `dev-reporting` | `solution/reporting` | Semantic models and Power BI reports. |

`fabric_setup.py` creates these from `automation/resources/environments/infrastructure.json`. The name template is `{environment}-{layer}`.

Concrete names for this POC are listed in [`NAMING.md`](NAMING.md).

### Git

Each workspace connects to its own directory under `solution/`. `main` is the dev branch. `fabric-cicd` promotes items to `tst` and `prd`; those environments are not separate Git branches.

A feature branch `feature/<initials>-<issueKey>-<slug>` gets `branch-data-stores-<issueKey>`, `branch-ingestion-<issueKey>`, and `branch-orchestration-<issueKey>`. A branch `feature/reporting/<initials>-<issueKey>-<slug>` gets `branch-reporting-<issueKey>` only. GitHub Actions creates them on push and deletes them when the pull request is merged. It never deletes `dev-*`, `tst-*`, or `prd-*`.

---

## Folders Inside Workspaces

Workspace folders (GA December 2024) support up to ten nesting levels, but use them carefully:

- **Not a permission boundary** — Workspace access applies to all folders equally.
- **Git integration gaps** — Folder hierarchy may not survive Git round-trips cleanly.
- **Don't replace item names** — Folders disappear when items are opened in Power BI, notebooks, or SQL queries.

**Folder strategies:**

| Strategy | Best for | Notes |
|----------|----------|-------|
| By item type (`Lakehouses`, `Notebooks`, `Pipelines`) | Smaller workspaces | Duplicates `lh_`, `nb_`, `pl_` prefix info |
| By medallion layer (`Bronze`, `Silver`, `Gold`) | Single-project workspaces | Less useful with multiple projects |
| By topic/solution (`Sales`, `Inventory`, `Customer360`) | Larger, source-aligned workspaces | Recommended for scale |
| By process (`ingestion`, `data-stores`, `orchestration`, `reporting`) | This repository | These are separate workspaces, not folders inside one workspace |
| By environment (`DEV`, `TST`, `PRD`) | — | **Avoid** — breaks deployment pipeline model |

**Folder naming rules:**

- Business-meaningful, readable names
- No spaces if possible; PascalCase or hyphenated lowercase
- No `fld_` prefix (the UI already indicates folders)
- Limit depth to **one or two levels** — avoid folder sprawl

---

## Data Items

Lakehouses live in `data-stores`. Their names are fixed for this POC. Do not rename them without a migration plan.

| Lakehouse | Workspace | Schemas | Purpose |
|-----------|-----------|---------|---------|
| `Landing` | `data-stores` | `bronze`, `control` | Raw ingestion |
| `Base` | `data-stores` | `silver` | Cleansed, standardized |
| `Curated` | `data-stores` | `dbo` | Star schema (dimensions and facts) |

Semantic models and reports live in `reporting`.

| Prefix | Item type | Example |
|--------|-----------|---------|
| `sm-poc-` or `sm_poc_` | Semantic model | `sm-poc-sample` |
| `rpt_` | Report | `rpt_poc_orders` |

> **Rule:** Never use the same name for a lakehouse and the semantic model on top of it. Gold tables stay in `Curated.dbo` (`dim_*`, `fact_*`). Do not put them under a `gold` schema.

---

## Lakehouse Internals

Use **schemas** to separate medallion layers. Each layer is its own lakehouse.

```
Landing.bronze.<source>_<entity>     sample_orders
Base.silver.<source>_<entity>        sample_orders
Curated.dbo.dim_<entity>             dim_customer
Curated.dbo.fact_<entity>            fact_orders
Landing.control.<name>               watermarks
```

### Bronze (`Landing`)

Tables named after the source entity, under schema `bronze`.

- `sample_orders` — as landed, with audit columns `_pipeline_name`, `_load_timestamp`, `_source_system`, `_ingestion_time`
- No business renaming of source columns in bronze

### Silver (`Base`)

Conformed and cleaned, under schema `silver`. The table name matches bronze. Silver writes its own audit columns.

### Gold (`Curated`)

Dimensional tables in schema `dbo` (Curated has no separate `gold` schema):

- `dim_` — dimension tables (`dim_customer`, `dim_date`)
- `fact_` or `fct_` — fact tables (`fact_orders`)
- `bridge_` — bridge tables

**Example:**

```sql
SELECT * FROM Curated.dbo.fact_orders
```

---

## Code Items

**Pattern:**

```
<prefix>_poc_<layer>_<source/purpose>[_<entity>]
```

Lowercase and underscores. The project token is `poc`. Pipelines use `pl_poc_`. Spark environments use `poc-<purpose>-env`.

| Item | Workspace folder | Purpose |
|------|------------------|---------|
| `nb_poc_bronze_sample` | `solution/ingestion` | Land sample orders in `Landing.bronze` |
| `nb_poc_silver_sample` | `solution/ingestion` | Bronze to silver |
| `nb_poc_gold_dim_customer` | `solution/ingestion` | Customer dimension |
| `nb_poc_gold_fact_orders` | `solution/ingestion` | Orders fact |
| `pl_poc_master` | `solution/orchestration` | Runs bronze, then silver, then gold |
| `df_poc_bronze_*` | `solution/ingestion` | Dataflow Gen2 |
| `cj_poc_bronze_*` | `solution/ingestion` | Copy job |
| `poc-ingest-env` | `solution/ingestion` | Spark runtime for ingest notebooks |
| `poc-prepare-env` | `solution/ingestion` | Spark runtime for silver and gold notebooks |

**Code item prefixes:**

| Prefix | Item type |
|--------|-----------|
| `pl_` | Pipeline |
| `nb_` | Notebook |
| `df_` | Dataflow Gen2 |
| `cj_` | Copy job |
| `poc-*-env` | Spark environment |

The layer tag (`bronze`, `silver`, `gold`) in notebook names shows which medallion step the notebook writes. It does not mean a separate workspace. Silver and gold notebooks still live in `ingestion`.

**Spark environments:** Keep them in `ingestion`, scoped to a workload (`poc-ingest-env`, `poc-prepare-env`), not one shared default for every notebook.

---

## Non-Negotiables

| Rule | Rationale |
|------|-----------|
| **No spaces** | Spaces become `%20` in URLs, break Git, and complicate shell commands. Use hyphens or underscores consistently. |
| **Lowercase or PascalCase — pick one** | `nb_poc_bronze_sample` is the pattern here; `NB_Poc_Bronze_sample_v2` is not. |
| **No version suffixes** | No `v2`, `final`, `FINAL_REAL`. That's what Git is for. |
| **No personal names in shared items** | `nikola_test_lakehouse` is fine for five minutes, not for shared assets. |
| **Avoid non-standard abbreviations** | `FIN` for Finance is fine; `ABCDE` for "Annual Budget Compilation Data Engine" is not. |
| **Document the convention** | A framework that lives only in your head forks into ten variants the first time you take vacation. |

---

## Wrap-up

Visual organization (coloured icons, folders, task flows) helps you find things **inside one workspace**. Naming conventions help you find things **across workspaces, tools, queries, and people**.

A naming framework is the cheapest architecture to set up and the most expensive to retrofit.

**Two things to remember:**

1. **Pattern beats taste** — A slightly imperfect convention, consistently applied, beats a perfect one nobody follows.
2. **Apply pragmatically, not dogmatically** — This is a starting point for team conversation, not a commandment.

---

## Quick Reference

```
Workspace:        <environment>-<workspace>
                  dev|tst|prd  +  ingestion | data-stores | orchestration | reporting

Git:              solution/<workspace>/

Lakehouses:       Landing.bronze.<source>_<entity>
                  Base.silver.<source>_<entity>
                  Curated.dbo.dim_* | Curated.dbo.fact_* | Curated.dbo.bridge_*

Code items:       <prefix>_poc_<layer>_<purpose>[_<entity>]
                  nb_ | pl_ | df_ | cj_ | poc-*-env
Reports:          sm-poc-* | sm_poc_* | rpt_
```
