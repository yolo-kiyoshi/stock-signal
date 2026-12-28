"""5日スイングの状況、予測の強さ、監視する戦略を分けて分類する。"""

from math import isfinite


def strength(decision):
    """検証を通った維持と失敗・無効化を別々に評価する。"""
    if not decision["evaluated"]:
        return "判定不能"
    risk = decision["risk_probability"]
    hold = decision["hold_probability"]
    if risk >= 0.60 - 1e-12:
        return "強い下落警戒"
    if risk >= 0.40 - 1e-12:
        return "下落警戒"
    for minimum, cap, name in (
        (0.60, 0.15, "強い上昇期待"),
        (0.50, 0.20, "上昇期待"),
        (0.40, 0.20, "上昇兆候"),
        (0.30, 0.25, "形成監視"),
    ):
        if hold >= minimum - 1e-12 and risk <= cap + 1e-12:
            return name
    return "方向感なし"


def positive(value):
    return type(value) in (float, int) and isfinite(value) and value > 0


def classify(decision, setup, analysis):
    """検討上位は同日スイングの最終候補に限定し、反転・押し目・突破を区別する。"""
    rating = strength(decision)
    a = analysis or {}
    t = a.get("transition_readiness") or {}
    pb = a.get("swing_pullback") or {}
    phase = t.get("phase")
    pull = pb.get("phase")
    stage = a.get("entry_stage")
    research = a.get("research") or {}
    financial = research.get("financials") or {}
    metrics = financial.get("metrics") or {}
    growth = financial.get("status") == "reviewed" and all(
        positive(metrics.get(k)) for k in ("sales_yoy_percent", "op_yoy_percent", "eps_yoy_percent")
    )
    price = t.get("current_price") or pb.get("current_price")
    trigger = setup.get("trigger")
    stop = setup.get("invalidation")
    target = None
    strategy = "未特定"

    def result(grade, reason, next_step):
        rr = None
        loss = None
        if positive(price) and positive(stop) and stop < price:
            loss = (price - stop) / price * 100
            if positive(target) and target > price:
                rr = (target - price) / (price - stop)
        return dict(
            grade=grade,
            strategy=strategy,
            rating=rating,
            reason=reason,
            next_step=next_step,
            trigger=trigger,
            stop=stop,
            target=target,
            rr=rr,
            loss=loss,
            growth=growth and grade != "N",
            price=price,
        )

    if decision["status"] == "stale":
        return result("N", decision["reason"], "日足と予測の再照合を待つ")
    if a.get("action") == "avoid_new_buy" or rating in ("下落警戒", "強い下落警戒"):
        return result(
            "F",
            a.get("summary")
            if a.get("action") == "avoid_new_buy"
            else "失敗・無効化が40%以上です。",
            "警戒根拠の解消と支持線の回復を確認",
        )
    if not decision["evaluated"] and decision["status"] != "no_setup":
        return result("N", decision["reason"], "データ更新と検証通過を待つ")
    if not a and not setup:
        return result("N", "同日の市場分析と形成情報がありません。", "同日の市場分析を確認")
    if financial.get("event_status") == "hold" or financial.get("status") == "caution":
        return result("F", "決算・財務に警戒条件があります。", "開示と業績の再評価を待つ")
    if a.get("action") == "buy_candidate" and research.get("screening_status") == "candidate":
        strategy = "押し目反発" if a.get("entry_strategy") == "swing_pullback" else "ブレイクアウト"
        trigger = pb.get("current_price") if strategy == "押し目反発" else t.get("trigger_price")
        stop = a.get("execution_stop_price")
        target = a.get("expected_target_price")
        ready = result(
            "A",
            a.get("summary") or "スイングの検討条件を満たしました。",
            "出来高・決算日・許容損失を再確認",
        )
        if (
            (ready["rr"] or 0) >= 2
            and financial.get("status") == "reviewed"
            and (stage == "entry_ready" and decision["action"] == "buy_candidate")
        ):
            return result(
                "S",
                "スイングと予測の両方で候補、財務確認済み、損益比2以上です。",
                "基準価格からの乖離と許容損失を確認",
            )
        return ready
    if stage == "wait_for_pullback" or (
        a.get("direction") == "up"
        and pull in {"trend_extended", "support_test", "approaching_support", "pullback_candidate"}
    ):
        strategy = "押し目反発"
        trigger = next(
            (
                s["level"]
                for s in pb.get("supports", [])
                if s.get("level") and price and s["level"] <= price
            ),
            None,
        )
        stop = pb.get("invalidation_price")
        target = pb.get("target_price")
        return result(
            "C",
            pb.get("summary") or "上昇後の価格調整を待つ段階です。",
            (pb.get("next_condition") or {}).get("description") or "支持線の維持と反発を確認",
        )
    if (
        setup
        and (
            setup.get("distance_atr", 99) <= 1
            or rating in {"強い上昇期待", "上昇期待", "上昇兆候", "形成監視"}
        )
    ) or phase == "one_gate_remaining":
        if not setup:
            trigger, stop, target = (
                t.get("trigger_price"),
                t.get("invalidation_price"),
                t.get("target_price"),
            )
        strategy = "底打ち反転" if setup.get("kind") == "double_bottom" else "ブレイクアウト"
        return result(
            "B",
            setup.get("name", "転換パターン") + "の成立を監視中です。",
            "終値での上抜け、出来高増加、スイングの全条件を確認",
        )
    trigger, stop, target = (
        t.get("trigger_price"),
        t.get("invalidation_price"),
        t.get("target_price"),
    )
    if a.get("bullish_divergence") or phase in ("bottoming", "preparing", "early_reversal"):
        strategy = "先行反転" if a.get("bullish_divergence") else "底打ち反転"
        return result(
            "D",
            "RSIの強気逆行を検出しました。" if a.get("bullish_divergence") else t["summary"],
            (t.get("next_condition") or {}).get("label") or "安値切り上げと戻り高値の突破を確認",
        )
    if a.get("direction") == "flat" and pull == "support_test":
        strategy = "レンジ反発"
    elif a.get("direction") == "up":
        strategy = "上昇トレンド継続"
    elif growth:
        strategy = "業績成長"
    return result(
        "E",
        a.get("summary") or "監視条件に届いていません。",
        "新しい形状の成立または出来高の変化を確認",
    )
