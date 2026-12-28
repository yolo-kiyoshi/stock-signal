"""保存済みの先行分析を一覧化し、日次更新の処理結果を集計する。"""

from collections import Counter
from datetime import date, timedelta

from sqlalchemy import and_, func, select

from stock_signal.database import (
    list_analysis_universe,
    list_positions,
    list_watchlist_items,
    load_daily_bars,
)
from stock_signal.domain.analysis import ANALYSIS_ENGINE_VERSION
from stock_signal.domain.batch import BatchItemResult
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import analysis_snapshots as snapshots
from stock_signal.persistence.schema import daily_bars, instruments, pattern_forecasts
from stock_signal.prediction.decision import (
    AVOID_RISK_MIN,
    BUY_HOLD_MIN,
    BUY_RISK_MAX,
    POLICY_VERSION,
    classify_forecast,
)
from stock_signal.prediction.forecast import VERSION
from stock_signal.prediction.opportunity import classify
from stock_signal.prediction.opportunity_store import history
from stock_signal.prediction.price_store import save_price_forecast
from stock_signal.prediction.store import load_or_create_forecast


def forecast_status(forecast: dict | None) -> str:
    """確率表示可能・検証未達・標本不足を区別する。"""
    if forecast is None:
        return "not_generated"
    statuses = {item["status"] for item in forecast.get("items", [])}
    for status in ("validated", "validation_failed", "insufficient_data"):
        if status in statuses:
            return status
    return forecast["status"]


def public_forecast(forecast: dict | None) -> dict | None:
    """画面に不要な学習パラメーターを除き、表示可能な確率だけを返す。"""
    if forecast is None:
        return None
    return {
        **{key: value for key, value in forecast.items() if key != "items"},
        "message": (
            "予測ベースの分析情報です。実績・財務に基づく既存の投資検討区分とは分けて表示します。"
            if forecast.get("message") == "研究用の先行分析です。購入候補判定には反映しません。"
            else forecast.get("message", "予測ベースの分析情報です。")
        ),
        "items": [
            {
                **{
                    key: value
                    for key, value in item.items()
                    if key not in {"model", "probabilities"}
                },
                "probabilities": item.get("probabilities")
                if item["status"] == "validated"
                else None,
            }
            for item in forecast.get("items", [])
        ],
    }


def forecast_dashboard(database_url: str) -> dict:
    """保存日足のある銘柄を母集団とし、未生成も含めて一覧にする。"""
    latest = (
        select(pattern_forecasts)
        .where(pattern_forecasts.c.version == VERSION)
        .distinct(pattern_forecasts.c.symbol, pattern_forecasts.c.provider)
        .order_by(
            pattern_forecasts.c.symbol,
            pattern_forecasts.c.provider,
            pattern_forecasts.c.as_of_date.desc(),
            pattern_forecasts.c.checked_at.desc(),
        )
        .subquery()
    )
    dates = (
        select(
            daily_bars.c.symbol,
            daily_bars.c.provider,
            func.max(daily_bars.c.retrieved_at).label("retrieved_at"),
            func.max(daily_bars.c.trade_date).label("latest_date"),
        )
        .where(daily_bars.c.symbol != "TOPIX")
        .group_by(daily_bars.c.symbol, daily_bars.c.provider)
        .subquery()
    )
    statement = (
        select(
            dates,
            instruments.c.display_name,
            latest.c.forecast_json,
            latest.c.created_at,
            latest.c.checked_at,
        )
        .select_from(
            dates.outerjoin(
                latest,
                and_(
                    dates.c.symbol == latest.c.symbol,
                    dates.c.provider == latest.c.provider,
                ),
            ).outerjoin(
                instruments,
                and_(
                    dates.c.symbol == instruments.c.symbol,
                    dates.c.provider == instruments.c.provider,
                ),
            )
        )
        .order_by(dates.c.symbol, dates.c.provider)
    )
    with get_engine(database_url).connect() as connection:
        rows = connection.execute(statement).mappings().all()
    reference_dates = {}
    for row in rows:
        provider = row["provider"]
        reference_dates[provider] = max(
            reference_dates.get(provider, row["latest_date"]), row["latest_date"]
        )
    with get_engine(database_url).connect() as conn:
        from stock_signal.prediction.value_forward import summary as forward_summary
        from stock_signal.prediction.value_store import load as load_values

        values, generated, study = (
            load_values(conn, reference_dates["jquants"])
            if "jquants" in reference_dates else ({}, None, None)
        )
        forward = (
            forward_summary(conn, reference_dates["jquants"])
            if "jquants" in reference_dates else {}
        )
        archive = {key: history(conn, key, day) for key, day in reference_dates.items()}
        data = snapshots.c.analysis_json
        fields = (
            "summary",
            "entry_strategy",
            "entry_stage",
            "bullish_divergence",
            "transition_readiness",
            "execution_stop_price",
            "expected_target_price",
            "swing_pullback",
            "research",
        )
        technical = {}
        for r in conn.execute(
            select(
                snapshots.c.symbol,
                snapshots.c.provider,
                snapshots.c.as_of_date,
                snapshots.c.action,
                snapshots.c.direction,
                *(data[k].label(k) for k in fields),
            ).where(
                snapshots.c.horizon_days == 5,
                snapshots.c.as_of_date >= date.today() - timedelta(days=4),
                func.coalesce(
                    data["research"]["financials"]["bps_reference"]["valid_until"].astext,
                    "9999-12-31",
                )
                >= date.today().isoformat(),
                data["engine_version"].astext == ANALYSIS_ENGINE_VERSION,
                func.coalesce(data["research_stale"].astext, "false") != "true",
            )
        ).mappings():
            if r["as_of_date"] == reference_dates.get(r["provider"]):
                technical[r["provider"], r["symbol"], r["as_of_date"]] = r
    items = []
    for row in rows:
        forecast = public_forecast(row["forecast_json"])
        latest_date = row["latest_date"].isoformat()
        stale = bool(
            forecast
            and (
                forecast["as_of_date"] != latest_date
                or row["retrieved_at"] > row["checked_at"]
                or row["latest_date"] < reference_dates[row["provider"]]
            )
        )
        decisions = {}
        dates, past, stats = archive[row["provider"]]
        analysis = technical.get((row["provider"], row["symbol"], row["latest_date"]))
        for h in (3, 5):
            d = classify_forecast(forecast, h, stale=stale)
            setup = next(
                (
                    s
                    for s in (forecast or {}).get("items", [])
                    if d["evaluated"]
                    and s["horizon_days"] == h
                    and s.get("name") == d["pattern_name"]
                ),
                {},
            )
            view = classify(d, setup, analysis)
            view["history"] = [
                {"date": str(dt), "grade": past.get((h, dt), {}).get(row["symbol"])} for dt in dates
            ]
            decisions[str(h)] = {**d, "view": view}
        items.append(
            {
                "symbol": row["symbol"],
                "provider": row["provider"],
                "display_name": row["display_name"] or row["symbol"],
                "latest_date": latest_date,
                "value": values.get(row["symbol"]) if (
                    generated and row["provider"] == "jquants"
                    and row["latest_date"] == reference_dates["jquants"]
                    and row["retrieved_at"] <= generated
                ) else None,
                "forecast": forecast,
                "stale": stale,
                "status": "stale" if stale else forecast_status(forecast),
                "generated_at": row["created_at"].isoformat() if row["created_at"] else None,
                "decisions": decisions,
            }
        )
    return {
        "items": items,
        "counts": dict(Counter(item["status"] for item in items)),
        "total": len(items),
        "value_forward": forward,
        "value_study": study,
        "performance": {key: value[2] for key, value in archive.items()},
        "version": VERSION,
        "decision_counts": {
            str(horizon): {
                action: sum(item["decisions"][str(horizon)]["action"] == action for item in items)
                for action in ("buy_candidate", "watch", "avoid_new_buy")
            }
            for horizon in (3, 5)
        },
        "pending_counts": {
            str(horizon): sum(not item["decisions"][str(horizon)]["evaluated"] for item in items)
            for horizon in (3, 5)
        },
        "decision_policy": {
            "version": POLICY_VERSION,
            "buy_hold_min": BUY_HOLD_MIN,
            "buy_risk_max": BUY_RISK_MAX,
            "avoid_risk_min": AVOID_RISK_MIN,
        },
    }


def update_forecasts(
    database_url: str,
    *,
    limit: int = 0,
    targets: set[tuple[str, str]] | None = None,
) -> BatchItemResult:
    """日次対象の予測を保存し、非生成と処理失敗を別々に記録する。"""
    if targets is None:
        targets = {
            (item.symbol, item.provider)
            for item in list_analysis_universe(database_url, limit=limit)
        }
        targets.update((item.symbol, item.provider) for item in list_watchlist_items(database_url))
        targets.update((item.symbol, item.provider) for item in list_positions(database_url))
    counts: Counter = Counter()
    failures = []
    saved = 0
    probability_count = 0
    for symbol, provider in sorted(targets):
        try:
            bars = load_daily_bars(database_url, symbol, provider=provider)
            if not bars:
                counts["no_data"] += 1
                continue
            save_price_forecast(database_url, bars)
            result = load_or_create_forecast(database_url, bars)
            counts[forecast_status(result)] += 1
            probability_count += sum(i["status"] == "validated" for i in result["items"])
            saved += 1
        except Exception as error:
            # 接続文字列などが例外に含まれる可能性があるため型名だけ記録する。
            failures.append({"symbol": symbol, "provider": provider, "error": type(error).__name__})
    return BatchItemResult(
        "@FORECAST",
        "pattern_forecast",
        "failed" if failures else "success",
        received=len(targets),
        upserted=saved,
        analysis_summary={
            "status_counts": dict(counts),
            "probability_count": probability_count,
            "failures": failures,
            "mode": "shadow",
        },
    )
