"""
SCD Type 2 utilities for POC Gold dimension pipelines (pure PySpark).

Git source of truth for editing. Copy changes to:
  solution/ingestion/poc-prepare-env.Environment/Libraries/CustomLibraries/scd2_utils.py
then sync Git and publish poc-prepare-env.

Column convention:
  effective_from   (timestamp)
  effective_to     (timestamp, NULL = currently open)
  is_current       (int: 0 or 1)
  record_version   (int, monotonic per business key)
"""

from __future__ import annotations

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import IntegerType, TimestampType
from pyspark.sql.window import Window

SCD2_METADATA_COLUMNS = (
    "effective_from",
    "effective_to",
    "is_current",
    "record_version",
)

_OPEN_END_TS = "9999-12-31"


def generate_surrogate_key(df, sk_column, business_key_cols, version_col=None):
    """Return *df* with *sk_column* populated via SHA-256 over business key parts."""
    key_parts = [F.col(c).cast("string") for c in business_key_cols]
    if version_col is not None:
        key_parts.append(F.col(version_col).cast("string"))
    return df.withColumn(
        sk_column,
        F.sha2(F.concat_ws("||", *key_parts), 256),
    )


def _now_column(now):
    if isinstance(now, str):
        return F.to_timestamp(F.lit(now))
    return F.lit(now).cast(TimestampType())


def _is_empty_dataframe(df):
    if df is None:
        return True
    if len(df.columns) == 0:
        return True
    return df.limit(1).count() == 0


def _has_scd2_metadata(df):
    return all(col in df.columns for col in SCD2_METADATA_COLUMNS)


def _source_data_columns(df_source):
    return [c for c in df_source.columns if c not in SCD2_METADATA_COLUMNS]


def _scd2_changed_expr(scd2_columns):
    if not scd2_columns:
        return F.lit(False)
    expr = None
    for col in scd2_columns:
        changed = ~F.col("s.{0}".format(col)).eqNullSafe(F.col("t.{0}".format(col)))
        expr = changed if expr is None else (expr | changed)
    return expr


def _scd1_changed_expr(scd1_columns):
    if not scd1_columns:
        return F.lit(False)
    expr = None
    for col in scd1_columns:
        changed = ~F.col("s.{0}".format(col)).eqNullSafe(F.col("t.{0}".format(col)))
        expr = changed if expr is None else (expr | changed)
    return expr


def _select_source_data(prefix, data_columns):
    return [F.col("{0}.{1}".format(prefix, col)).alias(col) for col in data_columns]


def _select_target_data(prefix, data_columns):
    return [F.col("{0}.{1}".format(prefix, col)).alias(col) for col in data_columns]


def _with_scd2_metadata(
    data_columns,
    prefix,
    effective_from,
    effective_to,
    is_current,
    record_version,
):
    cols = _select_target_data(prefix, data_columns) if prefix == "t" else _select_source_data(prefix, data_columns)
    cols.extend(
        [
            effective_from.alias("effective_from"),
            effective_to.alias("effective_to"),
            is_current.alias("is_current"),
            record_version.alias("record_version"),
        ]
    )
    return cols


def _initial_scd2_load(df_source, sk_column, bk_column, now):
    now_col = _now_column(now)
    out = df_source
    if sk_column not in out.columns and bk_column in out.columns:
        out = generate_surrogate_key(out, sk_column, [bk_column])
    return (
        out.withColumn("effective_from", now_col)
        .withColumn("effective_to", F.lit(None).cast(TimestampType()))
        .withColumn("is_current", F.lit(1).cast(IntegerType()))
        .withColumn("record_version", F.lit(1).cast(IntegerType()))
    )


def _backfill_target_metadata(df_target, now):
    """Treat a legacy Type-1 table as a single open SCD2 version per business key."""
    now_col = _now_column(now)
    effective_from = (
        F.col("effective_from")
        if "effective_from" in df_target.columns
        else F.to_timestamp(F.lit("1900-01-01"))
    )
    effective_to = (
        F.col("effective_to")
        if "effective_to" in df_target.columns
        else F.lit(None).cast(TimestampType())
    )
    is_current = (
        F.col("is_current").cast(IntegerType())
        if "is_current" in df_target.columns
        else F.lit(1).cast(IntegerType())
    )
    record_version = (
        F.col("record_version").cast(IntegerType())
        if "record_version" in df_target.columns
        else F.lit(1).cast(IntegerType())
    )
    return (
        df_target.withColumn("effective_from", effective_from)
        .withColumn("effective_to", effective_to)
        .withColumn("is_current", is_current)
        .withColumn("record_version", record_version)
    )


def apply_scd2_merge(
    df_source,
    df_target,
    sk_column,
    bk_column,
    scd2_columns,
    scd1_columns,
    now,
):
    """
    Merge a current-state source snapshot into an SCD2 Gold dimension.

    - New business key: insert version 1 (is_current=1).
    - SCD2 attribute change: close current row, insert version+1.
    - SCD1-only change: update current row in place.
    - No change: pass through.
    - Keys missing from source: keep last known row (never auto-expire).
    """
    scd2_columns = list(scd2_columns or [])
    scd1_columns = list(scd1_columns or [])
    scd1_only_columns = [c for c in scd1_columns if c not in scd2_columns]
    data_columns = _source_data_columns(df_source)

    if _is_empty_dataframe(df_target):
        return _initial_scd2_load(df_source, sk_column, bk_column, now)

    target = _backfill_target_metadata(df_target, now)
    now_col = _now_column(now)

    target_historical = target.filter(F.col("is_current") == 0)
    target_current = target.filter(F.col("is_current") == 1)

    joined = df_source.alias("s").join(
        target_current.alias("t"),
        F.col("s.{0}".format(bk_column)).eqNullSafe(F.col("t.{0}".format(bk_column))),
        "full_outer",
    )

    is_new = F.col("t.{0}".format(bk_column)).isNull()
    is_absent = F.col("s.{0}".format(bk_column)).isNull()
    is_matched = (~is_new) & (~is_absent)
    scd2_changed = _scd2_changed_expr(scd2_columns)
    scd1_changed = _scd1_changed_expr(scd1_only_columns)

    rows_absent = joined.filter(is_absent).select(
        *_with_scd2_metadata(
            data_columns,
            "t",
            F.col("t.effective_from"),
            F.col("t.effective_to"),
            F.col("t.is_current"),
            F.col("t.record_version"),
        )
    )

    rows_new = joined.filter(is_new).select(
        *_with_scd2_metadata(
            data_columns,
            "s",
            now_col,
            F.lit(None).cast(TimestampType()),
            F.lit(1).cast(IntegerType()),
            F.lit(1).cast(IntegerType()),
        )
    )

    rows_unchanged = joined.filter(is_matched & (~scd2_changed) & (~scd1_changed)).select(
        *_with_scd2_metadata(
            data_columns,
            "t",
            F.col("t.effective_from"),
            F.col("t.effective_to"),
            F.col("t.is_current"),
            F.col("t.record_version"),
        )
    )

    scd1_updates = joined.filter(is_matched & (~scd2_changed) & scd1_changed)
    scd1_data = []
    for col in data_columns:
        if col in scd1_only_columns:
            scd1_data.append(F.col("s.{0}".format(col)).alias(col))
        else:
            scd1_data.append(F.col("t.{0}".format(col)).alias(col))
    rows_scd1 = scd1_updates.select(
        *scd1_data,
        F.col("t.effective_from").alias("effective_from"),
        F.col("t.effective_to").alias("effective_to"),
        F.col("t.is_current").alias("is_current"),
        F.col("t.record_version").alias("record_version"),
    )

    scd2_changes = joined.filter(is_matched & scd2_changed)
    rows_closed = scd2_changes.select(
        *_with_scd2_metadata(
            data_columns,
            "t",
            F.col("t.effective_from"),
            now_col,
            F.lit(0).cast(IntegerType()),
            F.col("t.record_version"),
        )
    )
    rows_versioned = scd2_changes.select(
        *_with_scd2_metadata(
            data_columns,
            "s",
            now_col,
            F.lit(None).cast(TimestampType()),
            F.lit(1).cast(IntegerType()),
            (F.col("t.record_version") + F.lit(1)).cast(IntegerType()),
        )
    )

    output_columns = data_columns + list(SCD2_METADATA_COLUMNS)
    historical = target_historical.select(
        *[F.col(c) for c in output_columns if c in target_historical.columns]
    )

    result = (
        historical.unionByName(rows_absent, allowMissingColumns=True)
        .unionByName(rows_new, allowMissingColumns=True)
        .unionByName(rows_unchanged, allowMissingColumns=True)
        .unionByName(rows_scd1, allowMissingColumns=True)
        .unionByName(rows_closed, allowMissingColumns=True)
        .unionByName(rows_versioned, allowMissingColumns=True)
    )

    # Preserve surrogate key across versions when source omitted it on a new version row.
    if sk_column in target.columns:
        sk_by_bk = (
            target.groupBy(bk_column)
            .agg(F.first(F.col(sk_column), ignorenulls=True).alias("_stable_sk"))
        )
        result = (
            result.join(sk_by_bk, on=bk_column, how="left")
            .withColumn(
                sk_column,
                F.coalesce(F.col(sk_column), F.col("_stable_sk")),
            )
            .drop("_stable_sk")
        )

    return result


def apply_scd2_from_log(df_events, bk_column, value_columns, event_time_column):
    """
    Build SCD2 versions from an event/history log (one row per change event).

    effective_from = event timestamp
    effective_to   = LEAD(event timestamp) per business key
    is_current     = 1 when effective_to IS NULL
    record_version = row_number ordered by event time per key
    """
    value_columns = list(value_columns or [])
    window = Window.partitionBy(bk_column).orderBy(F.col(event_time_column))

    base_cols = [bk_column, event_time_column] + [c for c in value_columns if c != event_time_column]
    base = df_events.select(*[F.col(c) for c in base_cols if c in df_events.columns])

    return (
        base.withColumn("effective_from", F.col(event_time_column).cast(TimestampType()))
        .withColumn("effective_to", F.lead(F.col(event_time_column).cast(TimestampType())).over(window))
        .withColumn(
            "is_current",
            F.when(F.col("effective_to").isNull(), F.lit(1)).otherwise(F.lit(0)).cast(IntegerType()),
        )
        .withColumn("record_version", F.row_number().over(window).cast(IntegerType()))
    )


def point_in_time_join(df_fact, df_dim, fact_date_col, fact_key_col, dim_key_col):
    """
    Point-in-time join with inclusive start, exclusive end:
      fact_date >= effective_from AND fact_date < coalesce(effective_to, '9999-12-31')
    """
    dim = df_dim.alias("dim")
    fact = df_fact.alias("fact")
    open_end = F.coalesce(F.col("dim.effective_to"), F.lit(_OPEN_END_TS).cast(TimestampType()))
    return fact.join(
        dim,
        (F.col("fact.{0}".format(fact_key_col)) == F.col("dim.{0}".format(dim_key_col)))
        & (F.col("fact.{0}".format(fact_date_col)) >= F.col("dim.effective_from"))
        & (F.col("fact.{0}".format(fact_date_col)) < open_end),
        "left",
    )
