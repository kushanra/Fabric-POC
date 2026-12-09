# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {}
# META }

# CELL ********************

SILVER_NOTEBOOKS = [
    "nb_poc_silver_sample",
]

print("Silver notebooks expected by pl_poc_silver:")
for name in SILVER_NOTEBOOKS:
    print(f"  - {name}")
