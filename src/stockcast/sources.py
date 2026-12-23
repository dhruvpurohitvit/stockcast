"""Where data comes from. Every source yields the same kind of page.

The pipeline only ever sees rows with these fields, so adding a source means writing one
class and changing nothing after it:

    record_id, series_id, region, category, month, amount
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Protocol

import pandas as pd

from .cleaning import Columns, monthly, standardise
from .client import Page, SourceClient, no_events


@dataclass(frozen=True, slots=True)
class Position:
    """How far a dataset has been loaded."""

    record_id: int = 0
    month: date | None = None


class Source(Protocol):
    def pages(self, position: Position) -> Iterator[Page]: ...


class RecordApi:
    """An API that numbers its records, such as the built-in replay."""

    def __init__(self, client: SourceClient, until: str = "9999-12-31"):
        self.client = client
        self.until = until

    def pages(self, position: Position) -> Iterator[Page]:
        return self.client.pages(position.record_id, self.until)


class NycComplaints:
    """Monthly 311 complaints by borough and type, from New York City's open data API.

    The city does the counting, so one request returns a few thousand totals and not
    millions of complaints. Cases are edited after they are filed, so each run reads the
    last three loaded months again.
    """

    PATH = "/resource/erm2-nwe9.json"
    REREAD_MONTHS = 3

    def __init__(
        self, client: SourceClient, first_month: str = "2020-01", today: date | None = None
    ):
        self.client = client
        self.first_month = pd.Period(first_month, "M")
        self.today = today or date.today()

    def pages(self, position: Position) -> Iterator[Page]:
        month = self.first_month
        if position.month:
            month = max(month, pd.Period(position.month, "M") - self.REREAD_MONTHS + 1)
        next_id = position.record_id + 1
        # The current month is not finished, so it would look like a sudden drop.
        while month < pd.Period(self.today, "M"):
            page = self.client.get(
                self.PATH,
                {
                    "$select": "borough, complaint_type, count(*) AS amount",
                    "$where": f"created_date >= '{month}-01' AND created_date < '{month + 1}-01'",
                    "$group": "borough, complaint_type",
                    "$limit": 5000,
                },
                label=str(month),
            )
            records = []
            for row in page.records:
                region, category = row.get("borough"), row.get("complaint_type")
                records.append(make_record(next_id, region, category, f"{month}-01", row["amount"]))
                next_id += 1
            if records:
                yield Page(records, page.retries, page.seconds)
            month += 1


class Files:
    """Every raw file in a landing zone, read together as one dataset.

    All files are read on every run. An order from March may sit in one file and a late
    order from the same month in another, so a month is only right when all are added up.
    Only totals that changed since the last run are passed on.
    """

    def __init__(
        self,
        tables: list[tuple[str, pd.DataFrame, Columns]],
        known: dict[tuple[str, str], float] | None = None,
        rejected: frozenset[str] = frozenset(),
        page_size: int = 1000,
        notify: Callable[..., None] = no_events,
    ):
        self.tables = tables
        self.known = known or {}
        self.rejected = rejected
        self.page_size = page_size
        self.notify = notify

    def pages(self, position: Position) -> Iterator[Page]:
        parts = []
        for name, table, columns in self.tables:
            parts.append(standardise(table, columns, name))
            self.notify("file", name=name, rows=len(table))
        totals, unusable = monthly(pd.concat(parts, ignore_index=True))
        rows = [
            (r.region, r.category, r.month, round(r.value, 6), None)
            for r in totals.itertuples()
            if self.known.get((f"{r.region} | {r.category}", r.month)) != round(r.value, 6)
        ]
        rows += [
            (r.region, r.category,
             r.raw_date if pd.isna(r.when) else f"{r.when:%Y-%m}-01", r.raw_amount
             if pd.isna(r.value) else r.value, r.origin)
            for r in unusable.itertuples()
            if r.origin not in self.rejected
        ]  # fmt: skip
        first = position.record_id + 1
        for start in range(0, len(rows), self.page_size):
            chunk = rows[start : start + self.page_size]
            yield Page([make_record(first + start + i, *r) for i, r in enumerate(chunk)], 0, 0.0)


def make_record(record_id: int, region, category, month: str, amount, origin=None) -> dict:
    return {
        "record_id": record_id,
        "series_id": f"{region} | {category}",
        "region": region or None,
        "category": category or None,
        "month": month,
        "amount": amount,
        "origin": origin,  # file and row, so a rejected value can be found and fixed
    }


def nyc_source(notify: Callable[..., None] = no_events) -> NycComplaints:
    import httpx

    http = httpx.Client(base_url="https://data.cityofnewyork.us", timeout=120)
    return NycComplaints(SourceClient(http, base_delay=2, max_delay=60, notify=notify))
