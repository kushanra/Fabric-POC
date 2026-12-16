# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "25a20ada-76a0-48b2-b8e9-846c4c3ea846",
# META       "default_lakehouse_name": "Base",
# META       "default_lakehouse_workspace_id": "f9a9b41c-5aa7-4f83-bc84-9b1ea1913f5c",
# META       "known_lakehouses": [
# META         {
# META           "id": "25a20ada-76a0-48b2-b8e9-846c4c3ea846"
# META         },
# META         {
# META           "id": "bcb70eb4-6367-4033-8ccb-52d7544a00d9"
# META         }
# META       ]
# META     }
# META   }
# META }



# CELL ********************

# Cell 1 — Config + imports
from pyspark.sql import functions as F
from pyspark.sql.types import DoubleType, TimestampType
from pyspark.sql.utils import AnalysisException

LANDING_LAKEHOUSE = "Landing"
BASE_LAKEHOUSE = "Base"

BRONZE_SCHEMA = "bronze"
BRONZE_TABLE = "sample_orders"
TARGET_SCHEMA = "silver"
TARGET_TABLE = "sample_orders"
PIPELINE_NAME = "nb_poc_silver_sample"
SOURCE_SYSTEM = "sample"

FULL_REFRESH = True

spark.conf.set("spark.databricks.delta.optimizeWrite.enabled", "true")
spark.conf.set("spark.databricks.delta.autoCompact.enabled", "true")
spark.conf.set("spark.databricks.delta.schema.autoMerge.enabled", "true")

BRONZE_FQN = f"`{LANDING_LAKEHOUSE}`.`{BRONZE_SCHEMA}`.`{BRONZE_TABLE}`"
TARGET_SCHEMA_FQN = f"`{BASE_LAKEHOUSE}`.`{TARGET_SCHEMA}`"
TARGET_FQN = f"{TARGET_SCHEMA_FQN}.`{TARGET_TABLE}`"


def _table_exists(table_fqn: str) -> bool:
    try:
        spark.sql(f"DESCRIBE TABLE {table_fqn}")
        return True
    except AnalysisException:
        return False

# CELL ********************

# Cell 2 — Read bronze and standardize types
if not _table_exists(BRONZE_FQN):
    raise RuntimeError(f"Bronze table missing: {BRONZE_FQN}. Run nb_poc_bronze_sample first.")

bronze = spark.table(BRONZE_FQN)

# Drop bronze-only ingest metadata; silver owns its own audit columns.
BRONZE_META_DROP = {"_ingestion_time", "_batch_id", "_company", "_source_system", "_pipeline_name", "_load_timestamp"}
keep_cols = [c for c in bronze.columns if c not in BRONZE_META_DROP]
df = bronze.select(*keep_cols)

df = (
    df.withColumn("order_date", F.to_date(F.col("order_date")))
    .withColumn("amount", F.col("amount").cast(DoubleType()))
    .withColumn("currency", F.upper(F.trim(F.col("currency"))))
    .withColumn("status", F.lower(F.trim(F.col("status"))))
    .withColumn("_pipeline_name", F.lit(PIPELINE_NAME))
    .withColumn("_load_timestamp", F.current_timestamp().cast(TimestampType()))
    .withColumn("_source_system", F.lit(SOURCE_SYSTEM))
)

# Deduplicate on business key (latest bronze row wins for sample).
df = df.dropDuplicates(["order_id"])

# CELL ********************

# Cell 3 — Write silver
spark.sql(f"CREATE SCHEMA IF NOT EXISTS {TARGET_SCHEMA_FQN}")

if FULL_REFRESH or not _table_exists(TARGET_FQN):
    (
        df.write.format("delta")
        .mode("overwrite")
        .option("overwriteSchema", "true")
        .saveAsTable(TARGET_FQN)
    )
    print(f"Overwrite {TARGET_FQN}: {df.count()} rows")
else:
    # Production pattern: MERGE on business key. Sample keeps overwrite for simplicity.
    (
        df.write.format("delta")
        .mode("overwrite")
        .option("overwriteSchema", "true")
        .saveAsTable(TARGET_FQN)
    )
    print(f"Wrote {TARGET_FQN}: {df.count()} rows")
