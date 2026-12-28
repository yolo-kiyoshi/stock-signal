"""先行分析と実績確認のウォークフォワード比較。注文は行わない。"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict
from math import isfinite
from statistics import fmean

from stock_signal.analysis.divergence import detect_rsi_divergence
from stock_signal.analysis.engine import RuleBasedAnalysisEngine
from stock_signal.domain.analysis import AnalysisContext, InvestmentAction
from stock_signal.domain.market_data import DailyBar
from stock_signal.prediction.decision import POLICY_VERSION, classify_forecast
from stock_signal.prediction.forecast import (
    OUTCOMES,
    VERSION,
    build_samples,
    distribution,
    fingerprint,
    fit,
    validate_history,
)
from stock_signal.prediction.opportunity import classify


def trade_outcome(
    path: Sequence[DailyBar],
    stop: float,
    cost_bps: float,
) -> dict | None:
    """翌営業日始値で開始し、窓開けを含む停止水準と往復コストを反映する。"""
    if not path:
        return None
    entry = float(path[0].open)
    if entry <= stop:
        return None
    exit_price = float(path[-1].close)
    adverse = 0.0
    for bar in path:
        low, opening = float(bar.low), float(bar.open)
        if low <= stop:
            exit_price = min(opening, stop)
            adverse = min(adverse, exit_price / entry - 1)
            break
        adverse = min(adverse, low / entry - 1)
    return {
        "net_return_percent": (exit_price / entry - 1) * 100 - cost_bps / 100,
        "maximum_adverse_percent": adverse * 100,
    }


def walk_forward_study(
    bars: Sequence[DailyBar],
    *,
    cost_bps: float = 20,
    market_bars: Sequence[DailyBar] = (),
) -> dict:
    """各基準日より前に確定したラベルだけで再学習・校正・検証する。"""
    if not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("往復コストは0以上で指定してください")
    ordered = sorted(bars, key=lambda b: b.trade_date)
    validate_history(ordered)
    if any(not b.is_adjusted for b in ordered):
        raise ValueError("先行予測の検証には調整済み日足が必要です")
    engine = RuleBasedAnalysisEngine()
    groups = []
    for horizon in (3, 5):
        samples = build_samples(ordered, horizon)
        for kind in ("rectangle", "double_bottom"):
            relevant = [s for s in samples if s.pattern.kind == kind]
            trades: dict[str, list[dict]] = {
                key: []
                for key in (
                    "current_rules",
                    "forming_only",
                    "forming_with_forecast",
                )
            }
            observations = defaultdict(list)
            predictions = []
            leads = []
            false_signals = 0
            alerts = 0
            evaluated = 0
            for sample in relevant:
                history = [s for s in relevant if s.end < sample.index]
                model, metrics, _ = fit(history)
                probability = None
                decision = None
                if model and metrics.get("eligible"):
                    evaluated += 1
                    probabilities = distribution(model, sample.pattern)
                    probability = sum(probabilities[:2])
                    predictions.append((probability, int(sample.outcome < 2)))
                    decision = classify_forecast(
                        {
                            "status": "forming",
                            "items": [
                                {
                                    "horizon_days": horizon,
                                    "status": "validated",
                                    "metrics": metrics,
                                    "name": sample.pattern.name,
                                    "kind": sample.pattern.kind,
                                    "probabilities": dict(
                                        zip(OUTCOMES, probabilities, strict=True)
                                    ),
                                }
                            ],
                        },
                        horizon,
                    )
                early = decision is not None and decision["action"] == "buy_candidate"
                if early:
                    alerts += 1
                    false_signals += int(sample.outcome != 0)
                    if sample.breakout_day is not None:
                        leads.append(sample.breakout_day)
                path = ordered[sample.index + 1 : sample.end + 1]
                trade = trade_outcome(path, sample.pattern.invalidation, cost_bps)
                if trade:
                    trades["forming_only"].append(trade)
                    if early:
                        trades["forming_with_forecast"].append(trade)
                for index in range(sample.index, sample.end):
                    date = ordered[index].trade_date
                    result = engine.analyze(
                        ordered[index].symbol,
                        ordered[: index + 1],
                        5,
                        AnalysisContext(
                            market_bars=tuple(b for b in market_bars if b.trade_date <= date)
                        ),
                    )
                    if index == sample.index and decision and trade:
                        technical = result.investment_decision
                        analysis = {
                            "action": technical.action.value,
                            "entry_stage": technical.entry_stage.value,
                            "direction": result.direction.value,
                            "summary": technical.summary,
                            "transition_readiness": asdict(result.transition_readiness)
                            if result.transition_readiness
                            else {},
                            "swing_pullback": asdict(result.swing_pullback)
                            if result.swing_pullback
                            else {},
                            "bullish_divergence": any(
                                d.direction == "bullish"
                                for d in detect_rsi_divergence(ordered[: index + 1])
                            ),
                        }
                        view = classify(decision, asdict(sample.pattern), analysis)
                        if (
                            view["grade"] != "N"
                            and technical.action is not InvestmentAction.BUY_CANDIDATE
                        ):
                            observations[view["grade"]].append(trade)
                    if result.investment_decision.action is InvestmentAction.BUY_CANDIDATE:
                        trade = trade_outcome(
                            ordered[index + 1 : sample.end + 1],
                            sample.pattern.invalidation,
                            cost_bps,
                        )
                        if trade:
                            trades["current_rules"].append(trade)
                        break
            groups.append(
                {
                    "pattern": kind,
                    "horizon_days": horizon,
                    "setup_count": len(relevant),
                    "grades": {
                        g: {
                            "count": len(v),
                            "win_rate": fmean(t["net_return_percent"] > 0 for t in v),
                            "mean": fmean(t["net_return_percent"] for t in v),
                            "worst": min(t["maximum_adverse_percent"] for t in v),
                        }
                        for g, v in observations.items()
                    },
                    "forecast_count": evaluated,
                    "alert_count": alerts,
                    "false_positive_rate": false_signals / alerts if alerts else None,
                    "mean_lead_days": fmean(leads) if leads else None,
                    "breakout_brier": fmean((p - y) ** 2 for p, y in predictions)
                    if predictions
                    else None,
                    "strategies": {
                        key: {
                            "trade_count": len(values),
                            "mean_net_return_percent": fmean(
                                t["net_return_percent"] for t in values
                            )
                            if values
                            else None,
                            "worst_adverse_percent": min(
                                t["maximum_adverse_percent"] for t in values
                            )
                            if values
                            else None,
                        }
                        for key, values in trades.items()
                    },
                }
            )
    return {
        "decision_policy_version": POLICY_VERSION,
        "signal_target": "held_breakout",
        "version": VERSION,
        "cost_bps": cost_bps,
        "groups": groups,
        "input_hash": fingerprint(ordered),
        "symbol": ordered[-1].symbol if ordered else None,
        "provider": ordered[-1].provider if ordered else None,
        "as_of_date": ordered[-1].trade_date.isoformat() if ordered else None,
        "note": "分析情報です。形成条件を検出した期間を共通母集団とする比較です。"
        "現行ルールも共通の無効化水準・期間末決済を使います。決算履歴・財務ゲート・"
        "資金配分・上場廃止銘柄を含む運用全体の再現ではありません。"
        "先行日数は終値突破までの日数です。複数形状・期間の成績は合算できません。",
    }
