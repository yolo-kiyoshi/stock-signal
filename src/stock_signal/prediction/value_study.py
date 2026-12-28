"""価格位置と押し目分類の全市場比較。全条件を固定し、期間別に集計する。"""

import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sqlalchemy import select

from stock_signal.database import load_daily_bars
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import daily_bars, financial_disclosures
from stock_signal.prediction.value import STATES, classify_pullbacks, positions

HORIZONS = (5, 10, 20, 60)


def conditions(f):
    low = f.year_position <= 25
    return {
        "全標本": f.close > 0,
        **{f"年初来安値+{n}%以内": f.ytd_rise <= n for n in (5, 10, 20)},
        **{f"52週位置{n}%以下": f.year_position <= n for n in (10, 20, 30)},
        **{f"60日高値から{n}%以上下落": f.d60_draw <= -n for n in (5, 10, 15, 20, 30)},
        **{f"{n}日線±2%": f[f"gap{n}"].abs() <= 2 for n in (25, 75, 200)},
        **{f"RSI{n}以下": f.rsi <= n for n in (20, 30, 40)},
        "安値圏・反発確認": low & f.bounce,
        "安値圏・反発未確認": low & ~f.bounce,
        "安値圏・増収増益": low & (f.financial == "増収増益"),
        "安値圏・その他の財務確認済み": low & f.financial.isin(["横ばい等", "警戒"]),
        "市場調整時": f.market <= -3,
        "市場平常時": f.market > -3,
        **{name: f.state == name for name in STATES},
    }


def measure(f, boundary):
    """共通日付で分割し、境界を越えるラベルと市場日欠損を除く。"""
    result = {}
    masks = {k: v.to_numpy() for k, v in conditions(f).items()}
    ready = (f.state != "資料不足").to_numpy()
    for h in HORIZONS:
        entry = f.open.shift(-1)
        net = ((f.close.shift(-h) / entry - 1) * 100 - 0.2).to_numpy()
        adverse = ((f.low.rolling(h).min().shift(-h) / entry - 1) * 100).to_numpy()
        valid = ready & (f.seq.shift(-h) - f.seq == h).to_numpy()
        for part, dates in (
            ("前半", f.index.to_series().shift(-h) < boundary),
            ("後半", f.index >= boundary),
        ):
            eligible = valid & np.asarray(dates)
            for name, mask in masks.items():
                selected = eligible & mask
                values = net[selected]
                if len(values):
                    result[part, h, name] = (
                        len(values),
                        int((values > 0).sum()),
                        float(values.sum()),
                        float(adverse[selected].min()),
                    )
    return result


def _extract(pair, url, market, boundary, study):
    symbol, records = pair
    bars = load_daily_bars(url, symbol, provider="jquants")
    if len(bars) < 20:
        return {}, {}
    frame = classify_pullbacks(positions(bars, market, records))
    recent = frame.loc[frame.index.isin(market.index[-2:])]
    rows = {
        str(day.date()): {k: None if pd.isna(v) else v for k, v in values.items()}
        for day, values in recent.to_dict("index").items()
    }
    return rows, measure(frame, boundary) if study else {}


def universe(url):
    """保存された市場日、銘柄、当時利用可能な開示を揃える。"""
    topix = load_daily_bars(url, "TOPIX", provider="jquants")
    if len(topix) < 2:
        raise ValueError("TOPIXの履歴が不足しています")
    market = pd.Series(
        [float(b.close) for b in topix], index=pd.DatetimeIndex([b.trade_date for b in topix])
    )
    boundary = market.index[int(len(market) * 0.8)]
    records = defaultdict(list)
    with get_engine(url).connect() as conn:
        symbols = conn.scalars(
            select(daily_bars.c.symbol)
            .where(daily_bars.c.provider == "jquants", daily_bars.c.symbol != "TOPIX")
            .distinct()
            .order_by(daily_bars.c.symbol)
        ).all()
        for row in conn.execute(
            select(financial_disclosures).where(financial_disclosures.c.provider == "jquants")
        ):
            seen = row.first_seen_at.astimezone(ZoneInfo("Asia/Tokyo")).date()
            records[row.symbol].append((max(seen, row.disclosed_date), row.payload))
    inputs = [(s, sorted(records[s], key=lambda t: t[0])) for s in symbols]
    return market, boundary, inputs


def run(url, *, study=True, workers=4):
    """全保存銘柄を処理し、検証結果と直近2日分の特徴量を分離する。"""
    market, boundary, inputs = universe(url)
    symbols = [symbol for symbol, _ in inputs]
    extract = partial(_extract, url=url, market=market, boundary=boundary, study=study)
    latest = {}
    totals = defaultdict(lambda: [0, 0, 0.0, 0.0])
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
        for i, (rows, stats) in enumerate(pool.map(extract, inputs, chunksize=12)):
            if rows:
                latest[symbols[i]] = rows
            for key, (n, w, net, worst) in stats.items():
                agg = totals[key]
                agg[0] += n
                agg[1] += w
                agg[2] += net
                agg[3] = min(agg[3], worst)
            if i % 500 == 499:
                print(i + 1, flush=True, file=sys.stderr)
    report = dict(
        symbols=len(symbols),
        start=str(market.index[0].date()),
        boundary=str(boundary.date()),
        end=str(market.index[-1].date()),
        cost_bps=20,
        results=[
            dict(
                period=p, horizon=h, condition=k, count=n, win_rate=w / n, mean=net / n, worst=worst
            )
            for (p, h, k), (n, w, net, worst) in sorted(totals.items())
        ],
    )
    return report, latest
