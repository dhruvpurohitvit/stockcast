"""The datasets the app knows about, and how each one gets its data."""

import json
import re
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .cleaning import Columns, guess_columns
from .client import SourceClient, no_events
from .lakehouse import Lakehouse
from .landing import LandingZone, UnreadableFile, read_table
from .sources import Files, RecordApi, Source, nyc_source

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class Dataset:
    id: str
    name: str
    about: str
    kind: str  # "api", "nyc" or "files"
    unit: str = "units"
    prefix: str = ""
    scale: float = 1  # multiply stored amounts by this for display


BUILT_IN = [
    Dataset("messy", "Messy files", "One made-up distributor. Orders, a workbook, an export, "
            "typed notes and a scanned page, joined into one history.", "files"),
    Dataset("retail", "Retail sales API", "Real Australian retail sales, served by an API that "
            "fails and sends corrections on purpose.", "api", "AUD million", "$", 1e6),
    Dataset("medicine", "Medicine demand", "Real Australian prescription counts by medicine group "
            "and patient type.", "files", "scripts"),
    Dataset("nyc", "NYC 311 live", "Live complaint counts from New York City. Needs internet "
            "access.", "nyc", "complaints"),
]  # fmt: skip


class Catalog:
    """Each dataset has its own folder: raw files, one database and its settings.

    Separate databases mean a long run on one dataset cannot block or damage another.
    """

    def __init__(self, folder: Path = ROOT / "lake"):
        self.folder = folder
        for dataset in BUILT_IN:
            if not (folder / dataset.id / "dataset.json").exists():
                self._save(dataset)
                for path in self._sample_files(dataset.id):
                    self.landing(dataset.id).add(path.name, path.read_bytes())

    @staticmethod
    def _sample_files(dataset_id: str) -> list[Path]:
        if dataset_id == "messy":
            return sorted((ROOT / "data" / "messy").iterdir())
        return [ROOT / "data" / "medicine_scripts.csv"] if dataset_id == "medicine" else []

    def _save(self, dataset: Dataset) -> None:
        folder = self.folder / dataset.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "dataset.json").write_text(json.dumps(asdict(dataset), indent=1))

    def all(self) -> list[Dataset]:
        found = [json.loads(p.read_text()) for p in sorted(self.folder.glob("*/dataset.json"))]
        order = {d.id: i for i, d in enumerate(BUILT_IN)}
        return sorted((Dataset(**d) for d in found), key=lambda d: order.get(d.id, len(order)))

    def get(self, dataset_id: str) -> Dataset:
        """Raises KeyError for an unknown id, which also stops ids such as "../../etc"."""
        return {d.id: d for d in self.all()}[dataset_id]

    def create(self, name: str, unit: str = "units") -> Dataset:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "data"
        dataset = Dataset(f"{slug}-{uuid.uuid4().hex[:6]}", name.strip()[:60] or "My data",
                          "Your own files.", "files", unit.strip()[:20] or "units")  # fmt: skip
        self._save(dataset)
        return dataset

    def landing(self, dataset_id: str) -> LandingZone:
        return LandingZone(self.folder / dataset_id / "landing")

    def lake(self, dataset_id: str, notify: Callable[..., None] = no_events) -> Lakehouse:
        return Lakehouse(self.folder / dataset_id / "lake.duckdb", notify)

    def add_file(self, dataset_id: str, name: str, content: bytes) -> dict:
        """Check that a file can be used before keeping it."""
        table = read_table(name, content)
        try:
            columns = guess_columns(table)
        except ValueError as error:
            raise UnreadableFile(f"{name}: {error}") from error
        new = self.landing(dataset_id).add(name, content)
        return {"name": name, "new": new, "rows": len(table), "columns": columns.as_dict(),
                "sample": table.head(4).to_dict("records")}  # fmt: skip

    def source(self, dataset: Dataset, lake: Lakehouse, notify: Callable[..., None]) -> Source:
        if dataset.kind == "nyc":
            return nyc_source(notify)
        if dataset.kind == "api":
            return RecordApi(replay_client(notify))
        tables: list[tuple[str, object, Columns]] = []
        for file in self.landing(dataset.id).files():
            table = read_table(file.name, file.path.read_bytes())
            tables.append((file.name, table, guess_columns(table)))
        if not tables:
            raise UnreadableFile("add at least one file first")
        return Files(tables, lake.known_totals(), lake.rejected_origins(), notify=notify)


def replay_client(notify: Callable[..., None] = no_events) -> SourceClient:
    """Requests go straight to the replay API in memory, so the demo needs no second server."""
    from fastapi.testclient import TestClient

    from .replay_api import create_app

    http = TestClient(create_app(), raise_server_exceptions=False)
    return SourceClient(http, notify=notify)
