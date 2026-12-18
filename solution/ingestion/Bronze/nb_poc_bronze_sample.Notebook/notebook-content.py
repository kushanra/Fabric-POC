# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "4fee7738-39d0-4eab-af3f-1e036dbf2d4f",
# META       "default_lakehouse_name": "Landing",
# META       "default_lakehouse_workspace_id": "831fee68-6dfb-4d68-8f17-b192bde14000",
# META       "known_lakehouses": [
# META         {
# META           "id": "4fee7738-39d0-4eab-af3f-1e036dbf2d4f"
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

# Landing is the default lakehouse. Fabric Spark does not allow CREATE SCHEMA.
BRONZE_TABLE_PATH = f"Tables/{BRONZE_TABLE}"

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
(
    df.write.format("delta")
    .mode("overwrite")
    .option("overwriteSchema", "true")
    .save(BRONZE_TABLE_PATH)
)

print(f"Wrote {df.count()} rows to {LANDING_LAKEHOUSE}/{BRONZE_TABLE_PATH}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
