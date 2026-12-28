"""調整済み日足から、価格位置と下落・反発の状態を基準日ごとに算出する。"""

import numpy as np
import pandas as pd

from stock_signal.analysis.indicators import wilder_rsi_series
from stock_signal.fundamentals import evaluate_financials

STATES = (
    "支持線崩壊",
    "業績悪化警戒",
    "下落継続",
    "売られすぎ反転",
    "支持線反発",
    "業績好調・株価調整",
    "上昇基調の押し目",
    "市場連動調整",
    "底固め",
    "過熱警戒",
    "中立",
)


def fundamentals(index, records):
    """開示日と初回取得日の両方を過ぎた情報だけで増収増益を確認する。"""
    result = np.full(len(index), "未確認", dtype=object)
    if not records:
        return result
    visible = []
    for i, day in enumerate(index):
        while len(visible) < len(records) and records[len(visible)][0] < day.date():
            visible.append(records[len(visible)][1])
        if not visible:
            continue
        report = evaluate_financials(visible, day.date(), None)
        m = report["metrics"]
        if (
            not report["disclosed_date"]
            or (day.date() - pd.Timestamp(report["disclosed_date"]).date()).days > 150
        ):
            continue
        if report["status"] == "caution" or report["event_status"] == "hold":
            result[i] = "警戒"
        elif all(m.get(k) is not None for k in ("op_yoy_percent", "sales_yoy_percent")):
            result[i] = (
                "増収増益" if min(m["op_yoy_percent"], m["sales_yoy_percent"]) > 0 else "横ばい等"
            )
    return result


def positions(bars, market, records=()):
    """日足は昇順。市場日欠損をまたぐ範囲は完全な期間として扱わない。"""
    idx = pd.DatetimeIndex([b.trade_date for b in bars])
    if (
        idx.has_duplicates
        or not idx.is_monotonic_increasing
        or any(not b.is_adjusted for b in bars)
    ):
        raise ValueError("昇順の調整済み日足が必要です")
    f = pd.DataFrame(
        {
            key: [float(getattr(b, key)) for b in bars]
            for key in ("open", "high", "low", "close", "volume")
        },
        index=idx,
    )
    c = f.close
    f["rsi"] = wilder_rsi_series(bars)
    # 市場日に連番を振り、個別銘柄の欠落期間を識別する。
    seq = pd.Series(market.index.get_indexer(idx), index=idx)
    f["seq"] = seq

    def bounds(prefix, low, high, valid):
        f[prefix + "_low"] = low.where(valid)
        f[prefix + "_high"] = high.where(valid)
        f[prefix + "_rise"] = (100 * (c / low - 1)).where(valid)
        f[prefix + "_draw"] = (100 * (c / high - 1)).where(valid)
        f[prefix + "_position"] = (100 * (c - low) / (high - low).replace(0, np.nan)).where(valid)

    year = idx.year
    start = (
        pd.Series(np.arange(len(market)), index=market.index)
        .groupby(market.index.year)
        .transform("min")
    )
    complete = (seq - start.reindex(idx) == f.groupby(year).cumcount()) & (
        year > market.index[0].year
    )
    bounds("ytd", f.low.groupby(year).cummin(), f.high.groupby(year).cummax(), complete)
    expected = market.rolling("364D").count().reindex(idx)
    bounds(
        "year",
        f.low.rolling("364D").min(),
        f.high.rolling("364D").max(),
        (idx >= market.index[0] + pd.Timedelta(days=364)) & (c.rolling("364D").count() == expected),
    )
    for n in (20, 60):
        bounds(f"d{n}", f.low.rolling(n).min(), f.high.rolling(n).max(), seq.diff(n - 1) == n - 1)
    for n in (25, 75, 200):
        ma = c.rolling(n).mean().where(seq.diff(n - 1) == n - 1)
        f[f"ma{n}"] = ma
        f[f"gap{n}"] = 100 * (c / ma - 1)
    tr = np.maximum(f.high, c.shift()) - np.minimum(f.low, c.shift())
    f["atr"] = tr.rolling(20).mean()
    f["market"] = market.pct_change(20, fill_method=None).reindex(idx) * 100
    f["relative"] = c.pct_change(20, fill_method=None) * 100 - f.market
    f["financial"] = fundamentals(idx, records)
    return f


def classify_pullbacks(f):
    """警戒を優先し、調整幅だけでは反発とみなさない。"""
    c = f.close
    prior = f.d20_low.shift()
    f["trend"] = (f.ma75 > f.ma75.shift(5)) & (c >= f.ma200)
    f["bounce"] = (f.low >= f.low.shift()) & (c > c.shift()) & (c > f.open)
    f["dip"] = f.d60_draw <= -5
    f["breakdown"] = (c < prior) & (f.volume > 1.5 * f.volume.shift().rolling(20).median())
    f["falling"] = (c < f.ma75) & (f.ma75 < f.ma75.shift(5)) & (f.low <= prior)
    f["touch"] = ((f.low - prior).abs() <= 0.5 * f.atr) & (c >= prior)
    f["state"] = np.select(
        [
            f.breakdown,
            f.financial == "警戒",
            f.falling,
            f.bounce & (f.rsi.shift() <= 30) & (f.rsi > f.rsi.shift()),
            f.bounce & f.touch,
            f.dip & (f.financial == "増収増益"),
            f.dip & f.trend & (c >= f.ma75 - f.atr),
            f.dip & (f.market <= -3) & (f.relative >= 0),
            (f.year_position <= 25)
            & (f.low.rolling(5).min() >= prior.shift(4))
            & (f.d20_draw >= -10),
            (f.gap25 >= 8) | (f.rsi >= 75),
        ],
        STATES[:-1],
        default=STATES[-1],
    )
    f.loc[(f.seq.diff(199) != 199) | f.year_position.isna() | (f.atr <= 0), "state"] = "資料不足"
    return f
