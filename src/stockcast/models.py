"""Forecasting models. Each takes history only and returns HORIZON months per series."""

import warnings
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

import lightgbm as lgb
import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing

HORIZON = 12
SEASON = 12
TRAIN_ORIGINS = 180  # learn from the last 15 years of forecast origins
CATEGORICAL = ["region", "category", "target_month"]


def _future(history: pd.DataFrame) -> pd.DatetimeIndex:
    return pd.date_range(history.index[-1], periods=HORIZON + 1, freq="MS")[1:]


def seasonal_naive(history: pd.DataFrame) -> pd.DataFrame:
    """Same month last year."""
    return pd.DataFrame(
        history.iloc[-SEASON:].to_numpy(), index=_future(history), columns=history.columns
    )


def seasonal_naive_growth(history: pd.DataFrame) -> pd.DataFrame:
    """Same month last year, scaled by the latest year-on-year growth."""
    growth = history.iloc[-12:].sum() / history.iloc[-24:-12].sum()
    return seasonal_naive(history) * growth


def _fit_ets(values: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fit = ExponentialSmoothing(
            np.log(values), trend="add", damped_trend=True, seasonal="add", seasonal_periods=SEASON
        ).fit()
    return np.exp(fit.forecast(HORIZON))


def ets(history: pd.DataFrame) -> pd.DataFrame:
    """Damped-trend exponential smoothing on log demand, one model per series.

    The series are independent and the work is pure CPU, so it runs in separate processes.
    """
    series = [history[c].dropna().to_numpy() for c in history.columns]
    # Fresh processes, because copying a server that is running threads can freeze it.
    with ProcessPoolExecutor(mp_context=get_context("spawn")) as pool:
        forecasts = list(pool.map(_fit_ets, series, chunksize=8))
    return pd.DataFrame(
        np.column_stack(forecasts), index=_future(history), columns=history.columns
    )


def _features(log_y: np.ndarray, origin: int, h: int) -> np.ndarray:
    """Features for predicting origin + h, using rows up to and including origin."""
    yoy = log_y[origin - 23 : origin + 1] - log_y[origin - 35 : origin - 11]
    target_lag = origin + h - SEASON  # same calendar month, last known year
    seasonal_gap = log_y[target_lag] - log_y[origin - 11 : origin + 1].mean(axis=0)
    return np.column_stack(
        [
            yoy[-1],
            yoy[-3:].mean(axis=0),
            yoy[-6:].mean(axis=0),
            yoy[-12:].mean(axis=0),
            yoy[-12:].mean(axis=0) - yoy[:12].mean(axis=0),
            yoy[-12:].std(axis=0),
            log_y[target_lag] - log_y[target_lag - SEASON],
            seasonal_gap,
            np.full(log_y.shape[1], h),
        ]
    )


FEATURES = [
    "yoy_1", "yoy_3", "yoy_6", "yoy_12", "yoy_change", "yoy_std",
    "yoy_target_month", "seasonal_gap", "horizon",
]


def _frame(log_y, meta, months, origin, h) -> pd.DataFrame:
    frame = pd.DataFrame(_features(log_y, origin, h), columns=FEATURES)
    frame["region"] = meta["region"].to_numpy()
    frame["category"] = meta["category"].to_numpy()
    frame["target_month"] = (months[origin].month + h - 1) % 12 + 1
    return frame


def training_set(history: pd.DataFrame, meta: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray]:
    """Rows whose features and target both fall inside the given history."""
    log_y = np.log(history.to_numpy())
    last = len(history) - 1
    frames, targets = [], []
    for h in range(1, HORIZON + 1):
        for origin in range(max(35, last - TRAIN_ORIGINS), last - h + 1):
            frames.append(_frame(log_y, meta, history.index, origin, h))
            targets.append(log_y[origin + h] - log_y[origin + h - SEASON])
    x, y = pd.concat(frames, ignore_index=True), np.concatenate(targets)
    keep = np.isfinite(y) & np.isfinite(x[FEATURES]).all(axis=1).to_numpy()
    return x[keep].reset_index(drop=True), y[keep]


def lightgbm(history: pd.DataFrame, meta: pd.DataFrame) -> pd.DataFrame:
    """One model for every series. Predicts log growth over the same month last year.

    Trees cannot predict a value above the highest one they were trained on. Growth stays
    in a steady range while sales keep rising, so growth is the safe thing to predict.
    """
    meta = meta.loc[history.columns]
    x, y = training_set(history, meta)
    levels = {c: sorted(x[c].unique()) for c in CATEGORICAL}

    def encode(frame):
        return frame.assign(**{c: pd.Categorical(frame[c], levels[c]) for c in CATEGORICAL})

    model = lgb.LGBMRegressor(
        objective="l1", n_estimators=400, learning_rate=0.03, num_leaves=31,
        min_child_samples=200, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
        random_state=7, n_jobs=-1, verbose=-1,
    ).fit(encode(x), y)

    log_y, origin, rows = np.log(history.to_numpy()), len(history) - 1, []
    for h in range(1, HORIZON + 1):
        growth = model.predict(encode(_frame(log_y, meta, history.index, origin, h)))
        rows.append(np.exp(log_y[origin + h - SEASON] + growth))
    return pd.DataFrame(rows, index=_future(history), columns=history.columns)


def forecast_all(history: pd.DataFrame, meta: pd.DataFrame) -> dict[str, pd.DataFrame]:
    out = {
        "seasonal_naive": seasonal_naive(history),
        "seasonal_naive_growth": seasonal_naive_growth(history),
        "ets": ets(history),
        "lightgbm": lightgbm(history, meta),
    }
    # The two models make different mistakes, so some of them cancel out.
    out["ets_lightgbm_average"] = (out["ets"] + out["lightgbm"]) / 2
    return out
