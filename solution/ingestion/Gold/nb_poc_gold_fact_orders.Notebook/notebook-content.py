# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "50adf237-70a6-4a5c-863b-92e5dfc1967c",
# META       "default_lakehouse_name": "Curated",
# META       "default_lakehouse_workspace_id": "f9a9b41c-5aa7-4f83-bc84-9b1ea1913f5c",
# META       "known_lakehouses": [
# META         {
# META           "id": "50adf237-70a6-4a5c-863b-92e5dfc1967c"
# META         },
# META         {
# META           "id": "25a20ada-76a0-48b2-b8e9-846c4c3ea846"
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
