"""予測一覧・比較表示・日次生成の保存契約を検証する。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from stock_signal.cli import main
from stock_signal.database import upsert_daily_bars
from stock_signal.domain.market_data import DailyBar
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import pattern_forecast_studies, pattern_forecasts
from stock_signal.prediction.dashboard import forecast_dashboard, public_forecast, update_forecasts
from stock_signal.prediction.store import load_or_create_forecast
from stock_signal.prediction.study_store import latest_study, save_study
from stock_signal.web.app import app


def history(symbol="TEST"):
    return [
        DailyBar(
            symbol=symbol,
            provider="test",
            trade_date=date(2025, 1, 1) + timedelta(days=i),
            open=Decimal(100),
            high=Decimal(102),
            low=Decimal(98),
            close=Decimal(100),
            volume=1000,
            is_adjusted=True,
        )
        for i in range(60)
    ]


def test_dashboard_missing_insufficient_stale_and_rechecked(database_url):
    bars = history()
    upsert_daily_bars(database_url, bars)
    assert forecast_dashboard(database_url)["counts"] == {"not_generated": 1}
    update_forecasts(database_url, targets={("TEST", "test")})
    dashboard = forecast_dashboard(database_url)
    assert dashboard["counts"] == {"insufficient_data": 1}
    assert all(i["probabilities"] is None for i in dashboard["items"][0]["forecast"]["items"])
    assert "model" not in dashboard["items"][0]["forecast"]["items"][0]
    # 同じ日付でも再取得後は最新の入力との照合を要求する。
    with get_engine(database_url).begin() as connection:
        connection.execute(update(pattern_forecasts).values(checked_at=date(2020, 1, 1)))
    assert forecast_dashboard(database_url)["counts"] == {"stale": 1}
    update_forecasts(database_url, targets={("TEST", "test")})
    assert forecast_dashboard(database_url)["counts"] == {"insufficient_data": 1}


def test_no_setup_and_current_date_are_not_fabricated(database_url):
    bars = history()
    bars[-1] = replace(bars[-1], close=Decimal(110), high=Decimal(111))
    upsert_daily_bars(database_url, bars)
    load_or_create_forecast(database_url, bars)
    with TestClient(app) as client:
        response = client.get("/api/v1/pattern-forecasts")
    assert response.status_code == 200
    data = response.json()
    assert data["counts"] == {"no_setup": 1}
    assert data["items"][0]["forecast"]["items"] == []
    assert data["items"][0]["latest_date"] == bars[-1].trade_date.isoformat()


def test_non_validated_probabilities_are_removed_from_public_response():
    payload = public_forecast(
        {
            "status": "forming",
            "items": [
                {
                    "status": "validation_failed",
                    "model": {"prior": [1, 0, 0, 0]},
                    "probabilities": {"held_breakout": 1},
                }
            ],
        }
    )
    assert payload["items"][0]["probabilities"] is None
    assert "model" not in payload["items"][0]


def test_study_api_stores_reuses_and_marks_input_changes(database_url):
    upsert_daily_bars(database_url, history())
    with TestClient(app) as client:
        url = "/api/v1/instruments/TEST/pattern-forecast-study?provider=test"
        assert client.get(url).json()["report"] is None
        created = client.post(url)
        assert created.status_code == 200
        report = created.json()["report"]
        assert all(g["forecast_count"] == 0 for g in report["groups"])
        assert all(
            g["strategies"]["forming_with_forecast"]["mean_net_return_percent"] is None
            for g in report["groups"]
        )
        assert client.post(url).json() == created.json()
        assert client.get(url).json() == created.json()
        assert client.post(url + "&cost_bps=-1").status_code == 422
    with get_engine(database_url).connect() as connection:
        assert connection.scalar(select(func.count()).select_from(pattern_forecast_studies)) == 1
    upsert_daily_bars(database_url, [replace(history()[-1], volume=2000)])
    assert latest_study(database_url, "TEST", "test")["stale"] is True
    assert save_study(database_url, "TEST", "test")["stale"] is False


def test_forecast_update_isolates_failed_symbol(database_url, monkeypatch):
    import stock_signal.prediction.dashboard as module

    original = module.load_or_create_forecast
    for symbol in ("GOOD", "BAD"):
        upsert_daily_bars(database_url, history(symbol))

    def fail_one(url, bars):
        if bars[0].symbol == "BAD":
            raise ValueError("秘密情報を含む可能性のある内部例外")
        return original(url, bars)

    monkeypatch.setattr(module, "load_or_create_forecast", fail_one)
    result = update_forecasts(database_url, targets={("GOOD", "test"), ("BAD", "test")})
    assert result.status == "failed"
    assert result.upserted == 1
    assert result.analysis_summary["failures"] == [
        {"symbol": "BAD", "provider": "test", "error": "ValueError"},
    ]


def test_update_cli_saves_forecast(database_url, capsys):
    upsert_daily_bars(database_url, history())
    assert main(["pattern-forecast-update", "TEST", "--provider", "test"]) == 0
    assert '"@FORECAST"' in capsys.readouterr().out
    assert forecast_dashboard(database_url)["counts"] == {"insufficient_data": 1}
