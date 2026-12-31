"""財務・イベント・資金制約を価格方向とは別に統合する。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property

from stock_signal.database import get_instruments_by_symbols, list_positions, load_daily_bars
from stock_signal.domain.analysis import AnalysisResult, EntryStage, InvestmentAction
from stock_signal.fundamentals import evaluate_financials, growth_pullback_eligible
from stock_signal.light_history import market_comparisons
from stock_signal.portfolio_risk import calculate_size, paired_risk
from stock_signal.research_store import financial_sync_state, load_disclosures, load_risk_settings


class ResearchInputs:
    """一回の分析要求内で共通データを共有する。要求間で古い保有を保持しない。"""

    def __init__(self, database_url: str):
        self.database_url = database_url
        self._bars = {}
        self._comparisons: dict[date, dict[str, dict]] = {}

    def comparison(self, symbol: str, day: date) -> dict:
        if day not in self._comparisons:
            self._comparisons[day] = market_comparisons(self.database_url, day)
        return self._comparisons[day].get(symbol, {})

    @cached_property
    def settings(self):
        return load_risk_settings(self.database_url)

    @cached_property
    def holdings(self):
        return list_positions(self.database_url)

    def bars(self, symbol, provider):
        key = (symbol, provider)
        if key not in self._bars:
            self._bars[key] = load_daily_bars(self.database_url, symbol, provider=provider)
        return self._bars[key]


def assess_financials(database_url: str, symbol: str, bars: list, *,
                      provider: str | None = "jquants") -> dict:
    """画面分析と手動確認で同じ財務・BPS判定を使用する。"""
    from stock_signal.bps import bps_limits
    from stock_signal.research_store import load_bps_review

    decision_date = date.today()
    as_of = bars[-1].trade_date if bars else decision_date
    raw_price = (bars[-1].raw_close or (
        bars[-1].close if not bars[-1].is_adjusted else None
    )) if bars else None
    limits = bps_limits()
    records = (
        load_disclosures(database_url, symbol, decision_date + timedelta(days=1))
        if provider == "jquants"
        else []
    )
    reports = [
        r
        for r in records
        if "FinancialStatements" in r["DocType"] and r["DiscDate"] < decision_date.isoformat()
    ]
    report = max(
        reports,
        key=lambda r: (r.get("CurPerEn", ""), r["DiscDate"], r.get("DiscTime", ""), r["DiscNo"]),
        default={},
    )
    report_date = report.get("CurPerEn", as_of.isoformat())
    split = any(
        b.adjustment_factor is not None and b.adjustment_factor != 1
        for b in bars
        if b.trade_date.isoformat() > report_date
    )
    financials = evaluate_financials(
        records, decision_date, float(raw_price) if raw_price else None, split_since_report=split,
        capital_events=[f"{b.trade_date.isoformat()}:{b.adjustment_factor}" for b in bars
                        if b.adjustment_factor is not None and b.adjustment_factor != 1],
        coverage_start=(bars[0].trade_date if bars and all(
            b.adjustment_factor is not None for b in bars
        ) else None),
        bps_review=load_bps_review(database_url, symbol) if provider == "jquants" else None,
        bps_max_age_days=limits[0], bps_review_max_age_days=limits[1],
    )
    if any(r["DiscDate"] == decision_date.isoformat() for r in records):
        financials["event_status"] = "hold"
        financials["events"].append(
            "本日の財務開示があります。日次判定への反映前に内容確認が必要です"
        )
    financials["sync"] = financial_sync_state(database_url, symbol)
    if financials["sync"]["status"] != "success":
        if financials["status"] == "reviewed":
            financials["status"] = "partial"
        financials["cautions"].append("財務の同期が未完了・失敗または4日超未更新です")
        financials["issues"].insert(
            0,
            {
                "category": "data_pending",
                "message": "財務データの取得が未完了・失敗または4日超未更新です。"
                "財務データを再取得してください",
            },
        )
    return financials


def enrich_analysis(
    database_url: str,
    result: AnalysisResult,
    bars: list,
    *,
    provider: str | None,
    inputs: ResearchInputs | None = None,
    technical_action: str | None = None,
) -> AnalysisResult:
    """現在の分析に制約を加える。既存の過去検証へ現在保有を混入させない。"""
    if not bars:
        return result
    as_of = bars[-1].trade_date
    raw_price = bars[-1].raw_close or (bars[-1].close if not bars[-1].is_adjusted else None)
    financials = assess_financials(database_url, result.symbol, bars, provider=provider)
    decision = result.investment_decision
    technical_action = technical_action or (
        decision.action.value if decision else "insufficient_data"
    )
    reasons = []
    growth = bool(decision and decision.entry_strategy == "growth_pullback")
    if growth and not growth_pullback_eligible(financials):
        reasons.append("業績改善型の直近30日以内の営業利益予想上方修正・増益・加速が未確認です")
    if result.horizon_days == 20 and financials["status"] != "reviewed":
        reasons.extend(issue["message"] for issue in financials["issues"])
        reasons.extend(financials["cautions"] if financials["status"] == "caution" else [])
        if not reasons:
            reasons.append("中期押し目の企業品質・業績・評価倍率の確認が完了していません")
    if financials["event_status"] == "hold":
        reasons.extend(financials["events"])
    if (date.today() - as_of).days > 4:
        reasons.append("株価が4暦日を超えて古いため最新の分析には使えません")
    if decision and reasons:
        decision = replace(
            decision,
            action=(
                InvestmentAction.WATCH
                if decision.action == InvestmentAction.BUY_CANDIDATE
                else decision.action
            ),
            entry_stage=(
                EntryStage.NOT_APPLICABLE
                if decision.action == InvestmentAction.BUY_CANDIDATE
                else decision.entry_stage
            ),
            summary=(
                "追加確認が必要です。" + "。".join(reasons)
                if decision.action == InvestmentAction.BUY_CANDIDATE
                else decision.summary
            ),
            cautions=decision.cautions + tuple(reasons),
        )
    elif growth and decision and decision.action == InvestmentAction.BUY_CANDIDATE:
        metrics = financials["metrics"]
        decision = replace(
            decision,
            summary="業績改善型押し目：営業利益予想の上方修正・増益加速と25日線反発を確認しました",
            reasons=decision.reasons + (
                f"営業利益予想の修正率{metrics['forecast_op_revision_percent']:+.2f}%、"
                f"営業利益の前年同期比の変化{metrics['op_acceleration_pp']:+.2f}ポイント",
            ),
        )
    inputs = inputs or ResearchInputs(database_url)
    comparison = inputs.comparison(result.symbol, as_of) if provider == "jquants" else {}
    window = 60 if result.horizon_days == 20 else 20
    sector_metrics = comparison.get("sectors", {}).get(window)
    settings = inputs.settings
    holdings = inputs.holdings
    instruments = get_instruments_by_symbols(database_url, [result.symbol], provider or "jquants")
    sector = instruments[0].sector_33_code if instruments else None
    complete = bool(sector and raw_price and (date.today() - as_of).days <= 4)
    symbol_value, sector_value, total_value = Decimal(0), Decimal(0), Decimal(0)
    correlations = []
    for position in holdings:
        history = inputs.bars(position.symbol, position.provider)
        current = [b for b in history if b.trade_date <= as_of]
        last = current[-1] if current else None
        price = last.raw_close if last else None
        if price is None or not position.sector_33_code or (as_of - last.trade_date).days > 4:
            complete = False
            continue
        value = price * position.quantity
        total_value += value
        if position.symbol == result.symbol and position.provider == provider:
            symbol_value += value
        if position.sector_33_code == sector:
            sector_value += value
        if position.symbol != result.symbol or position.provider != provider:
            correlations.append({"symbol": position.symbol, **paired_risk(bars, history, as_of)})
    if settings and total_value + Decimal(settings["cash_balance"]) > Decimal(
        settings["total_capital"]
    ):
        complete = False
    # テクニカルの調整済み損切り水準を、最新の実価格の基準へ戻す。
    stop = (
        Decimal(str(decision.execution_stop_price)) * raw_price / bars[-1].close
        if decision and decision.execution_stop_price and raw_price
        else None
    )
    sizing = calculate_size(
        settings,
        price=raw_price,
        stop=stop,
        symbol_value=symbol_value,
        sector_value=sector_value,
        valuation_complete=complete,
        eligible=bool(decision and decision.action == InvestmentAction.BUY_CANDIDATE),
    )
    sizing["symbol_value"] = str(symbol_value)
    sizing["sector_value"] = str(sector_value)
    sizing["valuation_complete"] = complete
    sizing["correlations"] = correlations
    sizing["topix_risk"] = paired_risk(bars, inputs.bars("TOPIX", "jquants"), as_of)
    if any(r["correlation"] is not None and r["correlation"] >= 0.8 for r in correlations):
        sizing["cautions"].append("保有銘柄との相関が0.8以上です。分散効果は限定的です")
    if (
        settings
        and sizing["max_shares"] in (None, 0)
        and decision
        and decision.action == InvestmentAction.BUY_CANDIDATE
    ):
        decision = replace(
            decision,
            action=InvestmentAction.WATCH,
            entry_stage=EntryStage.NOT_APPLICABLE,
            summary="資金・保有リスクの制約により新規購入候補を保留しています",
            cautions=decision.cautions + tuple(sizing["cautions"]),
        )
    screening_status = "conditions_not_met"
    if technical_action == "buy_candidate":
        if decision and decision.action == InvestmentAction.BUY_CANDIDATE:
            screening_status = "candidate"
        elif (result.horizon_days == 20 and financials["status"] == "caution"
              or financials["event_status"] == "hold"):
            screening_status = "financial_caution"
        elif result.horizon_days == 20 and financials["status"] in {"missing", "partial", "stale"}:
            categories = {issue["category"] for issue in financials["issues"]}
            screening_status = next(
                (
                    category
                    for category in ("data_pending", "review_required", "metrics_missing")
                    if category in categories
                ),
                "review_required",
            )
        elif growth and not growth_pullback_eligible(financials):
            screening_status = "conditions_not_met"
        else:
            screening_status = "risk_hold"
    return replace(
        result,
        investment_decision=decision,
        research={
            "version": "light-research-v5",
            "market_date": as_of.isoformat(),
            "valuation": comparison.get("valuation"),
            "sector": sector_metrics,
            "financials": financials,
            "portfolio": sizing,
            "technical_action": technical_action,
            "screening_status": screening_status,
        },
    )
