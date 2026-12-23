"""The app: add files, watch a run live, ask questions and plan orders.

Meant to run on your own computer. It has no login, so do not put it on the open internet.
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import explore, pipeline, planning, view
from .datasets import ROOT, Catalog, Dataset
from .landing import MAX_BYTES, UnreadableFile

app = FastAPI(title="Stockcast", docs_url="/api/docs", openapi_url="/api/openapi.json")
catalog = Catalog(Path(os.environ.get("STOCKCAST_LAKE", ROOT / "lake")))


class Runs:
    """Runs pipelines one at a time in the background and remembers what happened."""

    KEEP = 20

    def __init__(self) -> None:
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.lock = threading.Lock()
        self.runs: dict[str, dict] = {}  # a dict keeps insertion order, so the oldest is first

    def start(self, dataset: Dataset) -> str:
        with self.lock:
            # Pressing the button twice must not queue the same work twice.
            for run_id, run in self.runs.items():
                if run["dataset"] == dataset.id and not run["done"]:
                    return run_id
            run_id = uuid.uuid4().hex
            self.runs[run_id] = {"dataset": dataset.id, "done": False, "ok": None, "events": []}
            while len(self.runs) > self.KEEP:
                self.runs.pop(next(iter(self.runs)))
        self.worker.submit(self._work, run_id, dataset)
        return run_id

    def _work(self, run_id: str, dataset: Dataset) -> None:
        run = self.runs[run_id]
        try:
            log = pipeline.run(catalog, dataset, run["events"].append)
            run["ok"] = all(entry["status"] == "success" for entry in log)
        except Exception as error:
            problem = f"{type(error).__name__}: {error}"
            run["events"].append(
                {"at": 0, "kind": "task", "task": "run", "status": "failed", "error": problem}
            )
            run["ok"] = False
        finally:
            run["done"] = True


runs = Runs()


def find(dataset_id: str) -> Dataset:
    try:
        return catalog.get(dataset_id)
    except KeyError:
        raise HTTPException(404, "unknown dataset") from None


class NewDataset(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    unit: str = Field("units", max_length=20)


class Question(BaseModel):
    group_by: list[str] = Field(min_length=1, max_length=2)
    measure: str = "total"
    regions: list[str] = Field([], max_length=200)
    categories: list[str] = Field([], max_length=200)
    first_year: int | None = None
    last_year: int | None = None


class PlanRequest(BaseModel):
    series_id: str
    share_pct: float = Field(100, gt=0, le=100, description="your share of this market")
    short_cost: float = Field(gt=0, description="cost of being one unit short")
    over_cost: float = Field(gt=0, description="cost of being one unit over")


@app.get("/api/datasets")
def list_datasets() -> list[dict]:
    return [
        {"id": d.id, "name": d.name, "about": d.about, "kind": d.kind,
         "files": [f.name for f in catalog.landing(d.id).files()] if d.kind == "files" else []}
        for d in catalog.all()
    ]  # fmt: skip


@app.post("/api/datasets", status_code=201)
def create_dataset(request: NewDataset) -> dict:
    return {"id": catalog.create(request.name, request.unit).id}


@app.post("/api/datasets/{dataset_id}/files", status_code=201)
def add_file(dataset_id: str, file: UploadFile) -> dict:
    if find(dataset_id).kind != "files":
        raise HTTPException(409, "this dataset is fed by an API")
    # Read one byte past the limit, so a huge file is refused without filling the memory.
    content = file.file.read(MAX_BYTES + 1)
    try:
        return catalog.add_file(dataset_id, file.filename or "file", content)
    except UnreadableFile as error:
        raise HTTPException(422, str(error)) from error


@app.get("/api/datasets/{dataset_id}")
def show_dataset(dataset_id: str) -> dict:
    dataset = find(dataset_id)
    lake = catalog.lake(dataset_id)
    try:
        return view.build(lake, dataset) or {"dataset": dataset, "empty": True}
    finally:
        lake.close()


@app.post("/api/datasets/{dataset_id}/runs", status_code=202)
def start_run(dataset_id: str) -> dict:
    return {"run_id": runs.start(find(dataset_id))}


@app.get("/api/runs/{run_id}")
def watch_run(run_id: str, after: int = 0) -> dict:
    """Events since the last look, so the page never downloads the same line twice."""
    run = runs.runs.get(run_id)
    if run is None:
        raise HTTPException(404, "unknown run")
    done = run["done"]  # read before the events, so the last ones are never missed
    return {"done": done, "ok": run["ok"], "events": run["events"][max(after, 0) :]}


@app.post("/api/datasets/{dataset_id}/query")
def ask(dataset_id: str, question: Question) -> dict:
    find(dataset_id)
    lake = catalog.lake(dataset_id)
    try:
        return explore.run(lake.db, **question.model_dump())
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except explore.duckdb.CatalogException:
        raise HTTPException(409, "run the pipeline first") from None
    finally:
        lake.close()


@app.post("/api/datasets/{dataset_id}/plan")
def plan(dataset_id: str, request: PlanRequest) -> dict:
    find(dataset_id)
    lake = catalog.lake(dataset_id)
    try:
        saved = lake.note("metrics")
        if not saved:
            raise HTTPException(409, "run the pipeline first")
        sql = "SELECT month, forecast FROM gold.forecast WHERE series_id = ? ORDER BY month"
        rows = lake.db.execute(sql, [request.series_id]).fetchall()
    finally:
        lake.close()
    if not rows:
        raise HTTPException(404, "no forecast for this series_id")
    table = {int(h): values for h, values in saved["metrics"]["error_table"].items()}
    level = planning.service_level(request.short_cost, request.over_cost)
    share = request.share_pct / 100
    return {
        "series_id": request.series_id,
        "service_level": round(level, 3),
        "months": [
            {
                "month": month.strftime("%Y-%m"),
                "expected": round(value * share, 3),
                "commit": round(planning.order(value, h, level, table) * share, 3),
            }
            for h, (month, value) in enumerate(rows, 1)
        ],
    }


app.mount("/", StaticFiles(directory=ROOT / "site", html=True), name="site")
