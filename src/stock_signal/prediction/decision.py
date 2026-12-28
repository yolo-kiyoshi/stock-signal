"""検証済み予測から、予測分析専用の検討区分と根拠を作る。"""

from math import isfinite

POLICY_VERSION = "forecast-decision-v2"
BUY_HOLD_MIN = 0.60
BUY_RISK_MAX = 0.20
AVOID_RISK_MIN = 0.60
OUTCOMES = ("held_breakout", "failed_breakout", "invalidated_first", "no_event")


def _calibrated(item: dict) -> bool:
    """判定対象の維持・リスク両方について検証期間の校正を確認する。"""
    metrics = item.get("metrics")
    if not isinstance(metrics, dict):
        return False
    return all(
        type(value) in (float, int) and 0 <= value <= 0.15
        for value in (metrics.get("hold_calibration_error"), metrics.get("risk_calibration_error"))
    )


def classify_forecast(forecast: dict | None, horizon: int, *, stale: bool = False) -> dict:
    """期間ごとに分類し、無効化・失敗の強い根拠を購入側の根拠より優先する。"""
    if horizon not in (3, 5):
        raise ValueError("予測の検討区分は3または5営業日です")
    result = {
        "action": "watch",
        "evaluated": False,
        "horizon_days": horizon,
        "policy_version": POLICY_VERSION,
        "pattern_name": None,
        "hold_probability": None,
        "risk_probability": None,
        "evidence_count": 0,
        "sort_score": None,
        "status": "not_generated",
        "reason": "予測未生成のため判定保留です。日次更新後に確認してください。",
    }
    if stale:
        return {
            **result,
            "status": "stale",
            "reason": (
                "日足・予測の基準日が最新データと揃っていないか、"
                "更新後の照合待ちのため判定保留です。"
            ),
        }
    if forecast is None:
        return result
    status = forecast.get("status", "not_generated")
    messages = {
        "no_setup": "対象の形成中パターンがなく、先行予測による候補判定を保留しています。",
        "unadjusted_data": "調整済み日足が不足しているため判定保留です。",
        "insufficient_data": "学習・校正・検証に必要な標本が不足しているため判定保留です。",
    }
    if status in messages:
        return {**result, "status": status, "reason": messages[status]}
    items = [item for item in forecast.get("items", []) if item.get("horizon_days") == horizon]
    valid = []
    for item in items:
        probabilities = item.get("probabilities")
        if item.get("status") != "validated" or not isinstance(probabilities, dict):
            continue
        values = [probabilities.get(key) for key in OUTCOMES]
        if not all(type(p) in (int, float) and isfinite(p) and 0 <= p <= 1 for p in values):
            continue
        if abs(sum(values) - 1) > 1e-6:
            continue
        valid.append((item, values[0], values[1] + values[2]))
    if not valid:
        statuses = {item.get("status") for item in items}
        if "validated" in statuses:
            return {
                **result,
                "status": "invalid_prediction",
                "reason": "予測確率の欠損・整合性の問題があるため判定保留です。再生成が必要です。",
            }
        if "validation_failed" in statuses:
            return {
                **result,
                "status": "validation_failed",
                "reason": "予測モデルが検証基準に届いていないため判定保留です。",
            }
        if "insufficient_data" in statuses:
            return {
                **result,
                "status": "insufficient_data",
                "reason": messages["insufficient_data"],
            }
        return {**result, "reason": f"{horizon}営業日先の予測が未生成のため判定保留です。"}

    risks = [entry for entry in valid if entry[2] >= AVOID_RISK_MIN - 1e-12]
    qualified = [
        entry
        for entry in valid
        if entry[1] >= BUY_HOLD_MIN - 1e-12 and entry[2] <= BUY_RISK_MAX + 1e-12
    ]
    buys = [entry for entry in qualified if _calibrated(entry[0])]
    if risks:
        chosen = max(risks, key=lambda entry: (entry[2], -entry[1], entry[0].get("kind", "")))
        action = "avoid_new_buy"
    elif buys:
        chosen = max(buys, key=lambda entry: (entry[1], -entry[2], entry[0].get("kind", "")))
        action = "buy_candidate"
    else:
        chosen = max(
            qualified or valid, key=lambda entry: (entry[1], -entry[2], entry[0].get("kind", ""))
        )
        action = "watch"
    item, hold, risk = chosen
    name = item.get("name") or "形成中パターン"
    if action == "buy_candidate":
        reason = f"{name}の成立・維持、失敗・無効化、校正誤差が基準を満たすため購入候補です。"
    elif action == "avoid_new_buy":
        reason = f"{name}の失敗・無効化が回避水準以上のため、新規購入回避に分類します。"
    elif qualified:
        reason = f"{name}の維持またはリスクの校正が基準未達または未確認のため、様子見です。"
    elif hold < BUY_HOLD_MIN - 1e-12:
        reason = f"{name}の成立・維持が候補基準の{BUY_HOLD_MIN:.0%}に届いていません。"
    else:
        reason = f"{name}の失敗・無効化が候補上限の{BUY_RISK_MAX:.0%}を超えています。"
    if risks and buys:
        reason += "別の形状の候補条件より、回避側の根拠を優先しています。"
    return {
        **result,
        "action": action,
        "evaluated": True,
        "status": "validated",
        "pattern_name": name,
        "hold_probability": hold,
        "risk_probability": risk,
        "evidence_count": len(valid),
        "sort_score": risk if risks else hold,
        "reason": reason,
    }
