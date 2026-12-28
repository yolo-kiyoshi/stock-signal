"""検討区分の境界と市場日をまたぐ実績の検証。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_forecast_dashboard import history

from stock_signal.database import upsert_daily_bars
from stock_signal.persistence.engine import get_engine
from stock_signal.prediction.opportunity import classify, strength
from stock_signal.prediction.opportunity_store import history as read_history
from stock_signal.prediction.opportunity_store import record


def decision(hold=0.4, risk=0.2):
    return dict(
        evaluated=True,
        hold_probability=hold,
        risk_probability=risk,
        action="watch",
        status="validated",
        reason="検証済み",
    )


@pytest.mark.parametrize(
    ("hold", "risk", "rating"),
    [
        (0.6, 0.15, "強い上昇期待"),
        (0.6, 0.2, "上昇期待"),
        (0.4, 0.2, "上昇兆候"),
        (0.3, 0.25, "形成監視"),
        (0.29, 0.25, "方向感なし"),
        (0.6, 0.4, "下落警戒"),
        (0, 0.6, "強い下落警戒"),
    ],
)
def test_strength(hold, risk, rating):
    assert strength(decision(hold, risk)) == rating


def test_risk_overrides_and_no_automatic_promotion():
    setup = dict(kind="rectangle", distance_atr=0.5)
    d = dict(decision(0.65, 0.10), action="buy_candidate")
    assert classify(d, setup, {})["grade"] == "B"
    technical = dict(
        action="buy_candidate",
        entry_stage="entry_ready",
        transition_readiness={"current_price": 100},
        execution_stop_price=95,
        expected_target_price=110,
        research={"screening_status": "candidate"},
    )
    assert classify(d, setup, technical)["grade"] == "A"
    technical["research"]["financials"] = {"status": "reviewed"}
    result = classify(d, setup, technical)
    assert result["grade"] == "S"
    assert result["rr"] == 2 and result["loss"] == 5
    assert classify(decision(0.4, 0.4), setup, technical)["grade"] == "F"
    assert classify(dict(d, evaluated=False, status="stale"), {}, technical)["grade"] == "N"
    technical["research"]["financials"]["event_status"] = "hold"
    assert classify(d, setup, technical)["grade"] == "F"


def test_distinct_watch_conditions():
    d = decision()
    assert classify(d, {}, {"entry_stage": "wait_for_pullback"})["grade"] == "C"
    assert classify(d, {}, {"bullish_divergence": True})["grade"] == "D"
    assert classify(d, {}, {"direction": "flat"})["grade"] == "E"
    assert classify(dict(d, evaluated=False, status="validation_failed"), {}, {})["grade"] == "N"


def test_archive_deduplicates_and_only_settles_completed_windows(database_url):
    first = date(2026, 10, 2)
    for i, offset in enumerate((0, 3, 4, 5)):
        day = first + timedelta(days=offset)
        upsert_daily_bars(database_url, [replace(history()[0], trade_date=day, close=Decimal(102))])

        def save(grade, day=day):
            record(
                database_url,
                [
                    dict(
                        provider="test",
                        symbol="TEST",
                        latest_date=str(day),
                        decisions={h: {"view": {"grade": grade}} for h in ("3", "5")},
                    )
                ],
            )

        save("A" if i == 2 else "B")
        save("F")
    with get_engine(database_url).connect() as conn:
        dates, archive, stats = read_history(conn, "test", day)
    assert dates[-1] == first + timedelta(days=4)
    assert archive[3, first]["TEST"] == "B"
    assert stats["5"] == {}
    group = stats["3"]["B"]
    assert group["n"] == group["wins"] == group["promoted"] == group["tracked"] == 1
    assert group["net"] == pytest.approx(1.8)
    assert group["worst"] == pytest.approx(-2)
