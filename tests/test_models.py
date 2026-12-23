import json
import re

import numpy as np
import pandas as pd
import pytest

from stockcast import evaluate, models, pipeline, replay_api
from stockcast.datasets import ROOT


@pytest.fixture(scope="module")
def truth():
    return replay_api.true_values()


@pytest.fixture(scope="module")
def meta(truth):
    return truth.drop_duplicates("series_id").set_index("series_id")[["region", "category"]]


@pytest.fixture(scope="module")
def history(truth):
    wide = truth.pivot(index="month", columns="series_id", values="amount").asfreq("MS")
    return evaluate.usable(wide.loc[:"2010-12-01"]).iloc[:, :6]


def test_seasonal_naive_repeats_last_year(history):
    out = models.seasonal_naive(history)
    assert np.allclose(out.to_numpy(), history.iloc[-12:].to_numpy())
    assert out.index[0] == history.index[-1] + pd.DateOffset(months=1)


def test_growth_baseline_recovers_steady_growth():
    index = pd.date_range("2000-01-01", periods=60, freq="MS")
    steady = pd.DataFrame({"a": 100 * 1.1 ** (np.arange(60) // 12)}, index=index)
    assert np.allclose(models.seasonal_naive_growth(steady), 100 * 1.1**5)


@pytest.mark.parametrize("h", [1, 6, 12])
def test_features_ignore_the_future(history, h):
    log_y, origin = np.log(history.to_numpy()), 200
    changed = log_y.copy()
    changed[origin + 1 :] = 99
    before, after = (models._features(y, origin, h) for y in (log_y, changed))
    assert np.array_equal(before, after, equal_nan=True)


def test_training_targets_stay_inside_history(history, meta, monkeypatch):
    monkeypatch.setattr(models, "TRAIN_ORIGINS", 24)
    seen, original = [], models._frame

    def spy(log_y, meta, months, origin, h):
        seen.append(origin + h)
        return original(log_y, meta, months, origin, h)

    monkeypatch.setattr(models, "_frame", spy)
    models.training_set(history, meta.loc[history.columns])
    assert max(seen) == len(history) - 1


def test_every_model_returns_a_full_positive_forecast(history, meta, monkeypatch):
    monkeypatch.setattr(models, "TRAIN_ORIGINS", 36)
    for forecast in models.forecast_all(history, meta).values():
        assert forecast.shape == (12, 6)
        assert (forecast > 0).all().all()


def test_score_by_hand():
    df = pd.DataFrame({"actual": [10.0, 30.0], "forecast": [12.0, 28.0], "scale": [2.0, 4.0]})
    result = evaluate.score(df)
    assert result.to_dict() == pytest.approx({"mase": 0.75, "wape_pct": 10, "bias_pct": 0})


def test_interval_width_by_horizon():
    df = pd.DataFrame(
        {
            "origin": "2013-12-01",
            "month": pd.to_datetime(["2014-01-01", "2014-12-01"]),
            "actual": [np.e, 1.0],
            "forecast": [1.0, 1.0],
        }
    )
    assert evaluate.interval_widths(df).to_dict() == pytest.approx({1: 1.0, 12: 0.0})


def test_readme_numbers_match_the_saved_results():
    metrics = json.loads(pipeline.RETAIL_METRICS.read_text())
    readme = (ROOT / "README.md").read_text()
    test = metrics["test"]
    for model in test.values():
        assert f"{model['mase']:.3f}" in readme
        assert f"{model['wape_pct']:.2f}%" in readme
    assert re.search(rf"{metrics['wape_reduction_pct']:.0f}% less error", readme)
    assert f"{metrics['series_improved']} of {metrics['series_tested']}" in readme


def test_a_gap_or_a_zero_ends_the_usable_history():
    index = pd.date_range("2010-01-01", periods=100, freq="MS")
    wide = pd.DataFrame({"good": 1.0, "old gap": 1.0, "new zero": 1.0}, index=index)
    wide.iloc[10, 1] = np.nan
    wide.iloc[90, 2] = 0
    result = evaluate.usable(wide)
    assert list(result.columns) == ["good", "old gap"]
    assert result["old gap"].notna().sum() == 89


def test_windows_never_test_on_validation_years():
    months = pd.date_range("2018-01-01", periods=84, freq="MS")
    assert evaluate.windows(months) == (["2021-12-01", "2022-12-01"], ["2023-12-01"])
    with pytest.raises(ValueError, match="6 full years"):
        evaluate.windows(months[:71])
