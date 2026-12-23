"""Run a dataset from raw data to order amounts.

    stockcast serve              # the app, at http://localhost:8000
    stockcast run messy          # one dataset, from the command line
    stockcast backtest retail    # choose the model again and measure it
    stockcast export             # record finished runs for the web demo
"""

import argparse
import json
import sys
import time
from collections.abc import Callable

import numpy as np

from . import evaluate, models, view
from .datasets import BUILT_IN, ROOT, Catalog, Dataset
from .lakehouse import Lakehouse
from .orchestrator import Task, run_tasks

RETAIL_METRICS = ROOT / "results" / "metrics.json"


def choose_model(lake: Lakehouse, dataset: Dataset, notify: Callable[..., None]) -> dict:
    """Test the models on this dataset's own past. Skipped when no new data has arrived."""
    seen = lake.note("metrics")
    version = lake.watermark("silver")
    if seen and seen["data_version"] == version:
        return {"model": seen["metrics"]["chosen_on_validation"], "reused": True}
    if dataset.id == "retail" and RETAIL_METRICS.exists():
        metrics = json.loads(RETAIL_METRICS.read_text())  # the longer, published evaluation
    else:
        history = lake.history()
        periods = evaluate.windows(history.index)
        metrics = evaluate.run_backtest(history, lake.series(), periods, notify)
    lake.note("metrics", {"data_version": version, "metrics": metrics})
    return {"model": metrics["chosen_on_validation"], "reused": False}


def forecast(lake: Lakehouse) -> dict:
    metrics = lake.note("metrics")["metrics"]
    history = evaluate.usable(lake.history())
    if history.empty:
        raise ValueError("no market has four recent years without a gap or a zero")
    predicted = models.forecast_all(history, lake.series())[metrics["chosen_on_validation"]]
    long = predicted.rename_axis(index="month", columns="series_id").stack()
    table = long.rename("forecast").reset_index()
    horizon = table["month"].rank(method="dense").astype(int)
    width = horizon.map({int(h): w for h, w in metrics["interval_log_width"].items()})
    table["low"] = table["forecast"] * np.exp(-width)
    table["high"] = table["forecast"] * np.exp(width)
    lake.save_forecast(table)
    markets = lake.scalar("SELECT count(*) FROM gold.dim_series")
    left_out = markets - history.shape[1]
    return {"rows_out": len(table), "markets": history.shape[1], "left_out": left_out}


def run(
    catalog: Catalog, dataset: Dataset, watch: Callable[[dict], None] | None = None
) -> list[dict]:
    """Bring a dataset up to date. Every event goes to `watch` and is saved with the run."""
    events, started = [], time.monotonic()

    def notify(kind: str, **details) -> None:
        event = {"at": round(time.monotonic() - started, 2), "kind": kind, **details}
        events.append(event)
        if watch:
            watch(event)

    lake = catalog.lake(dataset.id, notify)

    def load() -> dict:
        return lake.load_bronze(catalog.source(dataset, lake, notify))

    try:
        log = run_tasks(
            [
                Task("bronze", load, retries=2),
                Task("silver", lake.build_silver, needs=("bronze",)),
                Task("gold", lake.build_gold, needs=("silver",)),
                Task("model", lambda: choose_model(lake, dataset, notify), needs=("gold",)),
                Task("forecast", lambda: forecast(lake), needs=("gold", "model")),
            ],
            notify=notify,
        )
        if all(entry["status"] == "success" for entry in log):
            lake.note("last_run", log)
            lake.note("events", events)
        return log
    finally:
        lake.close()


def export(catalog: Catalog) -> None:
    """Write finished runs to a script file, so the page also works without a server."""
    recorded = {}
    for dataset in BUILT_IN:
        lake = catalog.lake(dataset.id)
        if data := view.build(lake, dataset):
            recorded[dataset.id] = data
        lake.close()
    text = json.dumps(recorded, separators=(",", ":"))
    (ROOT / "site" / "data.js").write_text(f"window.STOCKCAST={text};\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="stockcast", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=["serve", "run", "backtest", "export"])
    parser.add_argument("dataset", nargs="?", default="messy")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if args.command == "serve":
        import uvicorn

        uvicorn.run("stockcast.service:app", port=args.port)
        return 0
    catalog = Catalog()
    if args.command == "export":
        export(catalog)
        return 0
    dataset = catalog.get(args.dataset)
    if args.command == "backtest":
        lake = catalog.lake(dataset.id)
        history = lake.history()
        periods = (
            (evaluate.VALIDATION_ORIGINS, evaluate.TEST_ORIGINS)
            if dataset.id == "retail"
            else evaluate.windows(history.index)
        )
        result = evaluate.run_backtest(history, lake.series(), periods)
        if dataset.id == "retail":
            RETAIL_METRICS.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return 0
    log = run(catalog, dataset, lambda event: print(json.dumps(event), flush=True))
    return 0 if all(entry["status"] == "success" for entry in log) else 1


if __name__ == "__main__":
    sys.exit(main())
