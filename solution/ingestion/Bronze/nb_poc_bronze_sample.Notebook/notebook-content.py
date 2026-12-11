# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "8786ffe7-503f-4282-8685-df375abc2985",
# META       "default_lakehouse_name": "Landing",
# META       "default_lakehouse_workspace_id": "259db391-ecbd-425e-bc19-93404ad77153",
# META       "known_lakehouses": [
# META         {
# META           "id": "8786ffe7-503f-4282-8685-df375abc2985"
# META         }
# META       ]
# META     }
# META   }
# META }

# CELL ********************

# Cell 1 — Config
from pyspark.sql import functions as F
from pyspark.sql.types import (
    DoubleType,
    IntegerType,
    StringType,
    StructField,
    StructType,
    TimestampType,
)

LANDING_LAKEHOUSE = "Landing"
BRONZE_SCHEMA = "bronze"
BRONZE_TABLE = "sample_orders"
PIPELINE_NAME = "nb_poc_bronze_sample"
SOURCE_SYSTEM = "sample"
# DEMO-1 feature-branch check. Sample rows and the bronze overwrite are unchanged.
print(f"Starting {PIPELINE_NAME} ({SOURCE_SYSTEM})")

spark.conf.set("spark.databricks.delta.optimizeWrite.enabled", "true")
spark.conf.set("spark.databricks.delta.autoCompact.enabled", "true")

# Landing must be this notebook's default lakehouse. spark_catalog accepts only the schema name.
BRONZE_FQN = f"`{BRONZE_SCHEMA}`.`{BRONZE_TABLE}`"

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# CELL ********************

# Cell 2 — Create sample source rows (replace with real ingest: SFTP, ODBC, API, etc.)
schema = StructType(
    [
        StructField("order_id", StringType(), False),
        StructField("customer_id", StringType(), False),
        StructField("order_date", StringType(), True),
        StructField("amount", StringType(), True),
        StructField("currency", StringType(), True),
        StructField("status", StringType(), True),
    ]
)

rows = [
    ("ORD-1001", "CUST-01", "2026-01-15", "120.50", "USD", "completed"),
    ("ORD-1002", "CUST-02", "2026-01-16", "89.00", "USD", "completed"),
    ("ORD-1003", "CUST-01", "2026-01-17", "45.25", "EUR", "pending"),
    ("ORD-1004", "CUST-03", "2026-01-18", "200.00", "USD", "completed"),
    ("ORD-1005", "CUST-02", "2026-01-19", "15.75", "USD", "cancelled"),
]

df = spark.createDataFrame(rows, schema=schema)

df = (
    df.withColumn("_pipeline_name", F.lit(PIPELINE_NAME))
    .withColumn("_load_timestamp", F.current_timestamp())
    .withColumn("_source_system", F.lit(SOURCE_SYSTEM))
    .withColumn("_ingestion_time", F.current_timestamp())
)

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# CELL ********************

# Cell 3 — Write bronze (overwrite for sample; use MERGE/append for production sources)
spark.sql(f"CREATE SCHEMA IF NOT EXISTS `{BRONZE_SCHEMA}`")

(
    df.write.format("delta")
    .mode("overwrite")
    .option("overwriteSchema", "true")
    .saveAsTable(BRONZE_FQN)
)

print(f"Wrote {df.count()} rows to {BRONZE_FQN}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
