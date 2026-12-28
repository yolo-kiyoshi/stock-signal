"""価格位置の観測範囲、時系列境界、コストと欠測を確認する。"""

from dataclasses import replace
from decimal import Decimal

import pandas as pd
import pytest
from test_forecast_dashboard import history

from stock_signal.prediction.value import classify_pullbacks, positions
from stock_signal.prediction.value_study import measure


def sample():
    dates = pd.bdate_range("2024-01-03", periods=600)
    market = pd.Series(2000.0, index=dates)
    bar = history()[0]
    return [replace(bar, trade_date=d.date()) for d in dates], market


def test_price_position_no_future_or_short_history():
    bars, market = sample()
    bars[-100] = replace(bars[-100], high=Decimal(108))
    bars[-1] = replace(bars[-1], low=Decimal(88))
    f = positions(bars, market)
    assert f.year_position.iloc[-2] == pytest.approx(20)
    assert f.year_position.iloc[-1] == pytest.approx(60)
    assert f.d60_position.iloc[-1] == pytest.approx(1200 / 14)
    assert f.ytd_rise.iloc[-1] == pytest.approx(100 * 12 / 88)
    assert f.gap200.iloc[-1] == 0
    assert pd.isna(f.ma200.iloc[198])
    assert pd.isna(f.year_position.iloc[100])
    assert pd.isna(f.ytd_position.iloc[40])
    assert pd.isna(positions(bars[:-5] + bars[-4:], market).year_position.iloc[-1])
    with pytest.raises(ValueError):
        positions([replace(bars[0], is_adjusted=False)], market)


def test_breakdown_overrides_cheapness_and_no_range_no_signal():
    bars, market = sample()
    bars[-1] = replace(bars[-1], close=Decimal(91), low=Decimal(90), volume=2000)
    f = classify_pullbacks(positions(bars, market))
    assert f.state.iloc[-1] == "支持線崩壊"
    flat = [replace(b, high=Decimal(100), low=Decimal(100), close=Decimal(100)) for b in bars]
    missing = classify_pullbacks(positions(flat, market))
    assert pd.isna(missing.year_position.iloc[-1])
    assert missing.state.iloc[-1] == "資料不足"


def test_next_open_cost_and_boundary():
    bars, market = sample()
    bars[-5] = replace(bars[-5], open=Decimal(99))
    bars[-1] = replace(bars[-1], close=Decimal(102))
    f = classify_pullbacks(positions(bars, market))
    stats = measure(f, market.index[-6])
    assert stats["後半", 5, "全標本"][0:2] == (1, 1)
    assert stats["後半", 5, "全標本"][2] == pytest.approx(100 * 3 / 99 - 0.2)
    assert stats["後半", 5, "全標本"][3] == pytest.approx(-100 / 99)
    assert ("後半", 10, "全標本") not in stats
    assert stats["前半", 5, "全標本"][2] == pytest.approx(-0.2 * stats["前半", 5, "全標本"][0])
    f.loc[f.index[-1], "seq"] += 1
    assert ("後半", 5, "全標本") not in measure(f, market.index[-6])


def test_score_zone_and_change(database_url):
    from datetime import date

    from stock_signal.persistence.engine import get_engine
    from stock_signal.prediction.value_score import score
    from stock_signal.prediction.value_store import load, save

    row = dict(
        state="支持線反発",
        close=100,
        market=1,
        relative=2,
        ma25=99,
        ma75=95,
        ma200=90,
        d20_low=94,
        d60_low=85,
        d20_high=110,
        d60_high=115,
        d60_draw=-13,
        year_position=50,
        atr=2,
        rsi=50,
        gap25=1,
        trend=True,
        bounce=True,
        touch=True,
        financial="増収増益",
    )
    detail = score(row)
    assert detail["scores"]["押し目"] == 100
    assert detail["rr"] == pytest.approx(10 / 3)
    assert detail["zone"]["upper"] == pytest.approx(99.7)
    assert score(dict(row, state="下落継続"))["zone"] is None
    assert score(dict(row, financial="未確認"))["scores"]["押し目"] == 69
    assert score(dict(row, state="資料不足")) is None
    day = "2026-12-11"
    data = {"TEST": {day: row, "2026-12-10": dict(row, bounce=False)}}
    report = {"end": day, "results": [1]}
    save(database_url, report, data)
    save(database_url, dict(report, results=[]), data)
    with get_engine(database_url).connect() as conn:
        values, _, study = load(conn, date.fromisoformat(day))
        assert study == report
        assert values["TEST"]["detail"]["change"]["押し目"] == 31


def test_forward_freeze_cutoff_and_maturity(database_url):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from stock_signal.database import upsert_daily_bars
    from stock_signal.persistence.engine import get_engine
    from stock_signal.prediction.value_forward import band, freeze, settle, summary

    assert [band(n) for n in [0, 24, 25, 40, 55, 70, 85, 100]] == [
        "0",
        "0",
        "25",
        "40",
        "55",
        "70",
        "85",
        "85",
    ]
    start = datetime(2026, 12, 11, 18, tzinfo=ZoneInfo("Asia/Tokyo"))
    dates = [d.date() for d in pd.bdate_range("2026-12-14", periods=10)]
    bars = [
        replace(
            history()[0],
            provider="jquants",
            symbol=s,
            trade_date=d,
            open=Decimal(100),
            is_adjusted=True,
        )
        for d in dates
        for s in ["TOPIX", "TEST"]
    ]
    upsert_daily_bars(database_url, bars)
    scores = {
        "TEST": {"detail": {"scores": {"押し目": 70}}},
        "MISSING": {"detail": {"scores": {"押し目": 55}}},
    }
    with get_engine(database_url).begin() as conn:
        freeze(conn, start.date(), scores, start)
        scores["TEST"]["detail"]["scores"]["押し目"] = 85
        freeze(conn, start.date(), scores, start)
        freeze(conn, dates[0], scores, start + timedelta(days=4))
        settle(conn, dates[3])
        assert summary(conn, dates[3])["5"]["days"] == 0
        settle(conn, dates[-1])
        settle(conn, dates[-1])
        out = summary(conn, dates[-1])
        assert out["5"]["days"] == out["10"]["days"] == 1
        assert out["20"]["days"] == 0
        assert out["5"]["groups"]["押し目"]["70"] == dict(n=1, wins=0, net=-0.2, worst=-2)
        assert summary(conn, dates[4])["10"]["days"] == 0


def test_replay_matches_daily_score_and_excludes_boundary():
    import numpy as np

    from stock_signal.prediction.value_backtest import NAMES, period, replay
    from stock_signal.prediction.value_score import score

    bars, market = sample()
    bars[-5] = replace(bars[-5], open=Decimal(99))
    bars[-1] = replace(bars[-1], close=Decimal(102))
    frame = classify_pullbacks(positions(bars, market))
    matrix = replay(frame).T
    assert matrix[2, -6] == score(frame.iloc[-6].to_dict())["scores"]["押し目"]
    assert np.max(matrix[2 : 2 + len(NAMES)]) <= 69
    days, _, net, adverse = period(matrix, 5, 594, 600)
    assert days.tolist() == [594]
    assert net[0] == pytest.approx(100 * 3 / 99 - 0.2)
    assert adverse[0] == pytest.approx(-100 / 99)
    assert not len(period(matrix, 5, 594, 599)[0])
    frame.loc[frame.index[-1], "seq"] += 1
    assert not len(period(replay(frame).T, 5, 594, 600)[0])


def test_daily_weights_and_selection():
    import numpy as np

    from stock_signal.prediction.value_backtest import BASE, NAMES, choose, daily, matched, metrics

    days = np.array([0, 0, 1])
    net = np.array([2.0, 4.0, -1.0])
    bench = daily(days, net)
    selected = metrics(days, net, -abs(net), np.array([True, False, True]), bench)
    assert selected["daily"] == 0.5
    assert selected["excess"] == -0.5
    assert selected["win"] == 50
    assert choose([{BASE: 1, ("位置重視", 55): 2}, {BASE: 1}]) == BASE
    days = np.repeat(np.arange(20), 2)
    scores = np.tile([55, 60], (len(NAMES), 20))
    check = matched(days, scores, np.tile([1.0, 3.0], 20), ("押し目", 60), 5)
    assert check["gain"] == 1
    assert check["interval"] == [1, 1]
