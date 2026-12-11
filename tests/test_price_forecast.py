"""価格換算、未来情報遮断、休日、履歴保存と非表示条件を検証する。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from math import exp

import numpy as np
import pytest
from sqlalchemy import func, select

from stock_signal.domain.market_data import DailyBar
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import price_forecasts
from stock_signal.prediction.price import (
    features,
    future_dates,
    price_forecast,
    split_indices,
)
from stock_signal.prediction.price_store import read_price_forecast, save_price_forecast


def history(count=600, drift=0.001):
    return [DailyBar(
        symbol="7203", provider="jquants", trade_date=date(2023, 1, 1) + timedelta(days=i),
        open=Decimal(str(100 * exp(drift * i))),
        high=Decimal(str(101 * exp(drift * i))),
        low=Decimal(str(99 * exp(drift * i))),
        close=Decimal(str(100 * exp(drift * i))), volume=1000, is_adjusted=True,
    ) for i in range(count)]


def test_splits_purge_future_labels():
    for horizon in (5, 20):
        train, calibration, test = split_indices(600, horizon)
        assert train[-1] + horizon < calibration[0]
        assert calibration[-1] + horizon < test[0]
        assert test[-1] + horizon < 600


def test_features_never_read_future():
    closes = np.arange(1, 101, dtype=float)
    before = features(closes, 40)
    closes[41:] *= 100
    assert features(closes, 40) == before


def test_future_dates_skip_year_end_and_new_year():
    assert future_dates(date(2026, 12, 30), 2) == ["2027-01-04", "2027-01-05"]


def test_no_fabricated_values():
    assert price_forecast([])["items"] == []
    assert price_forecast(history(50))["status"] == "insufficient_data"
    bars = history()
    assert price_forecast([replace(b, is_adjusted=False) for b in bars])["status"] == (
        "unadjusted_data"
    )
    assert price_forecast([replace(b, provider="alpha_vantage") for b in bars])["status"] == (
        "unsupported_market"
    )


def test_constant_price_fails_baseline_gate():
    result = price_forecast(history(drift=0))
    assert result["status"] == "validation_failed"
    assert all(i["point"] is None for i in result["items"])


def test_validated_price_conversion_and_interval():
    bars = history()
    result = price_forecast(bars)
    assert result["status"] == "ready"
    for item in result["items"]:
        point = item["point"]
        assert point is not None
        assert point["price"] == pytest.approx(float(bars[-1].close) * exp(
            0.001 * item["horizon_days"]
        ))
        assert 0 < point["lower"] <= point["price"] <= point["upper"]
        assert item["metrics"]["mae_log_return"] < item["metrics"]["baseline_mae_log_return"]
        assert 0 <= item["metrics"]["interval_coverage"] <= 1


def test_duplicate_dates_rejected():
    bars = history(50)
    with pytest.raises(ValueError, match="重複"):
        price_forecast(bars + bars[-1:])


def test_storage_reuses_version_and_keeps_history(database_url):
    bars = history(50)
    assert read_price_forecast(database_url, bars)["status"] == "not_generated"
    first = save_price_forecast(database_url, bars)
    assert save_price_forecast(database_url, bars) == first
    assert read_price_forecast(database_url, bars)["generated_at"]
    changed = bars[:-1] + [replace(bars[-1], volume=1234)]
    assert read_price_forecast(database_url, changed)["status"] == "not_generated"
    save_price_forecast(database_url, changed)
    with get_engine(database_url).connect() as connection:
        assert connection.scalar(select(func.count()).select_from(price_forecasts)) == 2
    assert read_price_forecast(database_url, bars)["status"] == first["status"]


def test_chart_api_reads_saved_result_without_generating(database_url, monkeypatch):
    import importlib

    app_module = importlib.import_module("stock_signal.web.app")
    bars = history(60)
    monkeypatch.setattr(app_module, "load_daily_bars", lambda *args, **kwargs: bars)
    assert app_module.daily_bars("7203", provider="jquants")["price_forecast"]["status"] == (
        "not_generated"
    )
    save_price_forecast(database_url, bars)
    response = app_module.daily_bars("7203", provider="jquants")
    assert response["price_forecast"]["as_of_date"] == bars[-1].trade_date.isoformat()
    historical = app_module.daily_bars("7203", provider="jquants", to_date=bars[-5].trade_date)
    assert historical["price_forecast"]["status"] == "not_generated"
    save_price_forecast(database_url, bars[:-4])
    historical = app_module.daily_bars("7203", provider="jquants", to_date=bars[-5].trade_date)
    assert historical["price_forecast"]["as_of_date"] == bars[-5].trade_date.isoformat()
