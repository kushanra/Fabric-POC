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
