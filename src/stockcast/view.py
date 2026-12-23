"""Everything the page needs to show one dataset."""

import json
from dataclasses import asdict

from .datasets import Dataset
from .lakehouse import Lakehouse

YEARS_SHOWN = 12


def rows(lake: Lakehouse, sql: str, values: list | None = None) -> list[dict]:
    frame = lake.db.execute(sql, values or []).df()
    return json.loads(frame.to_json(orient="records", date_format="iso"))


def follow_one_value(lake: Lakehouse) -> dict:
    """Trace one figure through every layer. A corrected one tells the best story."""
    found = lake.db.execute("""
        SELECT payload ->> '$.series_id' AS series_id, payload ->> '$.month' AS month
        FROM bronze.records
        WHERE record_id NOT IN (SELECT record_id FROM silver.quarantine)
          AND payload ->> '$.series_id' IN (SELECT series_id FROM gold.forecast)
        GROUP BY ALL ORDER BY count(*) DESC, month DESC, series_id LIMIT 1""").fetchone()
    if not found:
        return {}
    key = list(found)
    where = "WHERE series_id = ? AND month = CAST(? AS DATE)"
    return {
        "series_id": key[0],
        "bronze": rows(lake, """
            SELECT record_id, payload ->> '$.month' AS month, payload ->> '$.amount' AS amount
            FROM bronze.records WHERE payload ->> '$.series_id' = ?
            AND payload ->> '$.month' = ? ORDER BY record_id""", key),
        "silver": rows(lake, f"""
            SELECT region, category, strftime(month, '%Y-%m') AS month, amount, record_id
            FROM silver.demand {where}""", key),
        "gold": rows(lake, f"""
            SELECT series_key, month_key, amount FROM gold.fact_demand
            JOIN gold.dim_series USING (series_key) JOIN gold.dim_month USING (month_key)
            {where}""", key),
        "forecast": rows(lake, """
            SELECT strftime(month, '%Y-%m') AS month, round(forecast, 1) AS forecast,
                   round(low, 1) AS low, round(high, 1) AS high FROM gold.forecast
            WHERE series_id = ? ORDER BY month LIMIT 3""", key[:1]),
    }  # fmt: skip


def build(lake: Lakehouse, dataset: Dataset) -> dict | None:
    """Returns None when the dataset has never finished a run."""
    ready = lake.scalar(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'gold' AND table_name = 'forecast'"
    )
    if not ready:
        return None
    history = lake.history().iloc[-12 * YEARS_SHOWN :]
    names = lake.series()
    future = lake.db.execute("SELECT * FROM gold.forecast ORDER BY series_id, month").df()
    series = [
        {
            "id": series_id,
            "region": names.at[series_id, "region"],
            "category": names.at[series_id, "category"],
            "history": [None if v != v else round(v, 1) for v in history[series_id]],
            **{c: [round(v, 1) for v in group[c]] for c in ("forecast", "low", "high")},
        }
        for series_id, group in future.groupby("series_id")
    ]
    return {
        "dataset": asdict(dataset),
        "first_month": history.index[0].strftime("%Y-%m"),
        "log": lake.note("last_run"),
        "events": lake.note("events") or [],
        "totals": {
            **{
                name: lake.scalar(f"SELECT count(*) FROM {table}")
                for name, table in (
                    ("bronze", "bronze.records"), ("silver", "silver.demand"),
                    ("quarantine", "silver.quarantine"), ("gold", "gold.fact_demand"),
                    ("forecast", "gold.forecast"), ("pages", "ops.pages"),
                )
            },
            "retries": lake.scalar("SELECT coalesce(sum(retries), 0)::BIGINT FROM ops.pages"),
        },
        "rejected": rows(lake, """
            SELECT q.reason, payload ->> '$.origin' AS origin, payload ->> '$.month' AS month,
                   payload ->> '$.amount' AS amount
            FROM silver.quarantine q JOIN bronze.records USING (record_id)
            ORDER BY record_id DESC LIMIT 50"""),
        "reasons": rows(lake, """
            SELECT reason, count(*) AS rows FROM silver.quarantine GROUP BY 1 ORDER BY 2 DESC"""),
        "outlook": json.loads(lake.outlook().to_json(orient="records")),
        "story": follow_one_value(lake),
        "metrics": lake.note("metrics")["metrics"],
        "series": series,
    }  # fmt: skip
