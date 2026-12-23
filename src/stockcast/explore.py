"""Build a query from a few choices, without ever putting user text into the SQL."""

from collections.abc import Sequence

import duckdb

# The only column names that can reach the SQL are the ones written here.
DIMENSIONS = {
    "region": "s.region",
    "category": "s.category",
    "year": "m.year",
    "quarter": "m.year || ' Q' || m.quarter",
    "month": "strftime(m.month, '%Y-%m')",
    "month_of_year": "strftime(m.month, '%m %b')",
}
MEASURES = {
    "total": "sum(f.amount)",
    "monthly_average": "avg(f.amount)",
    "highest_month": "max(f.amount)",
}
MAX_ROWS = 500


def build(
    group_by: Sequence[str],
    measure: str = "total",
    regions: Sequence[str] = (),
    categories: Sequence[str] = (),
    first_year: int | None = None,
    last_year: int | None = None,
) -> tuple[str, list]:
    if not 1 <= len(group_by) <= 2 or len(set(group_by)) != len(group_by):
        raise ValueError("group by one or two different columns")
    unknown = {*group_by} - DIMENSIONS.keys() | {measure} - MEASURES.keys()
    if unknown:
        raise ValueError(f"unknown choice: {', '.join(sorted(unknown))}")

    where, values = [], []
    for column, chosen in (("s.region", regions), ("s.category", categories)):
        if chosen:
            where.append(f"{column} IN ({', '.join('?' * len(chosen))})")
            values.extend(chosen)
    for sign, year in ((">=", first_year), ("<=", last_year)):
        if year is not None:
            where.append(f"m.year {sign} ?")
            values.append(year)

    columns = ",\n       ".join(f"{DIMENSIONS[d]} AS {d}" for d in group_by)
    positions = ", ".join(str(i + 1) for i in range(len(group_by)))
    # Time reads left to right. Anything else reads best with the largest first.
    in_time = group_by[0] not in ("region", "category")
    lines = [
        f"SELECT {columns},\n       round({MEASURES[measure]}, 1) AS {measure}",
        "FROM gold.fact_demand f",
        "JOIN gold.dim_series s USING (series_key)",
        "JOIN gold.dim_month m USING (month_key)",
        *([f"WHERE {' AND '.join(where)}"] if where else []),
        f"GROUP BY {positions}",
        f"ORDER BY {positions if in_time else f'{measure} DESC'}",
        f"LIMIT {MAX_ROWS}",
    ]
    return "\n".join(lines), values


def run(db: duckdb.DuckDBPyConnection, **choices) -> dict:
    sql, values = build(**choices)
    result = db.execute(sql, values)
    columns = [c[0] for c in result.description]
    return {"sql": sql, "values": values, "columns": columns, "rows": result.fetchall()}
