# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {}
# META }

# CELL ********************

# Gold DAG (dims before facts). Keep in sync with pl_poc_gold.
GOLD_NOTEBOOKS = [
    "nb_poc_gold_dim_date",
    "nb_poc_gold_dim_customer",
    "nb_poc_gold_fact_orders",  # depends on dim_customer
]

print("Gold notebooks expected by pl_poc_gold:")
for name in GOLD_NOTEBOOKS:
    print(f"  - {name}")
