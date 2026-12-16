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
TARGET_FQN = f"`{CURATED_LAKEHOUSE}`.`dbo`.`dim_customer`"
PIPELINE_NAME = "nb_poc_gold_dim_customer"

spark.conf.set("spark.databricks.delta.optimizeWrite.enabled", "true")


def _table_exists(table_fqn: str) -> bool:
    try:
        spark.sql(f"DESCRIBE TABLE {table_fqn}")
        return True
    except AnalysisException:
        return False

# CELL ********************

if not _table_exists(SILVER_FQN):
    raise RuntimeError(f"Silver table missing: {SILVER_FQN}. Run nb_poc_silver_sample first.")

src = spark.table(SILVER_FQN).select("customer_id").dropDuplicates(["customer_id"])

dim = (
    src.withColumn("customer_sk", F.sha2(F.col("customer_id"), 256))
    .withColumn("customer_bk", F.col("customer_id"))
    .withColumn("is_current", F.lit(1))
    .withColumn("_pipeline_name", F.lit(PIPELINE_NAME))
    .withColumn("_load_timestamp", F.current_timestamp())
    .select("customer_sk", "customer_bk", "customer_id", "is_current", "_pipeline_name", "_load_timestamp")
)

(
    dim.write.format("delta")
    .mode("overwrite")
    .option("overwriteSchema", "true")
    .saveAsTable(TARGET_FQN)
)

print(f"Wrote {dim.count()} rows to {TARGET_FQN}")
