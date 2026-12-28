"""銘柄横断学習の時系列境界・確率・分類集計を確認する。"""

from datetime import date, timedelta

import numpy as np
import pytest

from stock_signal.prediction.forecast import Sample
from stock_signal.prediction.patterns import FormingPattern
from stock_signal.prediction.research import (
    Observation,
    compare,
    evaluate,
    losses,
    select_threshold,
    split_dates,
    temperature_scale,
    train_predict,
)
from stock_signal.prediction.research_store import latest_research, save_research


def observation(index, symbol="A", outcome=0, kind="rectangle"):
    pattern = FormingPattern(kind, kind, 100, 90, 1, 1)
    return Observation(
        symbol,
        date(2020, 1, 1) + timedelta(days=index),
        date(2020, 1, 6) + timedelta(days=index),
        5,
        Sample(index, index + 5, pattern, outcome, 1),
        [float(index % 13), float(outcome)] + [0.0] * 10,
        {"net_return_percent": 1.0, "maximum_adverse_percent": -2.0},
    )


def test_shared_dates_purge_future_labels_for_all_symbols():
    rows = [observation(i, s) for i in range(100) for s in ("A", "B")]
    cal, start, end = [date(2020, 1, 1) + timedelta(days=i) for i in (40, 60, 90)]
    train, calibration, test = split_dates(rows, cal, start, end)
    assert max(r.end for r in train) < cal
    assert max(r.end for r in calibration) < start
    assert min(r.date for r in test) >= start
    assert max(r.end for r in test) < end
    assert {r.symbol for r in train} == {"A", "B"}


@pytest.mark.parametrize("temperature", [0.75, 1, 1.5, 2])
def test_temperature_returns_finite_normalized_probabilities(temperature):
    result = temperature_scale([[0.0, 0.0, 0.0, 1.0], [0.1, 0.2, 0.3, 0.4]], temperature)
    assert np.isfinite(result).all()
    assert np.all(result >= 0)
    assert np.allclose(result.sum(axis=1), 1)


def test_hold_and_risk_losses_target_actual_classification():
    rows = [observation(1, outcome=0), observation(2, outcome=2)]
    metrics = losses(rows, [[1, 0, 0, 0], [0, 0, 1, 0]])
    assert all(v == 0 for v in metrics.values())
    assert losses([], [])["brier"] is None


def test_conflicting_patterns_use_avoid_and_missing_remains_pending():
    rows = [observation(1), observation(1, kind="double_bottom"), observation(2)]
    result = evaluate(rows, [[0.8, 0.1, 0.05, 0.05], [0.1, 0.6, 0.1, 0.2], None])
    assert result["stock_dates"] == 2
    assert result["actions"] == {"buy_candidate": 0, "watch": 1, "avoid_new_buy": 1}
    assert result["coverage"] == 0.5
    assert result["buy_hold_rate"] is None
    assert result["mean_net_return_percent"] is None


@pytest.mark.parametrize("algorithm", ["logistic", "gradient_boosting"])
def test_models_train_all_four_classes_without_random_split(algorithm):
    rows = [observation(i, outcome=i % 4) for i in range(400)]
    result = train_predict(rows[:240], rows[240:320], rows[320:], algorithm)
    assert result is not None
    probabilities, temperature = result
    assert len(probabilities) == 80
    assert np.allclose(np.sum(probabilities, axis=1), 1)
    assert temperature in (0.75, 1.0, 1.5, 2.0)
    assert train_predict(rows[:10], rows[240:320], rows[320:], algorithm) is None


def test_final_period_is_not_used_for_algorithm_selection(monkeypatch):
    import stock_signal.prediction.research as research

    rows = [observation(i, outcome=i % 4) for i in range(600)]
    calls = []

    def fake_train(train, calibration, evaluation, algorithm):
        calls.append((evaluation[0].date, algorithm))
        return [[0.25] * 4 for _ in evaluation], 1.0

    monkeypatch.setattr(research, "train_predict", fake_train)
    result = compare(rows)
    assert len(calls) == 5  # 開発2期間×2モデルと、最終1モデルのみ。
    assert result["folds"][-1]["phase"] == "final"
    assert result["selected_model"] == "logistic"
    assert not result["review_ready"]


def test_research_report_is_saved_without_adoption(database_url):
    assert latest_research(database_url) == {"report": None}
    report = {"adopted": False, "groups": {}, "sample_count": 0}
    run_id = save_research(database_url, report)
    saved = latest_research(database_url)
    assert saved["id"] == run_id
    assert saved["report"] == report


def test_features_ignore_future_market_prices():
    from dataclasses import replace
    from decimal import Decimal

    from test_forecast_dashboard import history

    from stock_signal.prediction.research import features

    bars = history()
    market = [replace(b, symbol="TOPIX") for b in bars]
    pattern = FormingPattern("rectangle", "レンジ", 101, 95, 1, 0)
    expected = features(bars, pattern, market)
    future = replace(
        market[-1], trade_date=market[-1].trade_date + timedelta(days=1), close=Decimal(100000)
    )
    assert features(bars, pattern, market + [future]) == expected
    assert expected[-2] == 0
    assert features(bars, pattern, market[:-1])[-2] == 1


def test_empty_research_never_generates_fake_probabilities(database_url):
    from stock_signal.prediction.research import run_research

    report = run_research(database_url, provider="test")
    assert report["sample_count"] == 0
    assert report["groups"]["3"]["status"] == "insufficient_data"
    assert report["groups"]["5"]["folds"] == []
    assert not report["adopted"]


def test_research_api_returns_saved_report(database_url):
    from fastapi.testclient import TestClient

    from stock_signal.web.app import app

    save_research(database_url, {"adopted": False, "groups": {}})
    with TestClient(app) as client:
        result = client.get("/api/v1/forecast-research")
    assert result.status_code == 200
    assert result.json()["report"]["adopted"] is False


def test_calendar_audit_distinguishes_internal_gaps_from_late_listing():
    from stock_signal.prediction.research_audit import summarize_gaps

    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(5)]
    audit = [
        {"symbol": "A", "bars": 4, "start": str(days[0]), "end": str(days[4])},
        {"symbol": "B", "bars": 3, "start": str(days[2]), "end": str(days[4])},
    ]
    result = summarize_gaps(audit, {"A": days[:2] + days[3:], "B": days[2:]})
    assert result["missing_by_symbol"] == {"A": 1}
    assert result["changed_date_coverage"] == []


def test_grid_respects_avoid_calibration_and_entry_gaps():
    rows = [observation(i) for i in range(34)]
    rows[0].trade = None
    rows.append(observation(1, kind="double_bottom"))
    probabilities = [[0.45, 0.1, 0.05, 0.4]] * 34 + [[0.1, 0.3, 0.3, 0.3]]
    result = evaluate(rows, probabilities, grid=True)
    assert result["actions"]["avoid_new_buy"] == 1
    assert result["trade_count"] == 0
    best = select_threshold([result["grid"]] * 2)
    assert best["hold_min"] == 0.45
    assert best["risk_max"] == 0.15
    stats = evaluate(rows, probabilities, threshold=best)["optimized"]
    assert stats["candidate_count"] == 33
    assert stats["trade_count"] == 32
    assert stats["mean_net_return_percent"] == 1
    assert (
        evaluate(rows, probabilities, allowed=set(), threshold=best)["optimized"]["trade_count"]
        == 0
    )


def test_optimization_never_uses_final_returns(monkeypatch):
    import stock_signal.prediction.research as research

    rows = [observation(i, outcome=i % 4) for i in range(600)]

    def predict(train, calibration, evaluation, algorithm):
        return [[0.4, 0.1, 0.1, 0.4] for _ in evaluation], 1.0

    monkeypatch.setattr(research, "train_predict", predict)
    first = compare(rows)
    assert first["threshold"]["hold_min"] == 0.4
    final = first["folds"][-1]["models"]["logistic"]["optimized"]
    assert final["double_cost_return_percent"] == pytest.approx(0.8)
    for row in rows[480:]:
        row.trade["net_return_percent"] = -1
    second = compare(rows)
    assert first["threshold"] == second["threshold"]
    assert not second["checks"]["positive_after_cost"]
    assert second["folds"][-1]["test_count"] == 120
    for row in rows[300:360]:
        row.trade["net_return_percent"] = -1
    assert compare(rows)["threshold"] is None


@pytest.mark.parametrize(("count", "days"), [(29, 20), (40, 9)])
def test_sparse_or_concentrated_returns_are_rejected(count, days):
    grid = [{"trade_count": count, "trade_dates": days, "mean_net_return_percent": 10}]
    assert select_threshold([grid, grid]) is None
