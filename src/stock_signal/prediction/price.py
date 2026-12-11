"""終値リターン回帰を時系列検証し、価格と校正残差による区間を生成する。"""

from collections.abc import Sequence
from datetime import date, timedelta
from hashlib import sha256
from math import ceil, exp

import exchange_calendars as calendars
import numpy as np
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from stock_signal.domain.market_data import DailyBar
from stock_signal.prediction.forecast import fingerprint, validate_history

VERSION = "price-ridge-v1"
HORIZONS = (5, 20)


def input_key(bars: Sequence[DailyBar]) -> str:
    """モデル版と全入力実績から訂正を識別する。"""
    return sha256((VERSION + fingerprint(bars)).encode()).hexdigest()


def future_dates(as_of: date, count: int) -> list[str]:
    """東証の休場日を除いた次の取引日を返す。"""
    start, end = as_of + timedelta(days=1), as_of + timedelta(days=count * 4 + 30)
    calendar = calendars.get_calendar(
        "XTKS", start=as_of - timedelta(days=10), end=end + timedelta(days=10)
    )
    return [d.date().isoformat() for d in calendar.sessions_in_range(start, end)[:count]]


def features(closes: np.ndarray, index: int) -> list[float]:
    """基準日までのリターンと変動率だけを使用する。"""
    returns = np.diff(np.log(closes[index - 20:index + 1]))
    return [float(np.log(closes[index] / closes[index - n])) for n in (1, 5, 20)] + [
        float(returns.std())
    ]


def split_indices(length: int, horizon: int) -> tuple[np.ndarray, ...]:
    """ラベル終端が次区間に入る標本を除外して60/20/20に分割する。"""
    indices = np.arange(20, length - horizon)
    first, second = int(length * 0.6), int(length * 0.8)
    return (
        indices[indices + horizon < first],
        indices[(indices >= first) & (indices + horizon < second)],
        indices[indices >= second],
    )


def price_forecast(bars: Sequence[DailyBar]) -> dict:
    """未使用期間で据置予測より誤差が小さいモデルだけ公開する。"""
    ordered = sorted(bars, key=lambda b: b.trade_date)
    validate_history(ordered)
    result = {
        "version": VERSION, "status": "insufficient_data", "items": [],
        "as_of_date": ordered[-1].trade_date.isoformat() if ordered else None,
        "base_price": float(ordered[-1].close) if ordered else None,
        "price_basis": "adjusted", "interval_level": 0.8,
    }
    if any(not b.is_adjusted for b in ordered):
        result["status"] = "unadjusted_data"
        return result
    if ordered and ordered[-1].provider != "jquants":
        result["status"] = "unsupported_market"
        return result
    if len(ordered) < 400:
        return result
    closes = np.array([float(b.close) for b in ordered])
    dates = future_dates(ordered[-1].trade_date, max(HORIZONS))
    result["trading_dates"] = dates
    for horizon in HORIZONS:
        train, calibration, test = split_indices(len(ordered), horizon)
        item = {"horizon_days": horizon, "status": "insufficient_data", "point": None}
        result["items"].append(item)
        if min(len(train), len(calibration), len(test)) < 40:
            continue
        def x(ids):
            return np.array([features(closes, int(i)) for i in ids])

        def y(ids, days=horizon):
            return np.log(closes[ids + days] / closes[ids])
        model = make_pipeline(StandardScaler(), Ridge(alpha=10.0))
        model.fit(x(train), y(train))
        residuals = np.sort(np.abs(y(calibration) - model.predict(x(calibration))))
        radius = max(1e-12, float(
            residuals[min(ceil((len(residuals) + 1) * 0.8), len(residuals)) - 1]
        ))
        errors = np.abs(y(test) - model.predict(x(test)))
        mae, baseline = float(errors.mean()), float(np.abs(y(test)).mean())
        coverage = float(np.mean(errors <= radius))
        eligible = mae < baseline and coverage >= 0.7
        item.update(status="validated" if eligible else "validation_failed", metrics={
            "train_count": len(train), "calibration_count": len(calibration),
            "test_count": len(test), "mae_log_return": mae,
            "baseline_mae_log_return": baseline, "interval_coverage": coverage,
            "trained_through": ordered[int(train[-1]) + horizon].trade_date.isoformat(),
            "calibrated_through": ordered[int(calibration[-1]) + horizon].trade_date.isoformat(),
            "tested_through": ordered[int(test[-1]) + horizon].trade_date.isoformat(),
        })
        if eligible:
            prediction = float(model.predict(x([len(ordered) - 1]))[0])
            if not np.isfinite(prediction) or max(abs(prediction - radius),
                                                  abs(prediction + radius)) > 5:
                item["status"] = "invalid_prediction"
                continue
            item["point"] = {
                "target_date": dates[horizon - 1],
                "price": float(closes[-1]) * exp(prediction),
                "lower": float(closes[-1]) * exp(prediction - radius),
                "upper": float(closes[-1]) * exp(prediction + radius),
            }
    result["status"] = (
        "ready" if any(i["point"] for i in result["items"]) else "validation_failed"
    )
    return result
