"""An API that replays real retail data the way a real source behaves: badly.

The figures are real (Australian Bureau of Statistics). The trouble is added on purpose,
from a fixed seed, so the pipeline can be tested against a known right answer:

* about 1 request in 12 fails with 429, 500 or 503
* about 2% of values are first published wrong, then corrected in the next release
* about 0.3% of rows are followed by a broken copy
"""

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query

DATA_PATH = Path(__file__).resolve().parents[2] / "data" / "aus_retail.csv.gz"
SEED = 7
FAILURE_RATE = 1 / 12
REVISED_RATE = 0.02
BROKEN_RATE = 0.003


def true_values() -> pd.DataFrame:
    """The answer the pipeline must arrive at."""
    names = {"state": "region", "industry": "category", "turnover": "amount"}
    return pd.read_csv(DATA_PATH, parse_dates=["month"]).rename(columns=names)


@lru_cache(maxsize=1)
def published_rows() -> list[dict]:
    """Every row ever published, in publication order."""
    rng = np.random.default_rng(SEED)
    rows = true_values()
    rows["released_at"] = rows["month"] + pd.DateOffset(months=2)
    rows["month"] = rows["month"].dt.strftime("%Y-%m-%d")

    # Preliminary figure now, true figure one month later.
    revised = rng.random(len(rows)) < REVISED_RATE
    corrections = rows[revised].copy()
    corrections["released_at"] += pd.DateOffset(months=1)
    rows.loc[revised, "amount"] = (rows.loc[revised, "amount"] * 1.03).round(1)

    broken = rows[rng.random(len(rows)) < BROKEN_RATE].copy()
    kind = np.arange(len(broken)) % 3
    broken["amount"] = np.where(kind == 0, -broken["amount"], broken["amount"])
    broken.loc[kind == 1, "amount"] = np.nan
    broken.loc[kind == 2, "month"] = "not-a-date"

    # A stable sort keeps each broken copy behind its good row, where it could do harm.
    everything = pd.concat([rows, corrections, broken]).sort_values("released_at", kind="stable")
    everything["released_at"] = everything["released_at"].dt.strftime("%Y-%m-%d")
    everything = everything.astype({"amount": object}).where(everything.notna(), None)
    return [{"record_id": i, **row} for i, row in enumerate(everything.to_dict("records"), 1)]


def create_app(failure_rate: float = FAILURE_RATE) -> FastAPI:
    app = FastAPI(title="Retail data replay")
    rng = np.random.default_rng(SEED)

    @app.get("/records")
    def records(
        after: int = Query(0, ge=0),
        until: str = Query("9999-12-31", pattern=r"^\d{4}-\d{2}-\d{2}$"),
        limit: int = Query(1000, ge=1, le=5000),
    ) -> dict:
        if rng.random() < failure_rate:
            status = int(rng.choice([429, 500, 503]))
            headers = {"Retry-After": "0.1"} if status == 429 else None
            raise HTTPException(status, "injected failure", headers=headers)
        # record_id starts at 1 with no gaps, so it is also the list position: the page
        # is a slice, and page 60 costs the same as page 1.
        page = published_rows()[after : after + limit]
        return {"records": [r for r in page if r["released_at"] <= until]}

    return app


app = create_app()
