"""The bronze, silver and gold layers, stored in one DuckDB file.

Every step can be run twice, or stopped halfway, without losing or repeating a row.
"""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb
import pandas as pd

from .client import no_events
from .sources import Position, Source

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS bronze;
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS gold;
CREATE SCHEMA IF NOT EXISTS ops;

-- The payload stays as the text we received. If the source adds or breaks a field,
-- loading still works and the evidence is kept.
CREATE TABLE IF NOT EXISTS bronze.records (
    record_id BIGINT PRIMARY KEY, payload VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS silver.demand (
    series_id VARCHAR, month DATE, region VARCHAR NOT NULL, category VARCHAR NOT NULL,
    amount DOUBLE NOT NULL, record_id BIGINT NOT NULL, PRIMARY KEY (series_id, month)
);
CREATE TABLE IF NOT EXISTS silver.quarantine (
    record_id BIGINT PRIMARY KEY, reason VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS ops.watermarks (layer VARCHAR PRIMARY KEY, record_id BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS ops.pages (
    last_record_id BIGINT PRIMARY KEY, rows INTEGER, retries INTEGER, seconds DOUBLE
);
CREATE TABLE IF NOT EXISTS ops.notes (name VARCHAR PRIMARY KEY, content VARCHAR NOT NULL);
"""

# First matching rule wins, so each rejected row has exactly one reason.
PARSE_AND_CHECK = """
CREATE OR REPLACE TEMP TABLE incoming AS
WITH parsed AS (
    SELECT record_id,
           payload ->> '$.series_id' AS series_id,
           payload ->> '$.region' AS region,
           payload ->> '$.category' AS category,
           TRY_CAST(payload ->> '$.month' AS DATE) AS month,
           TRY_CAST(payload ->> '$.amount' AS DOUBLE) AS amount
    FROM bronze.records WHERE record_id > ?
)
SELECT *, CASE
    WHEN series_id IS NULL OR region IS NULL OR category IS NULL THEN 'missing group name'
    WHEN month IS NULL OR day(month) <> 1 THEN 'invalid month'
    WHEN amount IS NULL THEN 'amount is not a number'
    WHEN NOT isfinite(amount) OR amount < 0 THEN 'amount below zero'
END AS reason
FROM parsed
"""

# Each query counts rows that break a promise. All must return 0.
GOLD_CHECKS = {
    "fact rows match silver": """
        SELECT abs((SELECT count(*) FROM gold.fact_demand)
                 - (SELECT count(*) FROM silver.demand))""",
    "every fact has its series and month": """
        SELECT count(*) FROM gold.fact_demand f
        LEFT JOIN gold.dim_series s USING (series_key)
        LEFT JOIN gold.dim_month m USING (month_key)
        WHERE s.series_key IS NULL OR m.month_key IS NULL""",
    "no market has two values for one month": """
        SELECT count(*) - count(DISTINCT (series_key, month_key)) FROM gold.fact_demand""",
    "every bronze row is accounted for": """
        SELECT count(*) FROM bronze.records b
        WHERE b.record_id > (SELECT record_id FROM ops.watermarks WHERE layer = 'silver')""",
}


class DataCheckFailed(RuntimeError):
    """The data is wrong. Retrying cannot fix it, so a person has to look."""


class Lakehouse:
    def __init__(self, path: Path | str = ":memory:", notify: Callable[..., None] = no_events):
        self.db = duckdb.connect(str(path))
        self.notify = notify
        self.db.execute(SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def scalar(self, sql: str, params: list | None = None) -> int:
        row = self.db.execute(sql, params or []).fetchone()
        return row[0] if row else 0

    def watermark(self, layer: str) -> int:
        """Id of the last record this layer finished with."""
        return self.scalar("SELECT record_id FROM ops.watermarks WHERE layer = ?", [layer])

    def _set_watermark(self, layer: str, record_id: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO ops.watermarks VALUES (?, ?)", [layer, record_id])

    def position(self) -> Position:
        month = self.db.execute("SELECT max(month) FROM silver.demand").fetchone()
        return Position(self.watermark("bronze"), month[0] if month else None)

    def load_bronze(self, source: Source) -> dict:
        """Save each page and the watermark together.

        If the run dies on page 40, pages 1 to 39 are safe and the next run asks for page 40.
        """
        rows = retries = pages = 0
        for page in source.pages(self.position()):
            ids = [r["record_id"] for r in page.records]
            frame = pd.DataFrame(
                {"record_id": ids, "payload": [json.dumps(r) for r in page.records]}
            )
            with self.transaction():
                self.db.register("page", frame)
                self.db.execute("INSERT INTO bronze.records SELECT * FROM page")
                self.db.unregister("page")
                self.db.execute(
                    "INSERT INTO ops.pages VALUES (?, ?, ?, ?)",
                    [ids[-1], len(ids), page.retries, page.seconds],
                )
                self._set_watermark("bronze", ids[-1])
            rows, retries, pages = rows + len(ids), retries + page.retries, pages + 1
            self.notify("page", number=pages, rows=len(ids), total=rows)
        return {"rows_in": rows, "rows_out": rows, "pages": pages, "retries": retries}

    def build_silver(self) -> dict:
        """Parse new rows, set bad ones aside, and keep the latest value for each month."""
        with self.transaction():
            self.db.execute(PARSE_AND_CHECK, [self.watermark("silver")])
            received = self.scalar("SELECT count(*) FROM incoming")
            rejected = self.scalar("SELECT count(*) FROM incoming WHERE reason IS NOT NULL")
            before = self.scalar("SELECT count(*) FROM silver.demand")
            self.db.execute(
                "INSERT INTO silver.quarantine "
                "SELECT record_id, reason FROM incoming WHERE reason IS NOT NULL"
            )
            # A corrected figure has a higher record_id, so it replaces the earlier one.
            self.db.execute("""
                INSERT INTO silver.demand
                SELECT series_id, month, region, category, amount, record_id
                FROM incoming WHERE reason IS NULL
                QUALIFY row_number() OVER (
                    PARTITION BY series_id, month ORDER BY record_id DESC) = 1
                ON CONFLICT (series_id, month) DO UPDATE SET
                    region = excluded.region, category = excluded.category,
                    amount = excluded.amount, record_id = excluded.record_id
                WHERE excluded.record_id > silver.demand.record_id""")
            if received:
                self._set_watermark("silver", self.scalar("SELECT max(record_id) FROM incoming"))
            total = self.scalar("SELECT count(*) FROM silver.demand")
            reasons = self.db.execute(
                "SELECT reason, count(*) FROM incoming WHERE reason IS NOT NULL GROUP BY 1"
            ).fetchall()
        for reason, count in sorted(reasons):
            self.notify("quarantine", reason=reason, rows=count)
        added = total - before
        return {
            "rows_in": received,
            "rows_out": total,
            "added": added,
            "corrections": received - rejected - added,
            "quarantined": rejected,
        }

    def build_gold(self) -> dict:
        """Rebuild the star schema, then prove it is right before anyone can read it."""
        with self.transaction():
            # Text is stored once per series. The fact table holds small whole-number keys.
            self.db.execute("""
                CREATE OR REPLACE TABLE gold.dim_series AS
                SELECT row_number() OVER (ORDER BY series_id)::SMALLINT AS series_key,
                       series_id, any_value(region) AS region, any_value(category) AS category
                FROM silver.demand GROUP BY series_id""")
            self.db.execute("""
                CREATE OR REPLACE TABLE gold.dim_month AS
                SELECT DISTINCT (year(month) * 100 + month(month))::INTEGER AS month_key,
                       month, year(month) AS year, quarter(month) AS quarter
                FROM silver.demand ORDER BY month_key""")
            self.db.execute("""
                CREATE OR REPLACE TABLE gold.fact_demand AS
                SELECT s.series_key, m.month_key, t.amount
                FROM silver.demand t JOIN gold.dim_series s USING (series_id)
                JOIN gold.dim_month m USING (month) ORDER BY 1, 2""")
            for name, sql in GOLD_CHECKS.items():
                if bad := self.scalar(sql):
                    raise DataCheckFailed(f"{name}: {bad} problem(s)")
                self.notify("check", name=name)
            facts = self.scalar("SELECT count(*) FROM gold.fact_demand")
            series = self.scalar("SELECT count(*) FROM gold.dim_series")
        return {"rows_in": facts, "rows_out": facts, "series": series, "checks": len(GOLD_CHECKS)}

    def history(self) -> pd.DataFrame:
        """One row per month, one column per series."""
        long = self.db.execute("""
            SELECT m.month, s.series_id, f.amount FROM gold.fact_demand f
            JOIN gold.dim_series s USING (series_key) JOIN gold.dim_month m USING (month_key)
        """).df()
        return long.pivot(index="month", columns="series_id", values="amount").asfreq("MS")

    def series(self) -> pd.DataFrame:
        sql = "SELECT series_id, region, category FROM gold.dim_series ORDER BY series_id"
        return self.db.execute(sql).df().set_index("series_id")

    def outlook(self) -> pd.DataFrame:
        """Each market's next 12 months against its last 12, largest change in money first."""
        return self.db.execute("""
            WITH recent AS (
                SELECT series_key, sum(amount) AS last_12 FROM (
                    SELECT *, row_number() OVER (
                        PARTITION BY series_key ORDER BY month_key DESC) AS age
                    FROM gold.fact_demand) WHERE age <= 12 GROUP BY 1
            ), ahead AS (
                SELECT series_id, sum(forecast) AS next_12 FROM gold.forecast GROUP BY 1
            )
            SELECT series_id, region, category, round(last_12, 1) AS last_12,
                   round(next_12, 1) AS next_12, round(next_12 - last_12, 1) AS change,
                   round(100 * (next_12 / nullif(last_12, 0) - 1), 1) AS change_pct
            FROM ahead JOIN gold.dim_series USING (series_id) JOIN recent USING (series_key)
            ORDER BY abs(change) DESC""").df()

    def known_totals(self) -> dict[tuple[str, str], float]:
        rows = self.db.execute(
            "SELECT series_id, strftime(month, '%Y-%m-%d'), round(amount, 6) FROM silver.demand"
        ).fetchall()
        return {(series, month): amount for series, month, amount in rows}

    def rejected_origins(self) -> frozenset[str]:
        rows = self.db.execute("""
            SELECT payload ->> '$.origin' FROM bronze.records
            JOIN silver.quarantine USING (record_id)""").fetchall()
        return frozenset(origin for (origin,) in rows if origin)

    def note(self, name: str, content: object = None) -> object:
        """Save a small JSON value next to the data it describes, or read it back."""
        if content is not None:
            self.db.execute("INSERT OR REPLACE INTO ops.notes VALUES (?, ?)",
                            [name, json.dumps(content)])  # fmt: skip
            return content
        row = self.db.execute("SELECT content FROM ops.notes WHERE name = ?", [name]).fetchone()
        return json.loads(row[0]) if row else None

    def save_forecast(self, forecast: pd.DataFrame) -> None:
        self.db.register("new_forecast", forecast)
        self.db.execute("CREATE OR REPLACE TABLE gold.forecast AS SELECT * FROM new_forecast")
        self.db.unregister("new_forecast")
