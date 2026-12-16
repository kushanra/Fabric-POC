# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "f5f0c545-a684-49b4-b29f-3733d5dcff3a",
# META       "default_lakehouse_name": "Curated",
# META       "default_lakehouse_workspace_id": "aaa91756-43bf-4259-88e3-b68c91b8ff8e",
# META       "known_lakehouses": [
# META         {
# META           "id": "f5f0c545-a684-49b4-b29f-3733d5dcff3a"
# META         },
# META         {
# META           "id": "ccd5f932-cade-42a0-b6a9-e27f1a9667d4"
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
