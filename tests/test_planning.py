import numpy as np
import pandas as pd
import pytest

from stockcast import planning


def test_service_level():
    assert planning.service_level(3, 1) == 0.75
    with pytest.raises(ValueError):
        planning.service_level(0, 1)


@pytest.fixture(scope="module")
def past():
    rng = np.random.default_rng(1)
    return pd.DataFrame(
        {"forecast": 100.0, "actual": 100 * np.exp(rng.normal(0, 0.1, 5000)), "horizon": 1}
    )


def test_the_rule_is_cheaper_than_any_other_order_size(past):
    short, over = 3.0, 1.0
    table = planning.error_table(past)
    best = planning.order(100, 1, planning.service_level(short, over), table)

    def cost(amount):
        gap = past["actual"] - amount
        return (short * gap.clip(lower=0) + over * (-gap).clip(lower=0)).mean()

    assert all(cost(best) <= cost(best * m) for m in (0.9, 0.97, 1.03, 1.1))


def test_order_rises_as_being_short_gets_more_expensive(past):
    table = planning.error_table(past)
    orders = [planning.order(100, 1, level, table) for level in (0.2, 0.5, 0.8, 0.95)]
    assert orders == sorted(orders)


def test_cost_by_hand():
    df = pd.DataFrame({"actual": [110.0, 90.0], "forecast": [100.0, 100.0], "horizon": [1, 1]})
    no_uplift = {1: [0.0] * len(planning.LEVELS)}
    assert planning.cost_pct(df, no_uplift, 0.3, 0.1) == pytest.approx(100 * (3 + 1) / 200)
