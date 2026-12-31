from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from stock_signal.analysis.base import (
    AnalysisRule,
    PatternDetector,
    PatternLifecycleEvaluatorProtocol,
    PositionEntryEvaluatorProtocol,
    TransitionReadinessEvaluatorProtocol,
)
from stock_signal.analysis.decision import LongOnlyDecisionPolicy
from stock_signal.analysis.entry_diagnostics import calculate_entry_diagnostics
from stock_signal.analysis.horizons import get_horizon_profile
from stock_signal.analysis.indicators import wilder_atr
from stock_signal.analysis.lifecycle import PatternLifecycleEvaluator
from stock_signal.analysis.patterns import TechnicalPatternDetector
from stock_signal.analysis.position_entry import PositionEntryEvaluator
from stock_signal.analysis.resistance_gate import apply_breakout_resistance_gate
from stock_signal.analysis.rules import DEFAULT_RULES
from stock_signal.analysis.swing_pullback import SwingPullbackEvaluator
from stock_signal.analysis.transition import TransitionReadinessEvaluator
from stock_signal.domain.analysis import (
    ANALYSIS_ENGINE_VERSION,
    AnalysisContext,
    AnalysisFactor,
    AnalysisResult,
    Direction,
    EntryStage,
    InvestmentAction,
    InvestmentDecision,
    MarketGateDiagnostic,
    PatternDetection,
    PatternLifecycleAssessment,
    PatternLifecycleStatus,
    PositionEntryPhase,
)
from stock_signal.domain.market_data import DailyBar


class RuleBasedAnalysisEngine:
    """注入されたルールを集計する、決定論的な分析エンジン。"""

    engine_id = "rule_based_technical"
    version = ANALYSIS_ENGINE_VERSION

    def __init__(
        self,
        rules: Sequence[AnalysisRule] = DEFAULT_RULES,
        pattern_detector: PatternDetector | None = None,
        lifecycle_evaluator: PatternLifecycleEvaluatorProtocol | None = None,
        transition_evaluator: TransitionReadinessEvaluatorProtocol | None = None,
        position_entry_evaluator: PositionEntryEvaluatorProtocol | None = None,
        decision_policy: LongOnlyDecisionPolicy | None = None,
    ) -> None:
        self.rules = tuple(rules)
        self.pattern_detector = pattern_detector or TechnicalPatternDetector()
        self.lifecycle_evaluator = lifecycle_evaluator or PatternLifecycleEvaluator()
        self.transition_evaluator = transition_evaluator or TransitionReadinessEvaluator()
        self.position_entry_evaluator = position_entry_evaluator or PositionEntryEvaluator()
        self.decision_policy = decision_policy or LongOnlyDecisionPolicy()

    def analyze(
        self,
        symbol: str,
        bars: Sequence[DailyBar],
        horizon_days: int,
        context: AnalysisContext | None = None,
    ) -> AnalysisResult:
        profile = get_horizon_profile(horizon_days)
        ordered = sorted(bars, key=lambda bar: bar.trade_date)
        as_of_date = ordered[-1].trade_date.isoformat() if ordered else ""
        invalid_range = len(ordered) >= profile.minimum_bars and (wilder_atr(ordered) or 0) <= 0
        if len(ordered) < profile.minimum_bars or invalid_range:
            return AnalysisResult(
                symbol=symbol.upper(),
                as_of_date=as_of_date,
                horizon_days=horizon_days,
                direction=Direction.FLAT,
                scores={direction: 0.0 for direction in Direction},
                factors=(),
                engine_id=self.engine_id,
                engine_version=self.version,
                status="insufficient_data",
                message=(
                    "日足の値幅がなくATRを計算できないため判定できません"
                    if invalid_range
                    else f"{profile.label}分析には最低{profile.minimum_bars}営業日の"
                    "日足が必要です"
                    f"（現在{len(ordered)}件）"
                ),
                investment_decision=InvestmentDecision(
                    InvestmentAction.INSUFFICIENT_DATA,
                    0.0,
                    "投資検討区分を判定できません",
                    (),
                    ("必要な日足データを取得してから再分析してください",),
                ),
            )

        factors = tuple(
            factor for rule in self.rules if (factor := rule.evaluate(ordered, horizon_days))
        )
        patterns = self.pattern_detector.detect(ordered)
        pattern_lifecycles = self.lifecycle_evaluator.evaluate(ordered, patterns)
        if patterns:
            latest_date = max(pattern.detected_at for pattern in patterns)
            latest_patterns = [
                pattern for pattern in patterns if pattern.detected_at == latest_date
            ]
            lifecycle_by_type = {item.pattern_type: item for item in pattern_lifecycles}
            risk_unit = wilder_atr(ordered) or max(float(ordered[-1].close) * 0.01, 0.01)
            for pattern_group in self._group_patterns(latest_patterns, risk_unit):
                representative = max(
                    pattern_group,
                    key=lambda item: item.fit_score,
                )
                factors += (
                    self._pattern_factor(
                        representative,
                        lifecycle_by_type.get(representative.pattern_type),
                    ),
                )
                if len(pattern_group) > 1:
                    names = "・".join(item.name for item in pattern_group)
                    factors += (
                        AnalysisFactor(
                            "chart_pattern_confluence",
                            "同一ブレイクの複合確認",
                            representative.direction,
                            4.0,
                            f"{names}は同じ価格イベントとして統合し、補助加点だけ行います",
                        ),
                    )
        totals: dict[Direction, float] = defaultdict(float)
        for factor in factors:
            totals[factor.direction] += factor.score
        directional_gap = abs(totals[Direction.UP] - totals[Direction.DOWN])
        if directional_gap < 12 or max(totals[Direction.UP], totals[Direction.DOWN]) < 20:
            direction = Direction.FLAT
            if directional_gap < 12:
                factors += (
                    AnalysisFactor(
                        "balanced_evidence",
                        "方向感の拮抗",
                        Direction.FLAT,
                        20,
                        "上昇要因と下落要因が拮抗しており、明確な方向を判定できません",
                    ),
                )
                totals[Direction.FLAT] += 20
        else:
            direction = (
                Direction.UP if totals[Direction.UP] > totals[Direction.DOWN] else Direction.DOWN
            )

        analysis_context = context or AnalysisContext(
            jquants_plan=self.decision_policy.jquants_plan
        )
        total = sum(totals.values()) or 1
        scores = {item: round(totals[item] / total * 100, 1) for item in Direction}
        transition_readiness = self.transition_evaluator.evaluate(
            ordered,
            patterns,
            pattern_lifecycles,
            direction,
            analysis_context,
            horizon_days,
        )
        position_entry = (
            self.position_entry_evaluator.evaluate(ordered) if horizon_days == 20 else None
        )
        swing_pullback = SwingPullbackEvaluator().evaluate(ordered) if horizon_days == 5 else None
        checks = self.decision_policy.equity_checks(
            ordered, patterns, analysis_context, horizon_days
        )
        decision = self.decision_policy.decide(
            direction,
            scores,
            patterns,
            pattern_lifecycles,
            transition_readiness,
            position_entry,
            checks,
            horizon_days,
            swing_pullback=swing_pullback,
        )
        if (
            analysis_context.allow_growth_pullback and analysis_context.earnings_synced
            and position_entry is not None
            and direction is Direction.UP and decision.action is InvestmentAction.WATCH
            and not any(s.touched and s.held for s in position_entry.supports)
            and all(c.satisfied for c in position_entry.conditions if c.key != "support_held")
            and all(c.value is not None for c in checks if c.key in {
                "market_trend_score", "relative_strength", "relative_strength_short",
            })
        ):
            # 通常の支持帯がない場合だけ別の支持を試す。既存の保留条件は再適用する。
            growth = PositionEntryEvaluator().evaluate(ordered, growth_support=True)
            if growth.phase is PositionEntryPhase.PULLBACK_CANDIDATE:
                alternative = self.decision_policy.decide(
                    direction, scores, patterns, pattern_lifecycles, transition_readiness,
                    growth, checks, horizon_days,
                )
                if alternative.action is InvestmentAction.BUY_CANDIDATE:
                    position_entry = growth
                    decision = replace(
                        alternative, entry_strategy="growth_pullback",
                        summary="業績改善型押し目の25日線反発を確認しました",
                    )
        if (analysis_context.earnings_undecided
                and decision.action is InvestmentAction.BUY_CANDIDATE):
            decision = replace(
                decision, action=InvestmentAction.WATCH, entry_stage=EntryStage.NOT_APPLICABLE,
                summary="決算予定が未定に変更されたため、再公表まで確認を保留します",
            )
        decision, resistance_checks = apply_breakout_resistance_gate(
            decision, ordered, horizon_days,
        )
        market_gate_diagnostic = None
        market = next((check for check in checks if check.key == "market_trend_score"), None)
        if (
            decision.action is InvestmentAction.WATCH
            and not analysis_context.earnings_undecided
            and market is not None
            and market.value is not None
            and market.value < -10
        ):
            # 診断用コピーで市場ゲートだけを除外する。相対力・現在足・抵抗帯などは維持する。
            diagnostic_checks = tuple(
                replace(check, value=None) if check.key == "market_trend_score" else check
                for check in checks
            )
            alternative = self.decision_policy.decide(
                direction, scores, patterns, pattern_lifecycles, transition_readiness,
                position_entry, diagnostic_checks, horizon_days, swing_pullback=swing_pullback,
            )
            alternative, _ = apply_breakout_resistance_gate(alternative, ordered, horizon_days)
            market_gate_diagnostic = MarketGateDiagnostic(
                status=(
                    "market_only" if alternative.action is InvestmentAction.BUY_CANDIDATE
                    else "other_conditions_pending"
                ),
                market_trend_score=market.value,
                other_conditions_summary=alternative.summary,
            )
        checks += resistance_checks
        return AnalysisResult(
            symbol=symbol.upper(),
            as_of_date=as_of_date,
            horizon_days=horizon_days,
            direction=direction,
            scores=scores,
            factors=tuple(sorted(factors, key=lambda item: item.score, reverse=True)),
            engine_id=self.engine_id,
            engine_version=self.version,
            patterns=patterns,
            pattern_lifecycles=pattern_lifecycles,
            transition_readiness=transition_readiness,
            position_entry=position_entry,
            equity_checks=checks,
            investment_decision=decision,
            swing_pullback=swing_pullback,
            market_gate_diagnostic=market_gate_diagnostic,
            entry_diagnostics=calculate_entry_diagnostics(
                ordered, decision.execution_stop_price, horizon_days=horizon_days,
            ),
        )

    @staticmethod
    def _group_patterns(
        patterns: Sequence[PatternDetection],
        risk_unit: float,
    ) -> tuple[tuple[PatternDetection, ...], ...]:
        """同日・同方向・近接水準の検出を一つの価格イベントへまとめる。"""
        groups: list[list[PatternDetection]] = []
        tolerance = max(risk_unit * 0.25, 0.01)
        for pattern in sorted(patterns, key=lambda item: item.fit_score, reverse=True):
            matched = next(
                (
                    group
                    for group in groups
                    if group[0].detected_at == pattern.detected_at
                    and group[0].direction is pattern.direction
                    and abs(group[0].breakout_level - pattern.breakout_level) <= tolerance
                ),
                None,
            )
            if matched is None:
                groups.append([pattern])
            else:
                matched.append(pattern)
        return tuple(tuple(group) for group in groups)

    @staticmethod
    def _pattern_factor(
        pattern,
        lifecycle: PatternLifecycleAssessment | None,
    ) -> AnalysisFactor:
        if lifecycle is None:
            return AnalysisFactor(
                f"chart_pattern:{pattern.pattern_type.value}",
                pattern.name,
                Direction.FLAT,
                10.0,
                "パターン後の状態を評価できないため、方向の根拠には加えません",
            )
        if lifecycle.status is PatternLifecycleStatus.FAILED:
            reverse = Direction.DOWN if pattern.direction is Direction.UP else Direction.UP
            return AnalysisFactor(
                f"chart_pattern_failed:{pattern.pattern_type.value}",
                f"{pattern.name}の失敗",
                reverse,
                32.0,
                lifecycle.summary,
            )
        if lifecycle.status is PatternLifecycleStatus.WEAKENING:
            reverse = Direction.DOWN if pattern.direction is Direction.UP else Direction.UP
            return AnalysisFactor(
                f"chart_pattern_weakening:{pattern.pattern_type.value}",
                f"{pattern.name}後の勢い弱化",
                reverse,
                30.0,
                lifecycle.summary,
            )
        if lifecycle.status is PatternLifecycleStatus.ENTRY_WINDOW:
            return AnalysisFactor(
                f"chart_pattern:{pattern.pattern_type.value}",
                pattern.name,
                pattern.direction,
                round(20 + pattern.fit_score * 0.15, 1),
                f"{pattern.description}。{lifecycle.summary}",
            )
        if lifecycle.status is PatternLifecycleStatus.OVEREXTENDED:
            return AnalysisFactor(
                f"chart_pattern_overextended:{pattern.pattern_type.value}",
                f"{pattern.name}の追随回避",
                Direction.FLAT,
                16.0,
                f"{lifecycle.summary}。過去パターンは現在方向へ加点しません",
            )
        if lifecycle.status is PatternLifecycleStatus.MONITORING:
            return AnalysisFactor(
                f"chart_pattern_monitoring:{pattern.pattern_type.value}",
                f"{pattern.name}の経過観察",
                Direction.FLAT,
                14.0,
                f"{lifecycle.summary}。過去パターンは現在方向へ加点しません",
            )
        return AnalysisFactor(
            f"chart_pattern_inactive:{pattern.pattern_type.value}",
            f"{pattern.name}の事後評価",
            Direction.FLAT,
            18.0,
            lifecycle.summary,
        )
