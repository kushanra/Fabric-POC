# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "3a7cf907-0a70-4943-98e7-4946d01db158",
# META       "default_lakehouse_name": "Curated",
# META       "default_lakehouse_workspace_id": "831fee68-6dfb-4d68-8f17-b192bde14000",
# META       "known_lakehouses": [
# META         {
# META           "id": "3a7cf907-0a70-4943-98e7-4946d01db158"
# META         },
# META         {
# META           "id": "55fa7d9d-df3e-4cf3-b0ea-8191d78403b6"
# META         }
# META       ]
# META     }
# META   }
# META }


# CELL ********************

from pyspark.sql import functions as F
from pyspark.sql.utils import AnalysisException

BASE_LAKEHOUSE = "Base"
CURATED_LAKEHOUSE = "Curated"
SILVER_FQN = f"`{BASE_LAKEHOUSE}`.`silver`.`sample_orders`"
DIM_CUSTOMER_FQN = f"`{CURATED_LAKEHOUSE}`.`dbo`.`dim_customer`"
TARGET_FQN = f"`{CURATED_LAKEHOUSE}`.`dbo`.`fact_orders`"
PIPELINE_NAME = "nb_poc_gold_fact_orders"

spark.conf.set("spark.databricks.delta.optimizeWrite.enabled", "true")


def _table_exists(table_fqn: str) -> bool:
    try:
        spark.sql(f"DESCRIBE TABLE {table_fqn}")
        return True
    except AnalysisException:
        return False

# CELL ********************

for fqn in (SILVER_FQN, DIM_CUSTOMER_FQN):
    if not _table_exists(fqn):
        raise RuntimeError(f"Required table missing: {fqn}")

orders = spark.table(SILVER_FQN)
customers = spark.table(DIM_CUSTOMER_FQN).filter(F.col("is_current") == 1)

fact = (
    orders.alias("o")
    .join(customers.alias("c"), F.col("o.customer_id") == F.col("c.customer_id"), "left")
    .select(
        F.col("o.order_id").alias("order_bk"),
        F.col("c.customer_sk"),
        F.date_format(F.col("o.order_date"), "yyyyMMdd").cast("int").alias("order_date_id"),
        F.col("o.amount"),
        F.col("o.currency"),
        F.col("o.status"),
        F.lit(PIPELINE_NAME).alias("_pipeline_name"),
        F.current_timestamp().alias("_load_timestamp"),
    )
)

(
    fact.write.format("delta")
    .mode("overwrite")
    .option("overwriteSchema", "true")
    .saveAsTable(TARGET_FQN)
)

print(f"Wrote {fact.count()} rows to {TARGET_FQN}")
