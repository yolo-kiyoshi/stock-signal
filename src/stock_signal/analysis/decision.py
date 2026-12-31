from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from statistics import median

from stock_signal.analysis.horizons import get_horizon_profile
from stock_signal.analysis.indicators import wilder_atr
from stock_signal.analysis.market_relative import calculate_market_relative_metrics
from stock_signal.domain.analysis import (
    AnalysisContext,
    BreakoutKind,
    CheckStatus,
    Direction,
    EntryStage,
    EquityCheck,
    InvestmentAction,
    InvestmentDecision,
    PatternDetection,
    PatternLifecycleAssessment,
    PatternLifecycleStatus,
    PositionEntryAssessment,
    PositionEntryPhase,
    TransitionPhase,
    TransitionReadiness,
)
from stock_signal.domain.market_data import DailyBar


class LongOnlyDecisionPolicy:
    """分析結果をロング中心の検討区分へ変換する決定論的ポリシー。"""

    volume_confirmation_threshold = 1.5
    minimum_fit_score = 65.0
    minimum_breakout_atr = 0.1

    def __init__(
        self,
        *,
        today: Callable[[], date] = date.today,
        maximum_data_age_days: int = 7,
        jquants_plan: str = "light",
    ) -> None:
        self.today = today
        self.maximum_data_age_days = maximum_data_age_days
        self.jquants_plan = jquants_plan

    def equity_checks(
        self,
        bars: Sequence[DailyBar],
        patterns: Sequence[PatternDetection],
        context: AnalysisContext | None = None,
        horizon_days: int = 5,
    ) -> tuple[EquityCheck, ...]:
        context = context or AnalysisContext(jquants_plan=self.jquants_plan)
        latest = patterns[0] if patterns else None
        if latest and latest.volume_ratio is not None:
            volume = EquityCheck(
                "volume_ratio",
                "ブレイク時出来高",
                CheckStatus.EVALUATED,
                latest.volume_ratio,
                "倍",
                "過去60営業日（不足時は取得可能な20営業日以上）の中央値との倍率です",
            )
        else:
            volume = EquityCheck(
                "volume_ratio",
                "ブレイク時出来高",
                CheckStatus.UNAVAILABLE if latest else CheckStatus.EVALUATED,
                None,
                "倍",
                "出来高の比較に必要な履歴が不足しています"
                if latest
                else "直近に完成済みブレイクパターンがないため対象外です",
            )

        if latest and latest.gap_atr is not None:
            gap = EquityCheck(
                "gap_atr",
                "窓開け",
                CheckStatus.EVALUATED,
                latest.gap_atr,
                "ATR",
                "絶対値が1.5を超える場合はイベント主導の可能性として扱います",
            )
        else:
            gap = EquityCheck(
                "gap_atr",
                "窓開け",
                CheckStatus.UNAVAILABLE if latest else CheckStatus.EVALUATED,
                None,
                "ATR",
                "ATR計算に必要な履歴が不足しています"
                if latest
                else "直近に完成済みブレイクパターンがないため対象外です",
            )

        turnovers = [float(bar.close) * bar.volume for bar in bars[-60:] if bar.volume > 0]
        is_jpy_equity = bool(bars) and bars[-1].provider == "jquants"
        if len(turnovers) >= 20 and is_jpy_equity:
            turnover = median(turnovers)
            if turnover >= 1_000_000_000:
                liquidity_score = 100.0
            elif turnover >= 300_000_000:
                liquidity_score = 75.0
            elif turnover >= 100_000_000:
                liquidity_score = 50.0
            else:
                liquidity_score = 25.0
            liquidity = EquityCheck(
                "liquidity_score",
                "流動性",
                CheckStatus.PARTIAL,
                liquidity_score,
                "点",
                f"売買代金中央値は約{turnover / 1_000_000:.0f}百万円です。"
                "スプレッドを含まない暫定評価です",
            )
        else:
            description = (
                "日足に通貨情報がない取得元では、売買代金の閾値を適用しません"
                if turnovers and not is_jpy_equity
                else "売買代金の評価に必要な20営業日分の出来高がありません"
            )
            liquidity = EquityCheck(
                "liquidity_score",
                "流動性",
                CheckStatus.UNAVAILABLE,
                None,
                "点",
                description,
            )

        if bars:
            age_days = (self.today() - bars[-1].trade_date).days
            if 0 <= age_days <= self.maximum_data_age_days:
                freshness = EquityCheck(
                    "data_freshness",
                    "データ鮮度",
                    CheckStatus.EVALUATED,
                    float(age_days),
                    "日",
                    f"最新日足は{age_days}日前で、判断上限の{self.maximum_data_age_days}日以内です",
                )
            else:
                freshness = EquityCheck(
                    "data_freshness",
                    "データ鮮度",
                    CheckStatus.UNAVAILABLE,
                    float(age_days),
                    "日",
                    f"最新日足が{age_days}日前のため、購入候補には使用しません",
                )
        else:
            freshness = EquityCheck(
                "data_freshness",
                "データ鮮度",
                CheckStatus.UNAVAILABLE,
                None,
                "日",
                "日足データがありません",
            )

        market = self._market_check(context, bars, horizon_days)
        relative_strength, relative_strength_short, beta = self._relative_checks(
            context, bars, horizon_days
        )
        earnings = self._earnings_check(context, bars, horizon_days)
        if context.jquants_plan in {"standard", "premium"}:
            sector = EquityCheck(
                "sector_trend_score",
                "公式業種指数対比",
                CheckStatus.PENDING_DATA,
                None,
                None,
                "契約プランでは利用できますが、業種指数はまだ同期されていません",
            )
        else:
            sector = EquityCheck(
                "sector_trend_score",
                "公式業種指数対比",
                CheckStatus.PLAN_UNAVAILABLE,
                None,
                None,
                "公式指数はLight対象外です。独自業種指数は企業分析欄で別途確認できます",
            )
        disclosure = EquityCheck(
            "disclosure_event",
            "適時開示との関連",
            (
                CheckStatus.PLAN_UNAVAILABLE
                if context.jquants_plan == "free"
                else CheckStatus.ADDON_REQUIRED
            ),
            None,
            None,
            (
                "Freeプランでは利用できません。有償プランとTDnetアドオンが必要です"
                if context.jquants_plan == "free"
                else "TDnetアドオン未契約のため、決算以外の開示要因は判定できません"
            ),
        )
        prior_atr = wilder_atr(bars, end=len(bars) - 1)
        current_gap = (
            float(bars[-1].open - bars[-2].close) / prior_atr
            if prior_atr and len(bars) > 1
            else None
        )
        execution_safety = EquityCheck(
            "execution_safety",
            "現在足の約定・窓開け確認",
            CheckStatus.EVALUATED,
            0.0
            if bars and bars[-1].volume > 0 and current_gap is not None and abs(current_gap) <= 1.5
            else 1.0,
            None,
            "現在足の出来高が0、窓開け1.5 ATR超、または確認データ不足の場合は保留します",
        )
        confirmation_reasons = []
        latest_patterns = self._latest_patterns(patterns)
        bullish_patterns = [item for item in latest_patterns if item.direction is Direction.UP]
        lead = max(bullish_patterns, key=lambda item: item.fit_score) if bullish_patterns else None
        if bars and lead:
            current = bars[-1]
            if float(current.close) <= lead.breakout_level:
                confirmation_reasons.append(
                    f"現在の終値{current.close:.2f}が上抜け水準{lead.breakout_level:.2f}以下です"
                )
            if current.close < current.open and current.close < (current.high + current.low) / 2:
                confirmation_reasons.append(
                    "現在足が陰線かつ日中値幅の下半分で引けており、買い支えを未確認です"
                )
        swing_confirmation = EquityCheck(
            "swing_confirmation",
            "現在足の上抜け維持・買い支え",
            CheckStatus.EVALUATED if bars and lead else CheckStatus.UNAVAILABLE,
            1.0 if confirmation_reasons else 0.0,
            None,
            "。".join(confirmation_reasons) or "現在足で上抜け維持・陰線の売り圧力を確認します",
        )
        return (
            swing_confirmation,
            execution_safety,
            freshness,
            volume,
            gap,
            liquidity,
            market,
            relative_strength,
            relative_strength_short,
            beta,
            sector,
            earnings,
            disclosure,
        )

    def decide(
        self,
        direction: Direction,
        scores: dict[Direction, float],
        patterns: Sequence[PatternDetection],
        lifecycles: Sequence[PatternLifecycleAssessment],
        transition: TransitionReadiness,
        position_entry: PositionEntryAssessment | None,
        checks: Sequence[EquityCheck],
        horizon_days: int,
        swing_pullback: PositionEntryAssessment | None = None,
    ) -> InvestmentDecision:
        """方向評価とエントリー可否を分離し、実行用指標を付与する。"""
        decision = self._decide(
            direction,
            scores,
            patterns,
            lifecycles,
            transition,
            position_entry,
            checks,
            horizon_days,
        )
        latest = self._current_patterns(patterns, lifecycles)
        lead = max(latest, key=lambda item: item.fit_score) if latest else None
        lifecycle_by_type = {item.pattern_type: item for item in lifecycles}
        lifecycle = lifecycle_by_type.get(lead.pattern_type) if lead else None

        # 押し目は新しいセットアップ。ブレイクの3日制限を延長するものではない。
        use_swing_pullback = False
        if (
            horizon_days == 5
            and swing_pullback is not None
            and swing_pullback.phase is PositionEntryPhase.PULLBACK_CANDIDATE
            and direction is Direction.UP
            and decision.action is InvestmentAction.WATCH
            and not any(item.direction is Direction.DOWN for item in latest)
            and not any(
                item.status in {PatternLifecycleStatus.FAILED, PatternLifecycleStatus.WEAKENING}
                for item in lifecycles
                if lead is not None and item.pattern_type == lead.pattern_type
                and item.detected_at == lead.detected_at
            )
        ):
            decision = self._decide_position_entry(
                swing_pullback, direction, scores.get(direction, 0.0),
                next(check for check in checks if check.key == "data_freshness"),
                checks, decision.cautions,
            )
            use_swing_pullback = True
        entry_assessment = swing_pullback if use_swing_pullback else position_entry
        uses_support_entry = horizon_days == 20 or use_swing_pullback

        if decision.action is InvestmentAction.BUY_CANDIDATE:
            stage = EntryStage.ENTRY_READY
            entry_score = decision.evidence_score
        elif decision.action is InvestmentAction.AVOID_NEW_BUY:
            stage = EntryStage.AVOID
            entry_score = 0.0
        elif use_swing_pullback:
            stage = EntryStage.CONDITIONAL_ENTRY
            entry_score = min(decision.evidence_score, 75.0)
        elif (
            (
                direction is Direction.DOWN
                and not any(item.direction is Direction.UP for item in latest)
            )
            or (
                horizon_days == 20
                and position_entry is not None
                and position_entry.phase
                in {PositionEntryPhase.TREND_BROKEN, PositionEntryPhase.NO_SETUP}
            )
            or (
                horizon_days == 5
                and lifecycle is not None
                and lifecycle.status
                in {
                    PatternLifecycleStatus.MONITORING,
                    PatternLifecycleStatus.TARGET_REACHED,
                    PatternLifecycleStatus.EXPIRED,
                }
            )
        ):
            stage = EntryStage.NOT_APPLICABLE
            entry_score = 0.0
        elif (
            horizon_days == 20
            and position_entry is not None
            and position_entry.phase is PositionEntryPhase.TREND_EXTENDED
        ) or (
            horizon_days == 5
            and lifecycle is not None
            and lifecycle.status is PatternLifecycleStatus.OVEREXTENDED
        ):
            stage = EntryStage.WAIT_FOR_PULLBACK
            entry_score = min(decision.evidence_score, 40.0)
        elif (
            transition.phase is TransitionPhase.ONE_GATE_REMAINING
            or position_entry is not None
            and position_entry.phase
            in {
                PositionEntryPhase.SUPPORT_TEST,
                PositionEntryPhase.APPROACHING_SUPPORT,
                PositionEntryPhase.PULLBACK_CANDIDATE,
            }
        ):
            stage = EntryStage.CONDITIONAL_ENTRY
            entry_score = min(decision.evidence_score, 75.0)
        else:
            stage = EntryStage.SETUP_CONFIRMED
            entry_score = min(decision.evidence_score, 60.0)

        execution_stop = (
            entry_assessment.invalidation_price
            if uses_support_entry and entry_assessment is not None
            else lifecycle.execution_stop_price
            if lifecycle is not None
            else None
        )
        target = (
            entry_assessment.target_price
            if uses_support_entry and entry_assessment is not None
            else lifecycle.target_price
            if lifecycle is not None
            else None
        )
        risk_reward = (
            entry_assessment.risk_reward_ratio
            if uses_support_entry and entry_assessment is not None
            else lifecycle.execution_risk_reward_ratio
            if lifecycle is not None
            else None
        )
        confirmation = next((c for c in checks if c.key == "swing_confirmation"), None)
        if (
            horizon_days == 5
            and not use_swing_pullback
            and decision.action is InvestmentAction.BUY_CANDIDATE
            and confirmation is not None
            and confirmation.value == 1
        ):
            decision = replace(
                decision,
                action=InvestmentAction.WATCH,
                summary="上抜け後の買い支えが未確認のため、現在の購入候補を保留します",
                cautions=decision.cautions + (confirmation.description,),
                reasons=decision.reasons + (confirmation.description,),
            )
            stage = EntryStage.CONDITIONAL_ENTRY
            entry_score = min(entry_score, 75.0)
        safety = next((check for check in checks if check.key == "execution_safety"), None)
        current_price = transition.current_price
        invalid_execution = (
            execution_stop is None
            or target is None
            or risk_reward is None
            or not 0 < execution_stop < current_price < target
            or risk_reward < (1.5 if uses_support_entry else 1.2)
        )
        if decision.action is InvestmentAction.BUY_CANDIDATE and (
            invalid_execution or (safety is not None and safety.value != 0)
        ):
            reason = (
                "現在足の出来高・窓開け条件を確認できないため購入を保留します"
                if safety is not None and safety.value != 0
                else "有効な損切り水準と必要な上値余地を確認できないため購入を保留します"
            )
            decision = replace(
                decision,
                action=InvestmentAction.WATCH,
                summary=reason,
                cautions=decision.cautions + (reason,),
            )
            stage = EntryStage.CONDITIONAL_ENTRY
            entry_score = min(entry_score, 75.0)
        setup_score = (
            entry_assessment.readiness_score
            if uses_support_entry and entry_assessment is not None
            else lead.fit_score
            if lead is not None
            else position_entry.readiness_score
            if position_entry is not None
            else transition.readiness_score
        )
        return replace(
            decision,
            entry_stage=stage,
            setup_score=round(setup_score, 1),
            entry_score=round(entry_score, 1),
            execution_stop_price=execution_stop,
            expected_target_price=target,
            execution_risk_reward_ratio=risk_reward,
            entry_strategy=(
                "swing_pullback" if use_swing_pullback
                else "position_pullback" if horizon_days == 20
                else "breakout" if lead is not None
                else None
            ),
        )

    def _decide(
        self,
        direction: Direction,
        scores: dict[Direction, float],
        patterns: Sequence[PatternDetection],
        lifecycles: Sequence[PatternLifecycleAssessment],
        transition: TransitionReadiness,
        position_entry: PositionEntryAssessment | None,
        checks: Sequence[EquityCheck],
        horizon_days: int,
    ) -> InvestmentDecision:
        profile = get_horizon_profile(horizon_days)
        latest_patterns = self._current_patterns(patterns, lifecycles)
        lifecycle_by_type = {item.pattern_type: item for item in lifecycles}
        bullish = [item for item in latest_patterns if item.direction is Direction.UP]
        bearish = [item for item in latest_patterns if item.direction is Direction.DOWN]
        freshness = next(check for check in checks if check.key == "data_freshness")
        evidence_score = scores.get(direction, 0.0)
        cautions = [
            check.description
            for check in checks
            if check.status
            in {
                CheckStatus.UNAVAILABLE,
                CheckStatus.PENDING_DATA,
                CheckStatus.PLAN_UNAVAILABLE,
                CheckStatus.ADDON_REQUIRED,
            }
        ]
        if len(latest_patterns) < len(self._latest_patterns(patterns)):
            cautions.append(
                "終了・弱化した下降パターンは履歴として残し、現在の押し目・方向・リスク条件で再評価します"
            )
        cautions.append("この区分は分析情報であり、注文や利益を保証するものではありません")
        cautions.append(
            f"{profile.label}は{profile.future_label}を確認する固定ルールであり、"
            "銘柄別の利益を保証する最適期間ではありません"
        )
        cautions.append(profile.caution)
        relative_strength = next(check for check in checks if check.key == "relative_strength")
        if relative_strength.value is not None and relative_strength.value < -3:
            cautions.append(
                f"対象期間の相対力はTOPIX比{relative_strength.value:+.2f}%で、市場より弱い状態です"
            )

        top_watch = (
            next(
                (
                    condition
                    for condition in position_entry.conditions
                    if condition.key == "head_and_shoulders_watch" and not condition.satisfied
                ),
                None,
            )
            if horizon_days == 20 and position_entry is not None
            else None
        )
        if top_watch is not None and not bearish:
            return InvestmentDecision(
                InvestmentAction.WATCH,
                round(evidence_score, 1),
                "三尊候補のため待つ：下落確認と見立て撤回の条件を監視します",
                (top_watch.description,),
                tuple(cautions),
            )

        if bullish and bearish:
            return InvestmentDecision(
                InvestmentAction.WATCH,
                round(max(item.fit_score for item in latest_patterns), 1),
                "同じ時点で上向き・下向きのパターンが競合しています",
                tuple(item.description for item in latest_patterns),
                tuple(cautions),
            )

        if bearish:
            lead = max(bearish, key=lambda item: item.fit_score)
            return InvestmentDecision(
                InvestmentAction.AVOID_NEW_BUY,
                round((lead.fit_score + evidence_score) / 2, 1),
                "下降パターン完成のため、新規購入と買い増しをいったん避けます",
                (
                    lead.description,
                    "下降判定は空売りの実行指示には使用しません",
                ),
                tuple(cautions),
            )

        if horizon_days == 20 and position_entry is not None:
            return self._decide_position_entry(
                position_entry,
                direction,
                evidence_score,
                freshness,
                checks,
                cautions,
            )

        if bullish:
            lead = max(bullish, key=lambda item: item.fit_score)
            lifecycle = lifecycle_by_type.get(lead.pattern_type)
            evidence_score = round((lead.fit_score + evidence_score) / 2, 1)
            reasons = [lead.description]
            if lifecycle is None:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "パターン後の状態を評価できないため、新規購入を保留します",
                    tuple(reasons),
                    tuple(cautions),
                )
            reasons.append(lifecycle.summary)
            if lifecycle.status is PatternLifecycleStatus.FAILED:
                return InvestmentDecision(
                    InvestmentAction.AVOID_NEW_BUY,
                    evidence_score,
                    "上抜けが失敗したため新規購入を避け、保有中なら撤退条件を確認します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lifecycle.status is PatternLifecycleStatus.WEAKENING:
                return InvestmentDecision(
                    InvestmentAction.AVOID_NEW_BUY,
                    evidence_score,
                    "上抜け後の勢いが反転したため、新規購入を避けて再評価します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lifecycle.status is PatternLifecycleStatus.TARGET_REACHED:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "値幅目標へ到達したため、新規追随より利益確定条件を確認します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lifecycle.status is PatternLifecycleStatus.EXPIRED:
                return InvestmentDecision(
                    (
                        InvestmentAction.AVOID_NEW_BUY
                        if direction is Direction.DOWN
                        else InvestmentAction.WATCH
                    ),
                    evidence_score,
                    "パターンの監視期限を過ぎたため、現在のテクニカル要因で判断し直します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lifecycle.status is PatternLifecycleStatus.MONITORING:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "新規購入の初期期間を過ぎたため、保有管理として経過を監視します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lifecycle.status is PatternLifecycleStatus.OVEREXTENDED:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "上抜け後の値幅を消化しているため、新規追随を避けて押し目を待ちます",
                    tuple(reasons),
                    tuple(cautions),
                )
            if freshness.status is CheckStatus.UNAVAILABLE:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "日足データが古いため、更新後の再確認を優先します",
                    tuple(reasons),
                    tuple(cautions),
                )
            earnings = next(check for check in checks if check.key == "days_to_earnings")
            if (
                earnings.value is not None
                and 0 <= earnings.value <= profile.earnings_exclusion_days
            ):
                reasons.append(f"{int(earnings.value)}日後に決算発表予定があります")
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "分析期間内に決算発表があるため、通過後の確認を優先します",
                    tuple(reasons),
                    tuple(cautions),
                )
            market = next(check for check in checks if check.key == "market_trend_score")
            if market.value is not None and market.value < -10:
                reasons.append(f"TOPIXトレンドは{market.value:.1f}点です")
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "市場全体が下向きのため、上抜けの定着を確認します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lead.breakout_kind is BreakoutKind.GAP_DRIVEN:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "大きな窓開けを伴うため、イベント内容の確認を優先します",
                    tuple(reasons),
                    (
                        "決算・適時開示の種別は現在のデータだけでは特定できません",
                        *cautions,
                    ),
                )
            if lead.volume_ratio is None or lead.volume_ratio < self.volume_confirmation_threshold:
                reasons.append("出来高倍率1.5倍の確認条件を満たしていません")
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "上向きパターンは完成していますが、出来高の裏付けが不足しています",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lead.fit_score < self.minimum_fit_score:
                reasons.append("形の一致度が購入候補の基準に達していません")
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "パターンの形を追加観察します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if lead.breakout_atr is None or lead.breakout_atr < self.minimum_breakout_atr:
                reasons.append("ブレイク幅が0.1 ATRの確認条件を満たしていません")
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    evidence_score,
                    "上抜け幅が小さいため、定着を確認します",
                    tuple(reasons),
                    tuple(cautions),
                )
            reasons.append(f"出来高が平常時中央値の{lead.volume_ratio:.2f}倍です")
            reasons.append(f"上抜け幅は{lead.breakout_atr:.2f} ATRです")
            return InvestmentDecision(
                InvestmentAction.BUY_CANDIDATE,
                evidence_score,
                "パターン、出来高、上抜け幅が購入候補の条件を満たしました",
                tuple(reasons),
                tuple(cautions),
            )

        if transition.phase is TransitionPhase.EARLY_REVERSAL:
            reasons = [condition.description for condition in transition.conditions]
            if freshness.status is CheckStatus.UNAVAILABLE:
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    round(transition.readiness_score, 1),
                    "日足データが古いため、更新後に転換初動を再確認します",
                    tuple(reasons),
                    tuple(cautions),
                )
            if transition.current_price < transition.trigger_price:
                reasons.append(
                    f"終値{transition.current_price:.2f}は転換水準"
                    f"{transition.trigger_price:.2f}の直前です"
                )
                return InvestmentDecision(
                    InvestmentAction.WATCH,
                    round(transition.readiness_score, 1),
                    "転換水準へ接近し出来高も増えていますが、上抜け前です",
                    tuple(reasons),
                    tuple(cautions),
                )
            if transition.risk_reward_ratio is not None:
                reasons.append(f"参考リスクリワードは{transition.risk_reward_ratio:.2f}です")
            return InvestmentDecision(
                InvestmentAction.WATCH,
                round(transition.readiness_score, 1),
                "転換初動は確認しましたが、完成ブレイクの価格・出来高条件を待ちます",
                tuple(reasons),
                tuple(cautions),
            )
        if transition.phase is TransitionPhase.ONE_GATE_REMAINING:
            next_condition = transition.next_condition
            return InvestmentDecision(
                InvestmentAction.WATCH,
                round(transition.readiness_score, 1),
                "上昇転換の条件はあと1つです",
                (() if next_condition is None else (next_condition.description,)),
                tuple(cautions),
            )
        if transition.phase in {
            TransitionPhase.BOTTOMING,
            TransitionPhase.PREPARING,
        }:
            return InvestmentDecision(
                InvestmentAction.WATCH,
                round(transition.readiness_score, 1),
                transition.summary,
                tuple(
                    condition.description
                    for condition in transition.conditions
                    if not condition.satisfied
                ),
                tuple(cautions),
            )
        if direction is Direction.DOWN:
            return InvestmentDecision(
                InvestmentAction.AVOID_NEW_BUY,
                round(evidence_score, 1),
                "下落要因が優勢なため、新規購入をいったん避けます",
                ("完成済み下降パターンはありませんが、複数のテクニカル要因が下向きです",),
                tuple(cautions),
            )
        return InvestmentDecision(
            InvestmentAction.WATCH,
            round(evidence_score, 1),
            "完成済みブレイクパターンを待ちます",
            ("移動平均などの方向だけでは購入候補にしません",),
            tuple(cautions),
        )

    @staticmethod
    def _decide_position_entry(
        assessment: PositionEntryAssessment,
        direction: Direction,
        direction_score: float,
        freshness: EquityCheck,
        checks: Sequence[EquityCheck],
        cautions: Sequence[str],
    ) -> InvestmentDecision:
        reasons = [condition.description for condition in assessment.conditions]
        evidence_score = round(
            (assessment.readiness_score + direction_score) / 2,
            1,
        )
        if assessment.phase is PositionEntryPhase.TREND_BROKEN:
            return InvestmentDecision(
                (
                    InvestmentAction.AVOID_NEW_BUY
                    if direction is Direction.DOWN
                    else InvestmentAction.WATCH
                ),
                evidence_score,
                assessment.summary,
                tuple(reasons),
                tuple(cautions),
            )
        if freshness.status is CheckStatus.UNAVAILABLE:
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "日足データが古いため、押し目条件を更新後に再確認します",
                tuple(reasons),
                tuple(cautions),
            )

        earnings = next(check for check in checks if check.key == "days_to_earnings")
        if earnings.value is not None and 0 <= earnings.value <= 5:
            reasons.append(f"{int(earnings.value)}日後に決算発表予定があります")
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "決算直前のため、押し目候補でも通過後の確認を優先します",
                tuple(reasons),
                tuple(cautions),
            )
        market = next(check for check in checks if check.key == "market_trend_score")
        if market.value is not None and market.value < -10:
            reasons.append(f"TOPIXトレンドは{market.value:.1f}点です")
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "市場全体が下向きのため、支持帯での定着を追加確認します",
                tuple(reasons),
                tuple(cautions),
            )
        relative = next(check for check in checks if check.key == "relative_strength")
        if relative.value is not None and relative.value < -5:
            reasons.append(f"TOPIX相対力は{relative.value:+.2f}%です")
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "市場対比の弱さが大きいため、反発の継続を追加確認します",
                tuple(reasons),
                tuple(cautions),
            )
        relative_short = next(check for check in checks if check.key == "relative_strength_short")
        if relative_short.value is not None and relative_short.value < -3:
            reasons.append(f"短期TOPIX相対力は{relative_short.value:+.2f}%です")
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "直近20営業日の市場対比が弱いため、反発の継続を待ちます",
                tuple(reasons),
                tuple(cautions),
            )
        falling_lows = next(
            (
                condition
                for condition in assessment.conditions
                if condition.key == "falling_lows_stopped" and not condition.satisfied
            ),
            None,
        )
        if falling_lows is not None:
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "陽線反発でも安値切り下げが続いているため、下げ止まり確認を待ちます",
                tuple(reasons),
                tuple(cautions),
            )
        if assessment.phase is PositionEntryPhase.PULLBACK_CANDIDATE and (
            assessment.risk_reward_ratio is None or assessment.risk_reward_ratio < 1.5
        ):
            ratio_text = (
                "算出不可"
                if assessment.risk_reward_ratio is None
                else f"{assessment.risk_reward_ratio:.2f}"
            )
            reasons.append(f"上値抵抗までのリワード／リスクは{ratio_text}です")
            return InvestmentDecision(
                InvestmentAction.WATCH,
                evidence_score,
                "支持帯反発は確認しましたが、上値余地が小さいため条件付きです",
                tuple(reasons),
                tuple(cautions),
            )

        if assessment.phase is PositionEntryPhase.PULLBACK_CANDIDATE:
            nearest = next(
                (support for support in assessment.supports if support.touched and support.held),
                assessment.supports[0] if assessment.supports else None,
            )
            if nearest is not None:
                reasons.append(
                    f"{nearest.label}の支持候補帯"
                    f"{nearest.lower:.2f}〜{nearest.upper:.2f}を維持しました"
                )
            return InvestmentDecision(
                InvestmentAction.BUY_CANDIDATE,
                evidence_score,
                assessment.summary,
                tuple(reasons),
                tuple(cautions),
            )
        if assessment.phase is PositionEntryPhase.SUPPORT_TEST:
            summary = "支持候補を試していますが、反発確認前のため様子見です"
        elif assessment.phase is PositionEntryPhase.APPROACHING_SUPPORT:
            summary = "支持候補へ接近中です。接触後の終値維持と反発を待ちます"
        elif assessment.phase is PositionEntryPhase.TREND_EXTENDED:
            summary = "中期上昇トレンドですが、押し目から離れているため追随を急ぎません"
        else:
            summary = assessment.summary
        if assessment.next_condition is not None:
            reasons.append(f"次の確認条件：{assessment.next_condition.description}")
        return InvestmentDecision(
            InvestmentAction.WATCH,
            evidence_score,
            summary,
            tuple(reasons),
            tuple(cautions),
        )

    @classmethod
    def _current_patterns(
        cls,
        patterns: Sequence[PatternDetection],
        lifecycles: Sequence[PatternLifecycleAssessment],
    ) -> list[PatternDetection]:
        """最新検出群から終了・弱化した下降だけを除き、古い検出は復活させない。"""
        inactive = {
            (item.pattern_type, item.detected_at)
            for item in lifecycles
            if item.status in {
                PatternLifecycleStatus.FAILED,
                PatternLifecycleStatus.WEAKENING,
                PatternLifecycleStatus.TARGET_REACHED,
                PatternLifecycleStatus.EXPIRED,
            }
        }
        return [
            item for item in cls._latest_patterns(patterns)
            if item.direction is not Direction.DOWN
            or (item.pattern_type, item.detected_at) not in inactive
        ]

    @staticmethod
    def _latest_patterns(patterns: Sequence[PatternDetection]) -> list[PatternDetection]:
        if not patterns:
            return []
        latest_date = max(item.detected_at for item in patterns)
        return [item for item in patterns if item.detected_at == latest_date]

    @staticmethod
    def _relative_checks(
        context: AnalysisContext,
        bars: Sequence[DailyBar],
        horizon_days: int,
    ) -> tuple[EquityCheck, EquityCheck, EquityCheck]:
        profile = get_horizon_profile(horizon_days)
        market_bars = [
            bar for bar in context.market_bars if not bars or bar.trade_date <= bars[-1].trade_date
        ]
        metrics = calculate_market_relative_metrics(bars, market_bars, profile.market_window)
        if metrics is None:
            unavailable = (
                CheckStatus.PLAN_UNAVAILABLE
                if context.jquants_plan == "free"
                else CheckStatus.PENDING_DATA
            )
            message = "TOPIXとの共通取引日が不足しているため、まだ計算できません"
            short_message = "直近20営業日のTOPIX相対力もまだ計算できません"
            return (
                EquityCheck(
                    "relative_strength",
                    "TOPIX相対力",
                    unavailable,
                    None,
                    "%",
                    message,
                ),
                EquityCheck(
                    "relative_strength_short",
                    "短期TOPIX相対力",
                    unavailable,
                    None,
                    "%",
                    short_message,
                ),
                EquityCheck(
                    "beta_topix",
                    "対TOPIXベータ",
                    unavailable,
                    None,
                    "倍",
                    message,
                ),
            )
        relative = EquityCheck(
            "relative_strength",
            "TOPIX相対力",
            CheckStatus.EVALUATED,
            metrics.relative_strength_percent,
            "%",
            f"{metrics.window}営業日で対象株{metrics.stock_return_percent:+.2f}%、"
            f"TOPIX{metrics.market_return_percent:+.2f}%との差です",
        )
        short_window = 20
        short_metrics = calculate_market_relative_metrics(bars, market_bars, short_window)
        relative_short = EquityCheck(
            "relative_strength_short",
            "短期TOPIX相対力",
            (CheckStatus.EVALUATED if short_metrics is not None else CheckStatus.PENDING_DATA),
            (short_metrics.relative_strength_percent if short_metrics is not None else None),
            "%",
            (
                f"直近{short_window}営業日の対象株とTOPIXの騰落率差です"
                if short_metrics is not None
                else "直近20営業日の共通取引日が不足しています"
            ),
        )
        beta = EquityCheck(
            "beta_topix",
            "対TOPIXベータ",
            CheckStatus.EVALUATED if metrics.beta is not None else CheckStatus.UNAVAILABLE,
            metrics.beta,
            "倍",
            (
                f"{metrics.window}営業日の共通取引日リターンから計算した"
                f"単回帰ベータは{metrics.beta:.2f}です"
                if metrics.beta is not None
                else "TOPIXの日次変動がないためベータを計算できません"
            ),
        )
        return relative, relative_short, beta

    @staticmethod
    def _market_check(
        context: AnalysisContext,
        bars: Sequence[DailyBar],
        horizon_days: int,
    ) -> EquityCheck:
        profile = get_horizon_profile(horizon_days)
        if context.jquants_plan == "free":
            return EquityCheck(
                "market_trend_score",
                "TOPIXトレンド",
                CheckStatus.PLAN_UNAVAILABLE,
                None,
                "点",
                "Freeプラン対象外です。TOPIX四本値にはLight以上が必要です",
            )
        market_bars = [
            bar for bar in context.market_bars if not bars or bar.trade_date <= bars[-1].trade_date
        ]
        if len(market_bars) <= profile.market_window:
            return EquityCheck(
                "market_trend_score",
                "TOPIXトレンド",
                CheckStatus.PENDING_DATA,
                None,
                "点",
                "Lightプランで利用可能です。TOPIX日足の同期後に有効になります",
            )
        change = float(market_bars[-1].close / market_bars[-profile.market_window - 1].close - 1)
        score_multiplier = 1000 / abs(profile.market_minimum_return_percent)
        score = max(-100.0, min(100.0, change * score_multiplier))
        return EquityCheck(
            "market_trend_score",
            "TOPIXトレンド",
            CheckStatus.EVALUATED,
            round(score, 1),
            "点",
            f"TOPIXの{profile.market_window}営業日騰落率は{change * 100:+.2f}%です",
        )

    @staticmethod
    def _earnings_check(
        context: AnalysisContext,
        bars: Sequence[DailyBar],
        horizon_days: int,
    ) -> EquityCheck:
        profile = get_horizon_profile(horizon_days)
        if context.earnings_undecided:
            return EquityCheck(
                "days_to_earnings", "決算までの日数", CheckStatus.PENDING_DATA,
                None, "日", "公表済みの決算予定が未定に変更されています",
            )
        if not context.earnings_synced and context.next_earnings_date is None:
            return EquityCheck(
                "days_to_earnings",
                "決算までの日数",
                CheckStatus.PENDING_DATA,
                None,
                "日",
                "Lightプランで利用可能です。決算予定日の同期後に有効になります",
            )
        if context.next_earnings_date is None or not bars:
            return EquityCheck(
                "days_to_earnings",
                "決算までの日数",
                CheckStatus.PENDING_DATA,
                None,
                "日",
                "将来の決算予定は未確認です。期間内に決算がないとは限りません",
            )
        days = (context.next_earnings_date - bars[-1].trade_date).days
        if 0 <= days <= profile.earnings_exclusion_days:
            status = CheckStatus.PARTIAL
            description = (
                f"次回決算予定まで{days}日です。"
                f"{profile.earnings_exclusion_days}日以内は"
                "購入候補を様子見へ変更します"
            )
        elif 0 <= days <= horizon_days:
            status = CheckStatus.PARTIAL
            description = f"次回決算予定まで{days}日です。分析期間内ですが警告表示にとどめます"
        else:
            status = CheckStatus.EVALUATED
            description = f"次回決算予定まで{days}日です"
        return EquityCheck(
            "days_to_earnings",
            "決算までの日数",
            status,
            float(days),
            "日",
            description,
        )
