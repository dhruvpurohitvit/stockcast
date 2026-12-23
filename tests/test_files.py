import json

import pandas as pd
import pytest

from stockcast.cleaning import (
    Columns,
    day_comes_first,
    guess_columns,
    monthly,
    one_spelling,
    standardise,
    to_date,
    to_number,
)
from stockcast.datasets import ROOT, Catalog
from stockcast.landing import LandingZone, UnreadableFile, read_table
from stockcast.pipeline import run

MESSY = sorted((ROOT / "data" / "messy").iterdir())


@pytest.fixture
def catalog(tmp_path):
    return Catalog(tmp_path / "lake")


# --- the main promise -------------------------------------------------------


def test_five_messy_files_give_exactly_the_right_history(catalog):
    """Orders, a workbook, an export, typed notes and a scan, checked against the answer."""
    lake = catalog.lake("messy")
    lake.load_bronze(catalog.source(catalog.get("messy"), lake, lambda *a, **k: None))
    result = lake.build_silver()
    lake.build_gold()
    ours = lake.db.execute("""
        SELECT region, category, strftime(month, '%Y-%m-%d') AS month, amount
        FROM silver.demand ORDER BY 1, 2, 3""").df()
    answer = pd.read_csv(ROOT / "data" / "messy_answer.csv")
    answer = answer.sort_values(["region", "category", "month"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(ours, answer, check_dtype=False)
    assert result["quarantined"] == 4
    assert all(".csv, row" in origin for origin in lake.rejected_origins())


# --- landing zone -----------------------------------------------------------


def test_the_same_file_is_kept_once_even_under_another_name(tmp_path):
    zone = LandingZone(tmp_path)
    assert zone.add("a.csv", b"same") is True
    assert zone.add("copy of a.csv", b"same") is False
    assert len(zone.files()) == 1


def test_a_file_name_cannot_leave_the_folder(tmp_path):
    zone = LandingZone(tmp_path / "zone")
    zone.add("../../etc/passwd", b"x")
    assert [p.parent for p in tmp_path.rglob("*passwd")] == [tmp_path / "zone"]


@pytest.mark.parametrize(
    ("name", "content"),
    [("virus.exe", b"MZ"), ("broken.xlsx", b"not a workbook"), ("broken.png", b"no"),
     ("empty.csv", b"date,amount\n"), ("notes.txt", b"just one sentence"), ("b.json", b"{")],
)  # fmt: skip
def test_bad_files_are_refused_with_a_message(name, content):
    with pytest.raises(UnreadableFile):
        read_table(name, content)


def test_json_lines_and_nested_lists():
    assert len(read_table("a.jsonl", b'{"d":"2020-01","q":1}\n{"d":"2020-02","q":2}')) == 2
    assert len(read_table("a.json", json.dumps({"data": [{"d": "x", "q": 1}]}).encode())) == 1


# --- cleaning ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [("₹1,25,000.50", 125000.5), ("$1,250", 1250), ("(300)", -300), ("Rs. 40", 40),
     ("-$5", -5), ("₹-25", -25), ("007", 7)],
)  # fmt: skip
def test_numbers_as_people_write_them(text, value):
    assert to_number(pd.Series([text]))[0] == value


@pytest.mark.parametrize("text", ["7 kg", "n/a", "", "unreadable", "12-13"])
def test_unclear_numbers_are_not_guessed(text):
    assert to_number(pd.Series([text])).isna()[0]


def test_one_clear_date_settles_the_order_for_the_column():
    assert day_comes_first(pd.Series(["03/04/2020", "25/04/2020"]))
    assert not day_comes_first(pd.Series(["03/04/2020", "04/25/2020"]))
    assert day_comes_first(pd.Series(["03/04/2020"]))
    assert to_date(pd.Series(["03/04/2020", "04/25/2020"]))[0] == pd.Timestamp("2020-03-04")


def test_iso_dates_are_never_swapped():
    dates = to_date(pd.Series(["2020-03-04", "Mar 2020", "2020-03", "31/02/2020", "1016"]))
    assert dates[0] == pd.Timestamp("2020-03-04")
    assert list(dates[1:3]) == [pd.Timestamp("2020-03-01")] * 2
    assert dates[3:].isna().all()


def test_spelling_variants_become_one_name():
    names = one_spelling(pd.Series(["Pune", "PUNE", " pune ", "Pune", "Nagpur"]))
    assert list(names) == ["Pune"] * 4 + ["Nagpur"]


def test_columns_are_recognised_from_headers_and_contents():
    named = pd.DataFrame({"Outlet": ["A"], "Qty": ["5"], "Bill Date": ["01/02/2020"], "SKU": ["X"]})
    assert guess_columns(named) == Columns("Bill Date", "Qty", "Outlet", "SKU")
    unnamed = pd.DataFrame({"a": ["Pune"], "b": ["2020-01-01"], "c": ["12.5"]})
    assert guess_columns(unnamed) == Columns("b", "c", "a", None)
    with pytest.raises(ValueError, match="date"):
        guess_columns(pd.DataFrame({"city": ["Pune"], "qty": ["5"]}))


def rows(*values):
    table = pd.DataFrame(values, columns=["d", "q", "r"])
    return standardise(table, Columns("d", "q", "r"), "f.csv")


def test_single_orders_are_added_up_and_an_unfinished_month_is_held_back():
    totals, unusable = monthly(
        rows(("05/01/2020", "2", "A"), ("30/01/2020", "3", "a"), ("06/02/2020", "9", "A"))
    )
    assert totals[["month", "value"]].to_numpy().tolist() == [["2020-01-01", 5.0]]
    assert unusable.empty


def test_monthly_totals_keep_their_last_month():
    totals, _ = monthly(rows(("01/01/2020", "2", "A"), ("01/02/2020", "3", "A")))
    assert len(totals) == 2


# --- runs over time ---------------------------------------------------------


def shop_csv(first: str, periods: int, value=100) -> bytes:
    months = pd.date_range(first, periods=periods, freq="MS")
    lines = [f"{m:%Y-%m-%d},{value + m.month},Pune" for m in months]
    return ("date,qty,city\n" + "\n".join(lines)).encode()


def test_a_late_file_updates_the_month_it_belongs_to(catalog):
    shop = catalog.create("Shop")
    catalog.add_file(shop.id, "old.csv", shop_csv("2019-01-01", 84))
    assert all(e["status"] == "success" for e in run(catalog, shop))
    catalog.add_file(shop.id, "late.csv", b"date,qty,city\n2020-05-01,50,PUNE\n2020-05-01,?,Pune")
    log = {e["task"]: e for e in run(catalog, shop)}
    assert log["bronze"]["rows_in"] == 2  # the changed month and the bad row, not all 84
    assert log["silver"]["corrections"] == log["silver"]["quarantined"] == 1
    lake = catalog.lake(shop.id)
    assert lake.scalar("SELECT amount FROM silver.demand WHERE month = DATE '2020-05-01'") == 155
    lake.close()


def test_nothing_new_means_nothing_is_done_again(catalog):
    shop = catalog.create("Shop")
    catalog.add_file(shop.id, "a.csv", shop_csv("2019-01-01", 84))
    run(catalog, shop)
    log = {e["task"]: e for e in run(catalog, shop)}
    assert log["bronze"]["rows_in"] == 0
    assert log["model"]["reused"] is True


def test_too_little_history_is_explained_and_keeps_the_pipeline_honest(catalog):
    shop = catalog.create("Shop")
    catalog.add_file(shop.id, "a.csv", shop_csv("2023-01-01", 30))
    log = {e["task"]: e for e in run(catalog, shop)}
    assert log["gold"]["status"] == "success"
    assert "6 full years" in log["model"]["error"]
    assert log["forecast"]["status"] == "skipped"
