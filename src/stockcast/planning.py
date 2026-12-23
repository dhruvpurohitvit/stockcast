"""Turn a forecast into the decision the business has to make: how much to commit.

Being short costs lost margin. Being over costs storage, cash and markdowns. When the two
costs differ, ordering the forecast itself is the wrong answer. The cheapest order is the
level that demand stays under with probability short / (short + over). This is the
newsvendor rule from inventory theory.
"""

import numpy as np
import pandas as pd

LEVELS = [round(x, 2) for x in np.arange(0.05, 0.96, 0.05)]


def service_level(short_cost: float, over_cost: float) -> float:
    if short_cost <= 0 or over_cost <= 0:
        raise ValueError("both costs must be above zero")
    return short_cost / (short_cost + over_cost)


def error_table(backtest: pd.DataFrame) -> dict[int, list[float]]:
    """For each horizon, the log forecast error at each level in LEVELS.

    Taken from past errors as they were, with no assumption that they follow a bell curve.
    """
    error = np.log(backtest["actual"] / backtest["forecast"])
    return {
        int(h): [round(float(q), 5) for q in np.quantile(group, LEVELS)]
        for h, group in error.groupby(backtest["horizon"])
    }


def order(forecast: float, horizon: int, level: float, table: dict[int, list[float]]) -> float:
    """The amount to commit. Levels outside 5% to 95% use the nearest one we measured."""
    return float(forecast * np.exp(np.interp(level, LEVELS, table[horizon])))


def cost_pct(
    backtest: pd.DataFrame, table: dict[int, list[float]], short_cost: float, over_cost: float
) -> float:
    """What the plan would have cost, as a share of actual sales."""
    level = service_level(short_cost, over_cost)
    uplift = {h: np.exp(np.interp(level, LEVELS, values)) for h, values in table.items()}
    gap = backtest["actual"] - backtest["forecast"] * backtest["horizon"].map(uplift)
    cost = short_cost * gap.clip(lower=0) + over_cost * (-gap).clip(lower=0)
    return float(100 * cost.sum() / backtest["actual"].sum())
