"""先行分析の未来情報遮断・確率・金融計算・保存契約を検証する。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from stock_signal.analysis.service import AnalysisService
from stock_signal.cli import main
from stock_signal.database import upsert_daily_bars
from stock_signal.domain.market_data import DailyBar
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import pattern_forecasts
from stock_signal.prediction.forecast import (
    Sample,
    build_samples,
    calibration_error,
    chronological_split,
    distribution,
    fit,
    forecast,
    frequencies,
    label,
)
from stock_signal.prediction.patterns import FormingPattern, forming_patterns
from stock_signal.prediction.store import load_or_create_forecast
from stock_signal.prediction.study import trade_outcome, walk_forward_study
from stock_signal.web.app import _serialize_analysis


def bars(prices):
    return [
        DailyBar(
            symbol="TEST",
            provider="test",
            trade_date=date(2024, 1, 1) + timedelta(days=i),
            open=Decimal(str(p)),
            high=Decimal(str(p + 1)),
            low=Decimal(str(p - 1)),
            close=Decimal(str(p)),
            volume=1000,
            is_adjusted=True,
        )
        for i, p in enumerate(prices)
    ]


def setup():
    return FormingPattern("rectangle", "レンジ上抜け", 102, 95, 0.5, 0.5)


def training_samples():
    return [
        Sample(
            i * 6,
            i * 6 + 5,
            replace(setup(), momentum_atr=1 if i % 2 else -1),
            0 if i % 2 else 3,
            2 if i % 2 else None,
        )
        for i in range(100)
    ]


def test_forming_range_is_not_completed_breakout():
    history = bars([100 + (i % 4 < 2) for i in range(70)])
    assert forming_patterns(history)[0].kind == "rectangle"
    completed = history[:-1] + [replace(history[-1], close=Decimal(110), high=Decimal(111))]
    assert not forming_patterns(completed)


@pytest.mark.parametrize(
    ("prices", "outcome", "day"),
    [
        ([101, 103, 104], 0, 2),
        ([103, 101, 100], 1, 1),
        ([94, 103, 104], 2, None),
        ([100, 101, 100], 3, None),
        ([103, 94, 104], 1, 1),
    ],
)
def test_event_labels(prices, outcome, day):
    assert label(setup(), bars(prices)) == (outcome, day)


def test_same_bar_stop_precedes_close_breakout():
    future = [replace(bars([104])[0], low=Decimal(94))]
    assert label(setup(), future) == (2, None)


def test_double_bottom_requires_confirmed_trough_and_no_previous_breakout():
    prices = [120 - i * 0.5 for i in range(20)] + [
        110,
        108,
        106,
        103,
        100,
        103,
        106,
        108,
        110,
        108,
        106,
        104,
        102,
        101,
        100.5,
        103,
        106,
        108,
        109,
        109,
    ]
    history = bars(prices)
    assert any(p.kind == "double_bottom" for p in forming_patterns(history))
    history[-3] = replace(history[-3], close=Decimal(114), high=Decimal(115))
    assert not any(p.kind == "double_bottom" for p in forming_patterns(history))


def test_split_purges_future_labels_and_model_never_trains_on_test():
    samples = training_samples()
    train, calibration, test = chronological_split(samples)
    assert max(s.end for s in train) < min(s.index for s in calibration)
    assert max(s.end for s in calibration) < min(s.index for s in test)
    model, metrics, _ = fit(samples)
    changed = [replace(s, outcome=2) if s in test else s for s in samples]
    altered, _, _ = fit(changed)
    assert model == altered
    assert metrics["eligible"] is True
    probabilities = distribution(model, setup())
    assert sum(probabilities) == pytest.approx(1)
    assert all(0 <= p <= 1 for p in probabilities)


def test_no_probability_without_training_or_validation():
    with pytest.raises(ValueError):
        frequencies([])
    history = bars([100 + (i % 4 < 2) for i in range(70)])
    result = forecast(history)
    assert len(result["items"]) == 2
    assert all(item["probabilities"] is None for item in result["items"])
    assert all(item["status"] == "insufficient_data" for item in result["items"])
    assert forecast([])["status"] == "insufficient_data"
    assert forecast([replace(b, is_adjusted=False) for b in history])["items"] == []


def test_generated_samples_are_prefix_invariant_and_not_overlapping():
    history = bars([100 + (i % 4 < 2) for i in range(140)])
    original = build_samples(history[:100], 5)
    changed = history[:100] + [replace(b, close=Decimal(200)) for b in history[100:]]
    assert original == [s for s in build_samples(changed, 5) if s.end < 100]
    assert all(b.index - a.index >= 5 for a, b in zip(original, original[1:], strict=False))


def test_gap_stop_and_cost_are_used_and_entry_below_stop_is_skipped():
    path = bars([100, 90, 110])
    result = trade_outcome(path, 95, 20)
    assert result["net_return_percent"] == pytest.approx(-10.2)
    assert result["maximum_adverse_percent"] == pytest.approx(-10)
    assert trade_outcome(bars([90]), 95, 20) is None
    assert trade_outcome(bars([100, 104]), 95, 20)["net_return_percent"] == pytest.approx(3.8)


def test_forecast_is_saved_reused_and_price_correction_creates_version(database_url):
    history = bars([100 + (i % 4 < 2) for i in range(70)])
    result = load_or_create_forecast(database_url, history)
    assert result == load_or_create_forecast(database_url, history)
    changed = history[:-1] + [replace(history[-1], volume=2000)]
    assert load_or_create_forecast(database_url, changed)["input_hash"] != result["input_hash"]
    with get_engine(database_url).connect() as connection:
        assert connection.scalar(select(func.count()).select_from(pattern_forecasts)) == 2


def test_service_api_keeps_existing_decision_and_adds_forecast(database_url):
    history = bars([100 + (i % 4 < 2) for i in range(70)])
    upsert_daily_bars(database_url, history)
    service = AnalysisService(database_url)
    result = service.analyze_symbol("TEST", 5, "test")
    assert result.pattern_forecast is not None
    payload = _serialize_analysis(result, "テスト")
    assert payload["pattern_forecast"]["mode"] == "shadow"
    assert payload["score_is_probability"] is False
    direct = service.engine.analyze("TEST", history, 5)
    assert direct.investment_decision.action == result.investment_decision.action


def test_study_reports_missing_predictions_without_fabrication():
    report = walk_forward_study(bars([100 + (i % 4 < 2) for i in range(50)]))
    assert len(report["groups"]) == 4
    assert all(group["breakout_brier"] is None for group in report["groups"])
    assert all(group["forecast_count"] == 0 for group in report["groups"])
    with pytest.raises(ValueError):
        walk_forward_study([], cost_bps=-1)


def test_study_cli_without_data(capsys):
    assert main(["pattern-forecast-study", "MISSING", "--provider", "test"]) == 2
    assert "日足データがありません" in capsys.readouterr().out


def test_validated_forecast_and_failed_validation_hides_probabilities(monkeypatch):
    import stock_signal.prediction.forecast as module

    history = bars([100 + (i % 4 < 2) for i in range(650)])
    samples = training_samples()
    monkeypatch.setattr(module, "build_samples", lambda *_: samples)
    result = forecast(history)
    assert all(item["status"] == "validated" for item in result["items"])
    assert all(sum(item["probabilities"].values()) == pytest.approx(1) for item in result["items"])
    samples[:] = [replace(s, outcome=2) if s.index >= 480 else s for s in samples]
    rejected = forecast(history)
    assert all(item["status"] == "validation_failed" for item in rejected["items"])
    assert all(item["probabilities"] is None for item in rejected["items"])


def test_invalid_input_is_not_used_for_probabilities():
    with pytest.raises(ValueError, match="日付の重複"):
        forecast(bars([100]) * 2)
    with pytest.raises(ValueError, match="有限"):
        forecast([replace(bars([100])[0], close=Decimal("NaN"))])
    with pytest.raises(ValueError, match="整合"):
        forecast([replace(bars([100])[0], close=Decimal(150))])
    with pytest.raises(ValueError, match="調整済み"):
        walk_forward_study([replace(bars([100])[0], is_adjusted=False)])


def test_calibration_boundary_counted_once():
    assert calibration_error([0.6, 1.0], [False, True]) == pytest.approx(0.3)


def test_three_day_samples_use_non_overlapping_three_day_windows(monkeypatch):
    monkeypatch.setattr("stock_signal.prediction.forecast.forming_patterns", lambda _: [setup()])
    samples = build_samples(bars([100] * 49), 3)
    assert [s.index for s in samples] == [39, 42, 45]
