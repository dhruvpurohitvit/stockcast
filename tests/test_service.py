import time

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from stockcast import explore, planning, service
from stockcast.datasets import Catalog

PLAN = {"series_id": "Pune | All", "share_pct": 50, "short_cost": 3, "over_cost": 1}


def shop_csv() -> bytes:
    rng = np.random.default_rng(0)
    lines = [
        f"{m:%Y-%m-%d},{100 + 10 * m.month + rng.integers(0, 9)},{city}"
        for m in pd.date_range("2018-01-01", periods=84, freq="MS")
        for city in ("Pune", "Nagpur")
    ]
    return ("date,qty,city\n" + "\n".join(lines)).encode()


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    service.catalog = Catalog(tmp_path_factory.mktemp("lake"))
    return TestClient(service.app)


@pytest.fixture(scope="module")
def shop(api):
    """A dataset created, filled and run the way a user would do it."""
    shop_id = api.post("/api/datasets", json={"name": "My shop"}).json()["id"]
    files = {"file": ("sales.csv", shop_csv())}
    added = api.post(f"/api/datasets/{shop_id}/files", files=files).json()
    assert added["new"] and added["columns"]["region"] == "city"
    assert api.post(f"/api/datasets/{shop_id}/files", files=files).json()["new"] is False
    assert api.get(f"/api/datasets/{shop_id}").json()["empty"] is True

    run_id = api.post(f"/api/datasets/{shop_id}/runs").json()["run_id"]
    assert api.post(f"/api/datasets/{shop_id}/runs").json()["run_id"] == run_id
    deadline = time.monotonic() + 90
    while not (state := api.get(f"/api/runs/{run_id}").json())["done"]:
        assert time.monotonic() < deadline
        time.sleep(0.2)
    assert state["ok"], state["events"]
    assert {"file", "page", "check", "backtest", "chosen", "task"} <= {
        e["kind"] for e in state["events"]
    }
    seen = len(state["events"])
    assert api.get(f"/api/runs/{run_id}?after={seen}").json()["events"] == []
    return shop_id


def test_the_page_gets_everything_it_shows(api, shop):
    data = api.get(f"/api/datasets/{shop}").json()
    assert data["totals"]["gold"] == 168
    assert len(data["series"]) == 2
    assert all(data["story"][layer] for layer in ("bronze", "silver", "gold", "forecast"))


def test_plan_follows_the_cost_rule(api, shop):
    body = api.post(f"/api/datasets/{shop}/plan", json=PLAN).json()
    table = api.get(f"/api/datasets/{shop}").json()["metrics"]["error_table"]
    assert body["service_level"] == 0.75
    first = body["months"][0]
    buffer = np.exp(table["1"][planning.LEVELS.index(0.75)])
    assert first["commit"] == pytest.approx(first["expected"] * buffer, abs=0.01)


def test_questions_are_answered_from_the_full_history(api, shop):
    ask = {"group_by": ["year"], "regions": ["Pune"], "first_year": 2020, "last_year": 2021}
    body = api.post(f"/api/datasets/{shop}/query", json=ask).json()
    assert [r[0] for r in body["rows"]] == [2020, 2021]
    everything = api.post(f"/api/datasets/{shop}/query", json={"group_by": ["region"]}).json()
    assert {r[0] for r in everything["rows"]} == {"Pune", "Nagpur"}


def test_user_text_never_enters_the_sql(api, shop):
    attack = "x'); DROP TABLE gold.fact_demand; --"
    body = api.post(f"/api/datasets/{shop}/query", json={"group_by": ["year"], "regions": [attack]})
    assert body.json()["rows"] == []
    assert attack not in body.json()["sql"] and attack in body.json()["values"]
    for bad in ({"group_by": [attack]}, {"group_by": ["year"], "measure": attack}):
        assert api.post(f"/api/datasets/{shop}/query", json=bad).status_code == 422
    with pytest.raises(ValueError):
        explore.build(["year", "year"])


def test_wrong_requests_get_a_clear_answer(api, shop):
    assert api.get("/api/datasets/nope").status_code == 404
    assert api.get("/api/runs/nope").status_code == 404
    assert api.post("/api/datasets/nyc/query", json={"group_by": ["year"]}).status_code == 409
    assert api.post("/api/datasets/nyc/plan", json=PLAN).status_code == 409
    assert api.post(f"/api/datasets/{shop}/plan", json=PLAN | {"series_id": "?"}).status_code == 404
    assert api.post(f"/api/datasets/{shop}/plan", json=PLAN | {"over_cost": 0}).status_code == 422
    bad = {"file": ("photo.gif", b"GIF89a")}
    assert api.post(f"/api/datasets/{shop}/files", files=bad).status_code == 422
    assert api.post("/api/datasets/retail/files", files=bad).status_code == 409
