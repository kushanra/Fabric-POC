# Lineage

Placeholder for generated lineage. Notebooks live in `solution/ingestion`, pipelines in `solution/orchestration`, and semantic models and reports in `solution/reporting`. Document source → bronze → silver → gold → semantic model → report here (or regenerate with a lineage script).

## Sample path

```
sample (in-notebook rows)
  → Landing.bronze.sample_orders          [ingestion / nb_poc_bronze_sample]
  → Base.silver.sample_orders             [ingestion / nb_poc_silver_sample]
  → Curated.dbo.dim_customer              [ingestion / nb_poc_gold_dim_customer]
  → Curated.dbo.dim_date                  [ingestion / nb_poc_gold_dim_date]
  → Curated.dbo.fact_orders               [ingestion / nb_poc_gold_fact_orders]
```

Lakehouses `Landing`, `Base`, and `Curated` are in the `data-stores` workspace. Notebooks that write them are in `ingestion`. Semantic models and reports that read `Curated` belong in `reporting`.

## Orchestration

Pipelines live in `orchestration`.

```
pl_poc_master
  → pl_poc_bronze → nb_poc_bronze_sample
  → pl_poc_silver → nb_poc_silver_sample
  → pl_poc_gold   → dim_date, dim_customer → fact_orders
```
