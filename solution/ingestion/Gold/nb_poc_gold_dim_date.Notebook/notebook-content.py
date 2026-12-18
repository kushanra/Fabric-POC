# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "43775dfc-5589-441d-b6d4-4395cc9e5efc",
# META       "default_lakehouse_name": "Curated",
# META       "default_lakehouse_workspace_id": "e47fe29c-593b-458c-97e1-b2c86700fa62",
# META       "known_lakehouses": [
# META         {
# META           "id": "43775dfc-5589-441d-b6d4-4395cc9e5efc"
# META         }
# META       ]
# META     }
# META   }
# META }

# CELL ********************

from pyspark.sql import functions as F

CURATED_LAKEHOUSE = "Curated"
TARGET_TABLE = "dim_date"
PIPELINE_NAME = "nb_poc_gold_dim_date"

START_DATE = "2025-01-01"
END_DATE = "2027-12-31"

spark.conf.set("spark.databricks.delta.optimizeWrite.enabled", "true")
TARGET_FQN = f"`{CURATED_LAKEHOUSE}`.`dbo`.`{TARGET_TABLE}`"

# CELL ********************

days = spark.sql(
    f"""
    SELECT sequence(to_date('{START_DATE}'), to_date('{END_DATE}'), interval 1 day) AS date_seq
    """
).select(F.explode("date_seq").alias("date_key"))

dim = (
    days.withColumn("date_id", F.date_format("date_key", "yyyyMMdd").cast("int"))
    .withColumn("year", F.year("date_key"))
    .withColumn("month", F.month("date_key"))
    .withColumn("day", F.dayofmonth("date_key"))
    .withColumn("quarter", F.quarter("date_key"))
    .withColumn("day_of_week", F.dayofweek("date_key"))
    .withColumn("month_name", F.date_format("date_key", "MMMM"))
    .withColumn("_pipeline_name", F.lit(PIPELINE_NAME))
    .withColumn("_load_timestamp", F.current_timestamp())
)

(
    dim.write.format("delta")
    .mode("overwrite")
    .option("overwriteSchema", "true")
    .saveAsTable(TARGET_FQN)
)

print(f"Wrote {dim.count()} rows to {TARGET_FQN}")
