from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import mean, median

from stock_signal.analysis.historical_validation import HistoricalValidationService, RealizedOutcome
from stock_signal.database import load_daily_bars
from stock_signal.domain.analysis import ANALYSIS_ENGINE_VERSION, AnalysisContext, InvestmentAction
from stock_signal.domain.market_data import DailyBar
from stock_signal.fundamentals import evaluate_financials, growth_pullback_eligible
from stock_signal.light_history import StudyHistory, load_study_history

STUDY_VERSION = "2.0.0"
EXIT_POLICIES = ("stop_first", "target_first", "exclude_ambiguous")


@dataclass(frozen=True)
class EvaluationWindow:
    """判定日と実績日の両方を収める、重複しない評価期間。"""

    name: str
    start: date
    end: date


@dataclass(frozen=True)
class StudyPlan:
    """結果を見てから暗黙に変更しない評価条件。未使用期間であることは保証しない。"""

    symbols: tuple[str, ...]
    horizons: tuple[int, ...]
    windows: tuple[EvaluationWindow, ...]
    cost_bps: float
    engine_version: str
    selection_notes: str
    provider: str = "jquants"

    @classmethod
    def from_dict(cls, data: dict) -> StudyPlan:
        """未知の項目、曖昧な対象、期間重複、非有限のコストを拒否する。"""
        required = {"symbols", "horizons", "windows", "cost_bps", "engine_version",
                    "selection_notes", "provider"}
        if not isinstance(data, dict) or set(data) != required:
            raise ValueError("検証設定の必須項目が不足しているか、未知の項目があります")
        symbols = data["symbols"]
        if (
            not isinstance(symbols, list) or not symbols
            or any(not isinstance(s, str) or not re.fullmatch(r"[0-9A-Z]{4}", s)
                   for s in symbols)
            or len(set(symbols)) != len(symbols)
        ):
            raise ValueError("銘柄は重複しない4文字の証券コードで明示してください")
        horizons = data["horizons"]
        if (
            not isinstance(horizons, list) or not horizons
            or any(type(h) is not int or h not in (5, 20) for h in horizons)
            or len(set(horizons)) != len(horizons)
        ):
            raise ValueError("評価期間は重複しない5・20営業日を指定してください")
        cost = data["cost_bps"]
        if type(cost) not in (int, float) or not math.isfinite(cost) or not 0 <= cost < 10000:
            raise ValueError("片道コストbpは0以上10000未満の有限数にしてください")
        if data["provider"] != "jquants":
            raise ValueError("この検証の取得元はjquantsに固定してください")
        if data["engine_version"] != ANALYSIS_ENGINE_VERSION:
            raise ValueError("指定したエンジン版と実行中の版が一致しません")
        notes = data["selection_notes"]
        if not isinstance(notes, str) or not notes.strip():
            raise ValueError("銘柄・期間の選定理由と、既に結果を見た範囲を記載してください")
        windows = []
        if not isinstance(data["windows"], list) or not data["windows"]:
            raise ValueError("評価期間を1つ以上指定してください")
        for item in data["windows"]:
            if not isinstance(item, dict) or set(item) != {"name", "start", "end"}:
                raise ValueError("評価期間にはname・start・endだけを指定してください")
            if not isinstance(item["name"], str) or not item["name"].strip():
                raise ValueError("評価期間の名前が必要です")
            try:
                start, end = date.fromisoformat(item["start"]), date.fromisoformat(item["end"])
            except (ValueError, TypeError) as error:
                raise ValueError("評価期間の日付はYYYY-MM-DD形式で指定してください") from error
            if start > end or (windows and start <= windows[-1].end):
                raise ValueError("評価期間は時間順に並べ、重複を避けてください")
            if any(w.name == item["name"] for w in windows):
                raise ValueError("評価期間の名前は重複できません")
            windows.append(EvaluationWindow(item["name"], start, end))
        return cls(tuple(sorted(symbols)), tuple(sorted(horizons)), tuple(windows),
                   float(cost), data["engine_version"], notes.strip())


def fingerprint(value: object) -> str:
    """条件・入力データの同一性を比較するための識別値を計算する。"""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str,
                         allow_nan=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _returns(entry: float, exit_price: float, cost_bps: float, benchmark: float | None) -> dict:
    if not math.isfinite(cost_bps) or not 0 <= cost_bps < 10000:
        raise ValueError("片道コストbpが不正です")
    if not all(math.isfinite(p) and p > 0 for p in (entry, exit_price)):
        raise ValueError("実績価格は正の有限数である必要があります")
    cost = cost_bps / 10000
    gross = (exit_price / entry - 1) * 100
    net = (exit_price * (1 - cost) / (entry * (1 + cost)) - 1) * 100
    return {
        "gross_return_percent": gross,
        "net_return_percent": net,
        "market_return_percent": benchmark,
        "net_excess_return_percent": None if benchmark is None else net - benchmark,
    }


def event_metrics(outcome: RealizedOutcome, cost_bps: float) -> dict:
    """従来の満期保有を比較対象として残す。"""
    return {
        "entry_date": outcome.start_date.isoformat(),
        "exit_date": outcome.target_date.isoformat(),
        **_returns(
            outcome.start_close, outcome.target_close, cost_bps, outcome.market_return_percent,
        ),
        "mfe_percent": outcome.maximum_favorable_excursion_percent,
        "mae_percent": outcome.maximum_adverse_excursion_percent,
        "stop_hit": outcome.stop_hit,
        "target_hit": outcome.target_hit,
    }


def exit_scenarios(
    path: list[DailyBar], stop: float | None, target: float | None,
    cost_bps: float, market: dict[date, DailyBar],
) -> dict[str, dict]:
    """始値の到達を先に扱い、日足だけでは順序が分からないときだけ分岐する。"""
    if not path or stop is None or target is None or not 0 < stop < target:
        return {policy: {"status": "missing_levels_or_path"} for policy in EXIT_POLICIES}
    entry = float(path[0].open)
    if not stop < entry < target:
        return {policy: {"status": "entry_outside_levels"} for policy in EXIT_POLICIES}
    first = market.get(path[0].trade_date)
    results = {}
    for policy in EXIT_POLICIES:
        reason, price = "expiry", float(path[-1].close)
        for bar in path:
            opening = float(bar.open)
            if opening <= stop or opening >= target:
                reason, price = ("gap_stop" if opening <= stop else "gap_target"), opening
                break
            down, up = float(bar.low) <= stop, float(bar.high) >= target
            if down and up:
                if policy == "exclude_ambiguous":
                    reason = "ambiguous"
                elif policy == "stop_first":
                    reason, price = "same_day_stop", stop
                else:
                    reason, price = "same_day_target", target
                break
            if down or up:
                reason, price = ("stop", stop) if down else ("target", target)
                break
        if reason == "ambiguous":
            results[policy] = {"status": reason}
            continue
        last = market.get(bar.trade_date)
        benchmark = None
        if first and last and first.open > 0:
            index_exit = last.open if reason.startswith("gap_") else last.close
            benchmark = (float(index_exit / first.open) - 1) * 100
        results[policy] = {
            "status": "ready", "reason": reason, "exit_price": price,
            "exit_date": bar.trade_date.isoformat(), "entry_price": entry,
            **_returns(entry, price, cost_bps, benchmark),
        }
    return results


def _exit_summary(events: list[dict], policy: str) -> dict:
    pairs = [(e, e["exit_scenarios"][policy]) for e in events]
    ready = [(e, result) for e, result in pairs if result["status"] == "ready"]
    net = [result["net_return_percent"] for _, result in ready]
    excess = [r["net_excess_return_percent"] for _, r in ready
              if r["net_excess_return_percent"] is not None]
    return {
        "trades": len(ready),
        "status_counts": dict(Counter(r["status"] for _, r in pairs)),
        "exit_counts": dict(Counter(r["reason"] for _, r in ready)),
        "mean_net_return_percent": mean(net) if net else None,
        "median_net_return_percent": median(net) if net else None,
        "positive_return_fraction": mean(r > 0 for r in net) if net else None,
        "mean_net_excess_return_percent": mean(excess) if excess else None,
        "benchmark_events": len(excess),
        "mean_vs_fixed_pp": mean(
            r["net_return_percent"] - e["net_return_percent"] for e, r in ready
        ) if ready else None,
    }


def _growth_confirmed(history: StudyHistory, bars: list[DailyBar]) -> bool:
    day = bars[-1].trade_date
    records = [r for seen, r in history.disclosures if seen < day and r["DiscDate"] < str(day)]
    price = bars[-1].raw_close
    if not price or not records:
        return False
    period = max((r.get("CurPerEn", "") for r in records if "FinancialStatements" in r["DocType"]),
                 default="")
    split = any(str(b.trade_date) > period and b.adjustment_factor not in (None, 1) for b in bars)
    return growth_pullback_eligible(evaluate_financials(
        records, day, float(price), split_since_report=split,
    ))


def summarize(events: list[dict], candidate_days: int) -> dict:
    """成熟済みイベントだけを集計し、標本がない指標は未算出とする。"""
    ready = [e for e in events if e["status"] == "ready"]
    returns = [e["net_return_percent"] for e in ready]
    excess = [e["net_excess_return_percent"] for e in ready
              if e["net_excess_return_percent"] is not None]
    stops = [e["stop_hit"] for e in ready if e["stop_hit"] is not None]
    mae = [e["mae_percent"] for e in ready if e["mae_percent"] is not None]
    mfe = [e["mfe_percent"] for e in ready if e["mfe_percent"] is not None]
    return {
        "candidate_days": candidate_days,
        "events": len(events),
        "status_counts": dict(Counter(e["status"] for e in events)),
        "mature_events": len(ready),
        "exit_scenarios": {policy: _exit_summary(ready, policy) for policy in EXIT_POLICIES},
        "mean_gross_return_percent": mean(e["gross_return_percent"] for e in ready)
        if ready else None,
        "mean_net_return_percent": mean(returns) if returns else None,
        "median_net_return_percent": median(returns) if returns else None,
        "positive_return_fraction": mean(r > 0 for r in returns) if returns else None,
        "benchmark_events": len(excess),
        "mean_net_excess_return_percent": mean(excess) if excess else None,
        "mean_mae_percent": mean(mae) if mae else None,
        "mean_mfe_percent": mean(mfe) if mfe else None,
        "stop_evaluated_events": len(stops),
        "stop_hit_fraction": mean(stops) if stops else None,
    }


class StrategyStudyService:
    """保存日足を読み取り、固定した期間と判定経路ごとのイベントを比較する。"""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.validation = HistoricalValidationService(database_url, jquants_plan="light")

    def run(self, plan: StudyPlan) -> dict:
        """外部取得・保有参照・候補更新をせず、明示された銘柄だけを読み込む。"""
        datasets = {s: load_daily_bars(self.database_url, s, provider=plan.provider)
                    for s in plan.symbols}
        market = load_daily_bars(self.database_url, "TOPIX", provider="jquants")
        references = {
            s: load_study_history(self.database_url, s, plan.windows[-1].end) for s in plan.symbols
        }
        return self.evaluate_loaded(plan, datasets, market, references=references)

    def evaluate_loaded(
        self, plan: StudyPlan, datasets: dict[str, list[DailyBar]], market: list[DailyBar],
        *, references: dict[str, StudyHistory] | None = None,
    ) -> dict:
        """各期間の終端で実績を打ち切り、開始直前の候補継続状態も確認する。"""
        # 直接構築した設定も、CLIと同じ入力検証を通す。
        plan = StudyPlan.from_dict(json.loads(json.dumps(asdict(plan), default=str)))
        end = plan.windows[-1].end
        inputs = {s: sorted((b for b in datasets.get(s, []) if b.trade_date <= end),
                            key=lambda b: b.trade_date) for s in plan.symbols}
        market = sorted((b for b in market if b.trade_date <= end), key=lambda b: b.trade_date)
        for symbol, bars in [*inputs.items(), ("TOPIX", market)]:
            if len({b.trade_date for b in bars}) != len(bars):
                raise ValueError("同一銘柄の日足に取引日の重複があります")
            if any(b.symbol != symbol or b.provider != plan.provider for b in bars):
                raise ValueError("検証設定と日足の銘柄・取得元が一致しません")
        events, coverage, summaries = [], [], []
        for window in plan.windows:
            window_market = [b for b in market if b.trade_date <= window.end]
            market_by_day = {b.trade_date: b for b in window_market}
            counts: Counter = Counter()
            window_events = []
            for symbol, all_bars in inputs.items():
                history = (references or {}).get(symbol, StudyHistory([], []))
                bars = [b for b in all_bars if b.trade_date <= window.end]
                indices = [i for i, b in enumerate(bars) if b.trade_date >= window.start]
                for horizon in plan.horizons:
                    statuses: Counter = Counter()
                    previous_strategy = None
                    # 期間初日に継続中の候補を新規イベントとして数えない。
                    preceding = [indices[0] - 1] if indices and indices[0] > 0 else []
                    for i in preceding + indices:
                        day = bars[i].trade_date
                        known, upcoming, pending = history.schedule(day)
                        result = self.validation._validate_loaded(
                            symbol, plan.provider, day, horizon, bars, window_market,
                            reference=AnalysisContext(
                                next_earnings_date=upcoming, earnings_synced=known,
                                earnings_undecided=pending, allow_growth_pullback=bool(known),
                            ),
                        )
                        analysis = result.analysis
                        decision = analysis.investment_decision if analysis else None
                        strategy = (
                            decision.entry_strategy or "unclassified"
                            if analysis and analysis.status == "ready" and decision
                            and decision.action is InvestmentAction.BUY_CANDIDATE else None
                        )
                        if strategy == "growth_pullback" and not _growth_confirmed(
                            history, bars[:i + 1]
                        ):
                            strategy = None
                        started = strategy is not None and strategy != previous_strategy
                        previous_strategy = strategy
                        if day < window.start:
                            continue
                        statuses[result.status] += 1
                        if strategy is not None:
                            counts[(horizon, strategy)] += 1
                        if not started:
                            continue
                        event = {"window": window.name, "symbol": symbol,
                                 "horizon": horizon, "strategy": strategy,
                                 "signal_date": day.isoformat(), "status": result.status}
                        if result.status == "ready" and result.actual is not None and decision:
                            event.update(event_metrics(result.actual, plan.cost_bps))
                            event["exit_scenarios"] = exit_scenarios(
                                bars[i + 1:i + horizon + 1], decision.execution_stop_price,
                                decision.expected_target_price, plan.cost_bps, market_by_day,
                            )
                        window_events.append(event)
                    coverage.append({
                        "window": window.name, "symbol": symbol, "horizon": horizon,
                        "evaluation_days": len(indices), "status_counts": dict(statuses),
                        "status": "evaluated" if indices else "no_data_in_window",
                    })
            for horizon in plan.horizons:
                strategies = ("breakout", "swing_pullback", "unclassified") if horizon == 5 else (
                    "position_pullback", "growth_pullback", "unclassified",
                )
                for strategy in strategies:
                    selected = [e for e in window_events
                                if e["horizon"] == horizon and e["strategy"] == strategy]
                    summaries.append({"window": window.name, "horizon": horizon,
                                      "strategy": strategy,
                                      **summarize(selected, counts[(horizon, strategy)])})
            events.extend(window_events)
        return {
            "study_version": STUDY_VERSION,
            "generated_at": datetime.now(UTC).isoformat(),
            "plan": json.loads(json.dumps(asdict(plan), default=str)),
            "plan_sha256": fingerprint(asdict(plan)),
            "reference_sha256": {s: fingerprint(asdict(r)) for s, r in (references or {}).items()},
            "input_sha256": {s: fingerprint([asdict(b) for b in bars])
                             for s, bars in [*inputs.items(), ("TOPIX", market)]},
            "summary": summaries, "coverage": coverage, "events": events,
            "limitations": [
                "分析情報であり、投資助言や将来確率ではありません。",
                "固定ルールの時系列イベント評価です。学習・最適化・未使用期間の証明は行いません。",
                "判定経路は異なる事例の集計です。経路変更による因果的な改善を示しません。",
                "翌始値から固定期間終値まで保有し、両側に指定コストを適用します。",
                "満期保有と途中決済を併記。同日両到達は損切り先・目標先・除外で比較します。",
                "期間終端または保存日足不足で満期に届かないイベントは収益集計から除外します。",
                "決算予定と業績改善型の財務は初回取得・公表の翌日以降のみ使用します。",
                "手動確認・同期状態・資金・寄り付き前の市場環境は再現しません。",
                "現在保存された遡及調整済み系列を使用し、当時の配信内容は再現しません。",
                "銘柄選択・生存者バイアス、重複保有期間が残ります。ポートフォリオ成績ではありません。",
                "TOPIXは終了日終値（窓開け決済は始値）で近似。日中の同時刻比較ではありません。",
                "入力ハッシュは同一性の確認用です。原データの保存や同時更新の防止は行いません。",
            ],
        }


def write_study_report(report: dict, output: Path) -> None:
    """既存の結果を上書きせず、日本語を保持したJSONを保存する。"""
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with output.open("x", encoding="utf-8") as stream:
            stream.write(payload)
    except FileExistsError as error:
        raise ValueError(
            "出力先には既に結果があります。別のファイル名を指定してください"
        ) from error
