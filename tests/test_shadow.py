"""並行検証の時間境界、確率判定、精算の再現性を確認する。"""

from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from test_forecast_dashboard import history

from stock_signal.database import upsert_daily_bars
from stock_signal.prediction import shadow
from stock_signal.prediction.patterns import FormingPattern


def prediction():
    pattern = FormingPattern("rectangle", "レンジ", 102, 95, 0.5, 0.5)
    item = dict(pattern=asdict(pattern), probabilities=[0.4, 0.1, 0.05, 0.45], close="100.000000")
    return {"TEST": dict(items=[item], candidate=shadow.choose([item]))}


def test_threshold_and_avoid_priority():
    signal = prediction()["TEST"]
    assert signal["candidate"] == "rectangle"
    item = signal["items"][0]
    assert shadow.choose([dict(item, probabilities=[0.39, 0.1, 0.05, 0.46])]) is None
    assert shadow.choose([dict(item, probabilities=[0.40, 0.1, 0.06, 0.44])]) is None
    assert shadow.choose([item, dict(item, probabilities=[0.1, 0.4, 0.2, 0.3])]) is None


def test_friday_forecast_must_precede_monday_open():
    day = date(2026, 12, 11)
    assert shadow.timely(day, datetime(2026, 12, 13, 15, tzinfo=shadow.JST))
    assert not shadow.timely(day, datetime(2026, 12, 14, 9, tzinfo=shadow.JST))


def test_prospective_only_and_immutable_settlement(database_url, monkeypatch):
    day = date(2026, 12, 11)
    base = replace(history()[0], provider="jquants", trade_date=day)

    def add(offset, close=100):
        b = replace(base, trade_date=day + timedelta(days=offset), close=Decimal(close))
        upsert_daily_bars(database_url, [b, replace(b, symbol="TOPIX")])

    for i in range(-21, 1):
        add(i)

    def run(offset):
        return shadow.refresh(
            database_url, lambda: datetime(2026, 12, 11 + offset, 18, tzinfo=shadow.JST)
        )

    assert not run(4)
    monkeypatch.setattr(shadow, "predict", lambda *_: prediction())
    assert run(0)
    monkeypatch.setattr(shadow, "predict", lambda *_: {})
    assert not run(0)
    for i in range(3, 7):
        add(i)
    run(6)
    assert shadow.summary(database_url)["pending"] == 1
    assert shadow.summary(database_url)["mean_net_percent"] is None
    add(7, 102)
    run(7)
    add(7, 98)
    run(7)
    stats = shadow.summary(database_url)
    assert stats["trade_count"] == 1
    assert stats["mean_net_percent"] == pytest.approx(1.8)
    assert stats["double_cost_percent"] == pytest.approx(1.6)


def test_gap_and_missing_prices_do_not_create_fictitious_trades():
    bars = history()[:6]
    bars[0] = replace(bars[0], close=Decimal("100.000000"))
    dates = [b.trade_date for b in bars]

    def result():
        return shadow.settle(prediction(), dates, lambda _: bars)["TEST"]

    bars[2] = replace(bars[2], open=Decimal(90), low=Decimal(89))
    assert result()["trade"]["net_return_percent"] == pytest.approx(-10.2)
    bars[1] = bars[2] = replace(bars[2], open=Decimal(94))
    bars[1] = replace(bars[1], trade_date=dates[1])
    assert result()["status"] == "no_entry"
    bars.pop()
    assert result()["status"] == "data_gap"
