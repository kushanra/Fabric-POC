# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {}
# META }

# CELL ********************

# Lightweight orchestrator checklist for bronze ingest notebooks.
# Prefer calling notebooks from Data Pipelines (pl_poc_bronze); keep this as a
# documentation / validation entry point when wiring new sources.

BRONZE_NOTEBOOKS = [
    "nb_poc_bronze_sample",
]

print("Bronze notebooks expected by pl_poc_bronze:")
for name in BRONZE_NOTEBOOKS:
    print(f"  - {name}")
