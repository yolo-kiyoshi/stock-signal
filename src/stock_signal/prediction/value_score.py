"""投資妙味を6要素で説明する。点数は予測確率や売買指示ではない。"""

STYLES = {
    "押し目": (20, 20, 20, 20, 15, 5),
    "安値圏": (25, 15, 20, 20, 15, 5),
    "ブレイクアウト": (10, 25, 15, 15, 15, 20),
    "成長株": (10, 20, 10, 40, 15, 5),
    "バランス": (15, 20, 15, 20, 20, 10),
}
CAUTION = {"業績悪化警戒", "支持線崩壊", "下落継続"}


def score(row):
    """位置・トレンド・反発・財務・損益比・市場の順に配点する。"""
    if row["state"] == "資料不足" or any(
        row.get(k) is None
        for k in (
            "market",
            "relative",
            "ma25",
            "ma75",
            "ma200",
            "d20_high",
            "d60_high",
            "d20_low",
            "year_position",
            "rsi",
        )
    ):
        return None
    price = row["close"]
    pull = -row["d60_draw"]
    low = row["year_position"]
    position = 12 if 5 <= pull <= 20 else 6 if 2 <= pull < 5 or 20 < pull <= 30 else 0
    position += 4 * int(low <= 60) + 4 * int(abs(row["gap25"]) <= 3)
    trend = (
        10 * int(row["trend"])
        + 5 * int(row["ma75"] >= row["ma200"])
        + 5 * int(price >= row["ma75"])
    )
    reversal = (
        10 * int(row["bounce"])
        + 5 * int(row["touch"])
        + 5 * int(row["rsi"] >= 40 and row["rsi"] < 70)
    )
    financial = {"警戒": 0, "増収増益": 20, "横ばい等": 10}.get(row["financial"])
    market = 3 * int(row["relative"] >= 0) + 2 * int(row["market"] > -3)
    levels = price_levels(row)
    rr = levels["rr"]
    reward = 0 if rr is None else 15 if rr >= 2 else 10 if rr >= 1.5 else 5 if rr >= 1 else 0
    parts = [position, trend, reversal, financial, reward, market]
    caps = []
    if row["state"] in CAUTION:
        caps.append((24, "下落・財務の警戒条件"))
    if row["financial"] == "未確認":
        caps.append((69, "財務未確認"))
    if not row["bounce"]:
        caps.append((69, "反発未確認"))
    if row["state"] == "過熱警戒":
        caps.append((54, "過熱警戒"))
    if rr is None or rr < 1.5:
        caps.append((69, "上値余地・損益比の確認待ち"))
    cap = min((n for n, _ in caps), default=100)
    scores = {}
    for name, weights in STYLES.items():
        ratio = [(v or 0) / maximum for v, maximum in zip(parts, STYLES["押し目"], strict=True)]
        if name == "安値圏":
            ratio[0] = 1 - low / 100
        if name == "ブレイクアウト":
            ratio[0] = low / 100
        scores[name] = min(cap, round(sum(w * v for w, v in zip(weights, ratio, strict=True))))
    return dict(
        parts=parts, scores=scores, cap=cap, reasons=[reason for _, reason in caps], **levels
    )


def price_levels(row):
    """支持候補の周囲と損益比2以上を両立する現在値以下の区間を探す。"""
    price = row["close"]
    atr = row["atr"]
    ceiling = min((v for v in (row["d20_high"], row["d60_high"]) if v > price), default=None)
    levels = dict(target=ceiling, rr=None, stop=None, zone=None)
    if not ceiling or atr <= 0 or row["state"] in CAUTION:
        return levels
    candidates = [
        ("20日安値", row["d20_low"]),
        ("60日安値", row["d60_low"]),
        ("25日線", row["ma25"]),
        ("75日線", row["ma75"]),
    ]
    for name, center in sorted(candidates, key=lambda pair: pair[1], reverse=True):
        if center > price or center <= atr:
            continue
        stop = center - atr
        lower = center - 0.35 * atr
        upper = min(center + 0.35 * atr, price, (ceiling + 2 * stop) / 3)
        if levels["stop"] is None:
            levels.update(stop=stop, rr=(ceiling - price) / (price - stop))
        if upper >= lower:
            levels.update(
                stop=stop,
                rr=(ceiling - price) / (price - stop),
                zone=dict(lower=lower, upper=upper, source=name),
            )
            break
    return levels


def profiles(rows, day):
    """直前の市場日との同一条件での増減を計算する。"""
    result = {}
    for symbol, values in rows.items():
        current = values.get(day)
        if not current:
            continue
        dates = sorted(d for d in values if d < day)
        before = score(values[dates[-1]]) if dates else None
        detail = score(current)
        if detail:
            detail["change"] = (
                {k: v - before["scores"][k] for k, v in detail["scores"].items()} if before else {}
            )
            detail["previous_state"] = values[dates[-1]]["state"] if before else None
        result[symbol] = {**current, "detail": detail}
    return result
