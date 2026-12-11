"""検証済み予測から、予測分析専用の検討区分と根拠を作る。"""

from math import isfinite

POLICY_VERSION = "forecast-decision-v1"
BUY_HOLD_MIN = 0.60
BUY_RISK_MAX = 0.20
AVOID_RISK_MIN = 0.60
OUTCOMES = ("held_breakout", "failed_breakout", "invalidated_first", "no_event")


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

    risks = [entry for entry in valid if entry[2] >= AVOID_RISK_MIN]
    buys = [entry for entry in valid if entry[1] >= BUY_HOLD_MIN and entry[2] <= BUY_RISK_MAX]
    if risks:
        chosen = max(risks, key=lambda entry: (entry[2], -entry[1], entry[0].get("kind", "")))
        action = "avoid_new_buy"
    elif buys:
        chosen = max(buys, key=lambda entry: (entry[1], -entry[2], entry[0].get("kind", "")))
        action = "buy_candidate"
    else:
        chosen = max(valid, key=lambda entry: (entry[1], -entry[2], entry[0].get("kind", "")))
        action = "watch"
    item, hold, risk = chosen
    name = item.get("name") or "形成中パターン"
    reason = {
        "buy_candidate": (
            f"{name}の成立・維持が候補水準を満たし、"
            "失敗・無効化が低いため購入候補です。"
        ),
        "avoid_new_buy": f"{name}の失敗・無効化が回避水準以上のため、新規購入回避に分類します。",
        "watch": (
            f"{name}の予測は購入候補・回避の条件に届かず、確認待ちです。"
        ),
    }[action]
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
