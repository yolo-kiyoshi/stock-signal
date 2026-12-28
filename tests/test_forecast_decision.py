"""予測区分の境界・未評価・時系列の取り違えを検証する。"""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import update
from test_forecast_dashboard import history

from stock_signal.database import upsert_daily_bars
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import pattern_forecasts
from stock_signal.prediction.dashboard import forecast_dashboard
from stock_signal.prediction.decision import classify_forecast
from stock_signal.prediction.forecast import OUTCOMES, Sample
from stock_signal.prediction.patterns import FormingPattern
from stock_signal.prediction.store import load_or_create_forecast


def item(values=(0.65, 0.05, 0.05, 0.25), horizon=5, kind="rectangle"):
    return {
        "horizon_days": horizon,
        "kind": kind,
        "name": kind,
        "status": "validated",
        "metrics": {"hold_calibration_error": 0.1, "risk_calibration_error": 0.1},
        "probabilities": dict(zip(OUTCOMES, values, strict=True)),
    }


def payload(*items):
    return {"status": "forming", "items": list(items)}


@pytest.mark.parametrize(
    ("values", "action"),
    [
        ((0.60, 0.10, 0.10, 0.20), "buy_candidate"),
        ((0.599, 0.10, 0.10, 0.201), "watch"),
        ((0.60, 0.101, 0.10, 0.199), "watch"),
        ((0.10, 0.30, 0.30, 0.30), "avoid_new_buy"),
        ((0.10, 0.299, 0.30, 0.301), "watch"),
        ((0.01, 0.01, 0.01, 0.97), "watch"),
        ((0.30, 0.50, 0.10, 0.10), "avoid_new_buy"),
    ],
)
def test_probability_boundaries_and_failed_breakout_is_not_purchase_evidence(values, action):
    result = classify_forecast(payload(item(values)), 5)
    assert result["action"] == action
    assert result["evaluated"] is True
    assert result["hold_probability"] == values[0]
    assert result["risk_probability"] == pytest.approx(values[1] + values[2])


@pytest.mark.parametrize(
    "values",
    [
        (float("nan"), 0, 0, 1),
        (float("inf"), 0, 0, 1),
        (-0.1, 0.1, 0, 1),
        (1.1, 0, 0, 0),
        (0.8, 0.3, 0, 0),
        (True, 0, 0, 0),
        (None, 0, 0, 1),
    ],
)
def test_invalid_probabilities_never_create_a_candidate(values):
    result = classify_forecast(payload(item(values)), 5)
    assert result["action"] == "watch"
    assert result["evaluated"] is False
    assert result["hold_probability"] is None
    assert result["risk_probability"] is None


def test_risk_overrides_conflicting_pattern_and_horizons_stay_separate():
    positive = item()
    negative = item((0.1, 0.35, 0.35, 0.2), kind="double_bottom")
    assert classify_forecast(payload(positive, negative), 5)["action"] == "avoid_new_buy"
    assert classify_forecast(payload(negative, positive), 5)["action"] == "avoid_new_buy"
    separate = payload(positive, {**negative, "horizon_days": 3})
    assert classify_forecast(separate, 5)["action"] == "buy_candidate"
    assert classify_forecast(separate, 3)["action"] == "avoid_new_buy"
    assert classify_forecast(payload(positive), 3)["evaluated"] is False


@pytest.mark.parametrize("status", ["insufficient_data", "validation_failed"])
def test_unvalidated_or_stale_forecast_never_inherits_positive_numbers(status):
    source = payload({**item(), "status": status})
    original = deepcopy(source)
    result = classify_forecast(source, 5)
    assert result["action"] == "watch"
    assert result["evaluated"] is False
    assert result["hold_probability"] is None
    assert source == original
    assert classify_forecast(payload(item()), 5, stale=True)["evaluated"] is False
    assert classify_forecast(None, 5)["action"] == "watch"
    assert classify_forecast({"status": "no_setup", "items": []}, 5)["evaluated"] is False


def test_dashboard_counts_match_period_specific_classifications(database_url):
    for symbol, items in [
        ("BUY", [item()]),
        ("AVOID", [item((0.1, 0.3, 0.3, 0.3))]),
        ("WAIT", []),
    ]:
        bars = history(symbol)
        upsert_daily_bars(database_url, bars)
        stored = load_or_create_forecast(database_url, bars)
        with get_engine(database_url).begin() as connection:
            connection.execute(
                update(pattern_forecasts)
                .where(
                    pattern_forecasts.c.input_hash == stored["input_hash"],
                )
                .values(forecast_json={**stored, "status": "forming", "items": items})
            )
    result = forecast_dashboard(database_url)
    assert result["decision_counts"]["5"] == {"buy_candidate": 1, "watch": 1, "avoid_new_buy": 1}
    assert result["decision_counts"]["3"] == {"buy_candidate": 0, "watch": 3, "avoid_new_buy": 0}
    assert result["pending_counts"] == {"3": 3, "5": 1}
    assert all(
        sum(counts.values()) == result["total"] for counts in result["decision_counts"].values()
    )
    old = history("BUY")
    newer = [replace(b, trade_date=b.trade_date + timedelta(days=1)) for b in history("NEW")]
    upsert_daily_bars(database_url, newer)
    assert old[-1].trade_date < newer[-1].trade_date
    result = forecast_dashboard(database_url)
    buy = next(row for row in result["items"] if row["symbol"] == "BUY")
    assert buy["decisions"]["5"]["action"] == "watch"
    assert buy["decisions"]["5"]["status"] == "stale"


def test_comparison_uses_the_same_maintenance_rule(monkeypatch):
    import stock_signal.prediction.study as module

    pattern = FormingPattern("rectangle", "レンジ", 102, 95, 1, 1)
    monkeypatch.setattr(
        module, "build_samples", lambda bars, h: [Sample(39, 39 + h, pattern, 1, 1)]
    )
    metrics = {"eligible": True, **item()["metrics"]}
    monkeypatch.setattr(module, "fit", lambda samples: ({"model": True}, metrics, []))
    monkeypatch.setattr(module, "distribution", lambda model, setup: [0.3, 0.5, 0.1, 0.1])
    report = module.walk_forward_study(history())
    assert all(group["alert_count"] == 0 for group in report["groups"])
    monkeypatch.setattr(module, "distribution", lambda model, setup: [0.65, 0.05, 0.05, 0.25])
    report = module.walk_forward_study(history())
    rectangle = [g for g in report["groups"] if g["pattern"] == "rectangle"]
    assert all(g["alert_count"] == 1 and g["false_positive_rate"] == 1 for g in rectangle)
    assert report["signal_target"] == "held_breakout"


def test_purchase_requires_calibration_for_both_decision_targets():
    prediction = item((0.60, 0.14, 0.06, 0.20))
    prediction["metrics"] = {"hold_calibration_error": 0.15, "risk_calibration_error": 0.15}
    assert classify_forecast(payload(prediction), 5)["action"] == "buy_candidate"
    for key in prediction["metrics"]:
        altered = deepcopy(prediction)
        altered["metrics"][key] = 0.151
        assert classify_forecast(payload(altered), 5)["action"] == "watch"
    del prediction["metrics"]
    assert classify_forecast(payload(prediction), 5)["action"] == "watch"
