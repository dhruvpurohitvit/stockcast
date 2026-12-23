from datetime import date

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from stockcast import replay_api
from stockcast.client import BadRequest, SourceClient, SourceUnavailable
from stockcast.lakehouse import DataCheckFailed, Lakehouse
from stockcast.orchestrator import Task, run_tasks
from stockcast.sources import NycComplaints, Position, RecordApi


def replay_client(failure_rate=replay_api.FAILURE_RATE, **options):
    http = TestClient(replay_api.create_app(failure_rate), raise_server_exceptions=False)
    return SourceClient(http, sleep=lambda _: None, **{"page_size": 5000, **options})


def scripted_client(*responses, waits=None, **options):
    """A client whose server gives exactly these responses, in order."""
    queue = list(responses)

    def answer(request):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url="http://source")
    sleep = waits.append if waits is not None else (lambda _: None)
    return SourceClient(http, sleep=sleep, **options)


def build(lake, client, until="9999-12-31"):
    return lake.load_bronze(RecordApi(client, until)), lake.build_silver(), lake.build_gold()


def silver_values(lake):
    sql = "SELECT series_id, month, amount FROM silver.demand ORDER BY 1, 2"
    return lake.db.execute(sql).df()


EMPTY = httpx.Response(200, json={"records": []})


# --- client -----------------------------------------------------------------


def test_retries_until_the_source_recovers():
    client = scripted_client(httpx.Response(503), httpx.ConnectError("down"), EMPTY)
    assert client.fetch(0, "2020-01-01").retries == 2


def test_waits_as_long_as_the_server_asks():
    waits = []
    busy = httpx.Response(429, headers={"Retry-After": "4"})
    scripted_client(busy, EMPTY, waits=waits).fetch(0, "2020-01-01")
    assert waits == [4.0]


def test_backoff_grows_but_is_capped():
    waits = []
    client = scripted_client(
        *[httpx.Response(500)] * 8, EMPTY, waits=waits, max_retries=8, base_delay=1, max_delay=5
    )
    client.fetch(0, "2020-01-01")
    limits = [min(2**n, 5) for n in range(8)]
    assert all(0 <= wait <= limit for wait, limit in zip(waits, limits, strict=True))


def test_bad_request_is_not_retried():
    waits = []
    with pytest.raises(BadRequest):
        scripted_client(httpx.Response(400), waits=waits).fetch(0, "2020-01-01")
    assert waits == []


def test_gives_up_after_the_last_retry():
    with pytest.raises(SourceUnavailable):
        scripted_client(*[httpx.Response(500)] * 3, max_retries=2).fetch(0, "2020-01-01")


# --- the main promise -------------------------------------------------------


def test_result_equals_the_truth_despite_failures_corrections_and_broken_rows():
    lake = Lakehouse()
    bronze, silver, _ = build(lake, replay_client(failure_rate=0.3))
    truth = replay_api.true_values()[["series_id", "month", "amount"]]
    truth = truth.sort_values(["series_id", "month"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(silver_values(lake), truth, check_dtype=False)
    assert bronze["retries"] > 0
    assert silver["corrections"] > 1000
    assert silver["quarantined"] > 100


def test_loading_in_two_steps_gives_the_same_answer_as_one():
    once, twice = Lakehouse(), Lakehouse()
    build(once, replay_client())
    build(twice, replay_client(), until="2010-06-30")
    second, _, _ = build(twice, replay_client())
    assert 0 < second["rows_in"] < 30_000
    pd.testing.assert_frame_equal(silver_values(once), silver_values(twice))


def test_running_again_changes_nothing():
    lake = Lakehouse()
    build(lake, replay_client())
    before = silver_values(lake)
    bronze, silver, _ = build(lake, replay_client())
    assert bronze["rows_in"] == silver["rows_in"] == 0
    pd.testing.assert_frame_equal(before, silver_values(lake))


def test_a_crash_keeps_finished_pages_and_the_next_run_continues():
    lake = Lakehouse()
    client = replay_client(failure_rate=0, page_size=1000)
    good_fetch, calls = client.fetch, []

    def dies_on_page_four(after, until):
        calls.append(after)
        if len(calls) == 4:
            raise SourceUnavailable("crash")
        return good_fetch(after, until)

    client.fetch = dies_on_page_four
    with pytest.raises(SourceUnavailable):
        lake.load_bronze(RecordApi(client))
    assert lake.watermark("bronze") == 3000
    assert lake.scalar("SELECT count(*) FROM bronze.records") == 3000

    lake.load_bronze(RecordApi(replay_client(failure_rate=0)))
    total = lake.scalar("SELECT count(*) FROM bronze.records")
    assert total == len(replay_api.published_rows())


def test_a_failed_write_leaves_no_half_page():
    lake = Lakehouse()
    with pytest.raises(RuntimeError), lake.transaction():
        lake.db.execute("INSERT INTO bronze.records VALUES (1, '{}')")
        raise RuntimeError("disk full")
    assert lake.scalar("SELECT count(*) FROM bronze.records") == 0


# --- data quality -----------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"amount": None}, "amount is not a number"),
        ({"amount": -5}, "amount below zero"),
        ({"amount": "NaN"}, "amount below zero"),
        ({"month": "2020-13-01"}, "invalid month"),
        ({"month": "2020-01-15"}, "invalid month"),
        ({"region": None}, "missing group name"),
    ],
)
def test_each_bad_row_is_set_aside_with_its_reason(change, reason):
    row = {"record_id": 1, "series_id": "A", "region": "Victoria", "category": "Cafes",
           "month": "2020-01-01", "amount": 10.0}  # fmt: skip
    lake = Lakehouse()
    answer = httpx.Response(200, json={"records": [row | change]})
    lake.load_bronze(RecordApi(scripted_client(answer)))
    lake.build_silver()
    assert lake.db.execute("SELECT * FROM silver.quarantine").fetchall() == [(1, reason)]
    assert silver_values(lake).empty


def test_a_failed_check_keeps_the_last_good_version():
    lake = Lakehouse()
    build(lake, replay_client(failure_rate=0), until="2000-01-31")
    good = lake.scalar("SELECT count(*) FROM gold.fact_demand")
    lake.db.execute("DELETE FROM silver.demand WHERE year(month) = 1999")
    lake.db.execute("INSERT INTO bronze.records VALUES (9999999, '{}')")  # never processed
    with pytest.raises(DataCheckFailed, match="accounted for"):
        lake.build_gold()
    assert lake.scalar("SELECT count(*) FROM gold.fact_demand") == good


def test_an_outage_leaves_the_last_good_forecast_in_place():
    lake = Lakehouse()
    build(lake, replay_client(failure_rate=0), until="2000-01-31")
    good = lake.scalar("SELECT count(*) FROM gold.fact_demand")
    down = RecordApi(scripted_client(*[httpx.Response(503)] * 2, max_retries=1))
    log = run_tasks(
        [
            Task("bronze", lambda: lake.load_bronze(down)),
            Task("silver", lake.build_silver, needs=("bronze",)),
        ]
    )
    assert [e["status"] for e in log] == ["failed", "skipped"]
    assert lake.scalar("SELECT count(*) FROM gold.fact_demand") == good


def test_nyc_source_asks_month_by_month_and_leaves_out_the_current_one():
    asked = []

    def answer(request):
        asked.append(request.url.params["$where"])
        row = {"borough": "QUEENS", "complaint_type": "Noise", "amount": "12"}
        return httpx.Response(200, json=[row])

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url="http://city")
    source = NycComplaints(SourceClient(http), "2026-01", today=date(2026, 4, 15))
    lake = Lakehouse()
    lake.load_bronze(source)
    lake.build_silver()
    assert len(asked) == 3
    assert "'2026-03-01' AND created_date < '2026-04-01'" in asked[-1]
    assert silver_values(lake)["amount"].tolist() == [12, 12, 12]

    asked.clear()
    list(source.pages(Position(3, date(2026, 3, 1))))
    assert len(asked) == 3  # recent months are read again, because cases get edited


# --- orchestrator -----------------------------------------------------------


def test_tasks_run_in_dependency_order():
    order = []
    tasks = [
        Task("c", lambda: order.append("c") or {}, needs=("b",)),
        Task("b", lambda: order.append("b") or {}, needs=("a",)),
        Task("a", lambda: order.append("a") or {}),
    ]
    run_tasks(tasks)
    assert order == ["a", "b", "c"]


def test_only_outages_are_retried_and_later_tasks_are_skipped():
    outages = iter([SourceUnavailable("down"), None])

    def flaky():
        if error := next(outages):
            raise error
        return {"rows_out": 1}

    def broken():
        raise DataCheckFailed("bad data")

    log = run_tasks(
        [
            Task("load", flaky, retries=2),
            Task("check", broken, needs=("load",), retries=2),
            Task("publish", dict, needs=("check",)),
        ],
        sleep=lambda _: None,
    )
    assert [(e["status"], e.get("attempts")) for e in log] == [
        ("success", 2), ("failed", 1), ("skipped", None)]  # fmt: skip


def test_unknown_dependency_is_rejected():
    with pytest.raises(ValueError, match="unknown"):
        run_tasks([Task("a", dict, needs=("nope",))])
