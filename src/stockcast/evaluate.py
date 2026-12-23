"""Rolling-origin backtest.

Validation years pick the model and size the prediction intervals.
Test years are only used to report results.
"""

from collections.abc import Callable

import numpy as np
import pandas as pd

from . import planning
from .client import no_events
from .models import HORIZON, SEASON, forecast_all

VALIDATION_ORIGINS = ["2011-12-01", "2012-12-01", "2013-12-01"]
TEST_ORIGINS = ["2014-12-01", "2015-12-01", "2016-12-01", "2017-12-01"]
COVERAGE = 0.80
MIN_HISTORY = 48
# Cost of being short and of being over, per unit of sales. Assumed, so three cases are shown.
COST_CASES = {"equal": (0.2, 0.2), "short costs 3x": (0.3, 0.1), "short costs 9x": (0.45, 0.05)}


def usable(history: pd.DataFrame) -> pd.DataFrame:
    """Each market's latest unbroken run of sales, where it covers at least four years.

    A gap or a zero ends the run. Models would read it as a crash in demand.
    """
    sold = history > 0
    unbroken = sold[::-1].cummin()[::-1]
    recent = history.where(unbroken)
    return recent.loc[:, recent.iloc[-MIN_HISTORY:].notna().sum() == MIN_HISTORY]


def windows(months: pd.DatetimeIndex) -> tuple[list[str], list[str]]:
    """Forecast start points for any dataset: the last year is the test, those before validate."""
    last = len(months) - 1
    ends = [last - HORIZON * k for k in range(1, 5) if last - HORIZON * k >= MIN_HISTORY - 1]
    if len(ends) < 2:
        need = (MIN_HISTORY + 2 * HORIZON) // 12
        raise ValueError(f"at least {need} full years of monthly data are needed")
    starts = [str(months[e].date()) for e in ends]
    return sorted(starts[1:]), starts[:1]


def backtest(
    wide: pd.DataFrame,
    meta: pd.DataFrame,
    origins: list[str],
    notify: Callable[..., None] = no_events,
) -> pd.DataFrame:
    rows = []
    for origin in origins:
        notify("backtest", origin=origin[:7])
        history = usable(wide.loc[:origin])
        actual = wide.loc[origin:, history.columns].iloc[1 : HORIZON + 1]
        actual = actual.where(actual > 0)
        # Sales that repeat exactly each year have no yearly change to divide by.
        scale = history.diff(SEASON).abs().mean().clip(lower=history.mean() * 0.001)
        for name, forecast in forecast_all(history, meta).items():
            long = pd.DataFrame({"actual": actual.stack(), "forecast": forecast.stack()})
            long.index.names = ["month", "series_id"]
            long = long.reset_index().assign(model=name, origin=origin)
            long["scale"] = long["series_id"].map(scale)
            rows.append(long)
    return pd.concat(rows, ignore_index=True).dropna()


def score(df: pd.DataFrame) -> pd.Series:
    error = df["forecast"] - df["actual"]
    return pd.Series(
        {
            "mase": (error.abs() / df["scale"]).mean(),
            "wape_pct": 100 * error.abs().sum() / df["actual"].sum(),
            "bias_pct": 100 * error.sum() / df["actual"].sum(),
        }
    )


def summary(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({m: score(g) for m, g in df.groupby("model")}).T.sort_values("mase")


def add_horizon(df: pd.DataFrame) -> pd.DataFrame:
    origin = pd.to_datetime(df["origin"])
    months = (df["month"].dt.year - origin.dt.year) * 12 + df["month"].dt.month - origin.dt.month
    return df.assign(horizon=months)


def interval_widths(validation: pd.DataFrame) -> pd.Series:
    """Per-horizon half-width, in log units, that covered COVERAGE of validation errors."""
    df = add_horizon(validation)
    error = np.log(df["actual"] / df["forecast"]).abs()
    return error.groupby(df["horizon"]).quantile(COVERAGE)


def saving(ours: float, base: float) -> float:
    """How much lower ours is than base, in percent. A perfect baseline cannot be beaten."""
    return round(100 * (1 - ours / base), 1) if base > 0 else 0.0


def bootstrap_gain(ours: pd.DataFrame, base: pd.DataFrame, draws: int = 5000) -> list[float]:
    """95% range for the WAPE reduction, resampling whole series.

    Months of one series are related, so resampling single months would look too certain.
    """
    def by_series(df: pd.DataFrame) -> np.ndarray:
        return (df["forecast"] - df["actual"]).abs().groupby(df["series_id"]).sum().to_numpy()

    a, b = by_series(ours), by_series(base)
    pick = np.random.default_rng(7).integers(0, len(a), (draws, len(a)))
    if not b.sum():
        return [0.0, 0.0]
    totals = b[pick].sum(axis=1)
    gain = 100 * (1 - a[pick].sum(axis=1)[totals > 0] / totals[totals > 0])
    return [round(float(g), 1) for g in np.percentile(gain, [2.5, 97.5])]


def planning_value(validation: pd.DataFrame, test: pd.DataFrame, best: str) -> dict:
    """Cost of ordering from our forecast against ordering from last year's sales.

    Both plans use the same rule and both learn from their own past errors, so the only
    difference between them is the forecast.
    """
    result = {}
    for case, (short, over) in COST_CASES.items():
        cost = {}
        for model in (best, "seasonal_naive"):
            past, unseen = (add_horizon(df[df["model"] == model]) for df in (validation, test))
            cost[model] = planning.cost_pct(unseen, planning.error_table(past), short, over)
        ours, base = cost[best], cost["seasonal_naive"]
        result[case] = {
            "short_cost": short,
            "over_cost": over,
            "cost_pct_of_sales": round(ours, 3),
            "baseline_cost_pct_of_sales": round(base, 3),
            "saving_pct": saving(ours, base),
        }
    return result


def run_backtest(
    wide: pd.DataFrame,
    meta: pd.DataFrame,
    origins: tuple[list[str], list[str]] = (VALIDATION_ORIGINS, TEST_ORIGINS),
    notify: Callable[..., None] = no_events,
) -> dict:
    validation, test = (backtest(wide, meta, starts, notify) for starts in origins)
    if validation.empty or test.empty:
        raise ValueError("no market has four unbroken years of sales, so nothing can be forecast")
    val_scores, test_scores = summary(validation), summary(test)
    best = str(val_scores.index[0])
    widths = interval_widths(validation[validation["model"] == best])

    ours, base = (add_horizon(test[test["model"] == m]) for m in (best, "seasonal_naive"))
    miss = np.log(ours["actual"] / ours["forecast"]).abs()
    per_series = [
        df.groupby("series_id")[["actual", "forecast", "scale"]].apply(lambda g: score(g)["mase"])
        for df in (ours, base)
    ]
    wape = test_scores["wape_pct"]
    notify("chosen", model=best, error=round(float(val_scores["wape_pct"].iloc[0]), 1))
    return {
        "test_years": sorted({int(o[:4]) + 1 for o in origins[1]}),
        "chosen_on_validation": best,
        "validation": val_scores.round(3).to_dict("index"),
        "test": test_scores.round(3).to_dict("index"),
        "wape_reduction_pct": saving(wape[best], wape["seasonal_naive"]),
        "wape_reduction_95pct_range": bootstrap_gain(ours, base),
        "series_tested": int(per_series[0].size),
        "series_improved": int((per_series[0] < per_series[1]).sum()),
        "interval_target": COVERAGE,
        "interval_coverage": round(float((miss <= ours["horizon"].map(widths)).mean()), 3),
        "planning": planning_value(validation, test, best),
        "error_levels": planning.LEVELS,
        "error_table": planning.error_table(add_horizon(validation[validation["model"] == best])),
        "interval_log_width": {int(h): round(float(w), 5) for h, w in widths.items()},
    }
