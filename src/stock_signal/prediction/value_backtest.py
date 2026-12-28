"""日次台帳から独立して、当時利用可能な情報で全銘柄を再採点する。"""

import csv
import json
import os
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context
from pathlib import Path

import numpy as np

from stock_signal.database import load_daily_bars
from stock_signal.prediction.value import classify_pullbacks, positions
from stock_signal.prediction.value_score import STYLES, score
from stock_signal.prediction.value_study import HORIZONS, universe

ROOT = Path("reports/private/value-replay")
TRIALS = {
    "基調重視": (15, 30, 15, 20, 15, 5),
    "反発重視": (15, 15, 30, 20, 15, 5),
    "位置重視": (30, 15, 15, 20, 15, 5),
    "損益比重視": (15, 15, 20, 20, 25, 5),
    "市場重視": (15, 20, 15, 20, 15, 15),
}
NAMES = [*STYLES, *TRIALS]


def replay(frame):
    """各行の点数を先に確定し、満期まで欠測のない場合のみ損益を付ける。"""
    ready = frame[frame.state != "資料不足"]
    output = []
    indices = []
    for day, row in ready.astype(object).where(ready.notna(), None).to_dict("index").items():
        detail = score(row)
        if not detail:
            continue
        ratios = [(v or 0) / m for v, m in zip(detail["parts"], STYLES["押し目"], strict=True)]
        trials = [
            min(detail["cap"], round(sum(w * r for w, r in zip(weights, ratios, strict=True))))
            for weights in TRIALS.values()
        ]
        output.append(
            [row["seq"], int(row["financial"] != "未確認"), *detail["scores"].values(), *trials]
        )
        indices.append(day)
    if not output:
        return None
    arrays = [np.array(output)]
    entry = frame.open.shift(-1)
    for h in HORIZONS:
        valid = frame.seq.shift(-h) - frame.seq == h
        net = (frame.close.shift(-h) / entry - 1) * 100 - 0.2
        adverse = (frame.low.rolling(h).min().shift(-h) / entry - 1) * 100
        arrays.extend(x.where(valid).loc[indices].to_numpy()[:, None] for x in (net, adverse))
    return np.hstack(arrays).astype("float32")


def extract(pair, url, market):
    symbol, records = pair
    bars = load_daily_bars(url, symbol, provider="jquants")
    if len(bars) < 200:
        return None
    return replay(classify_pullbacks(positions(bars, market, records)))


def collect(url):
    market, boundary, inputs = universe(url)
    ROOT.mkdir(parents=True, exist_ok=True)
    arrays = []
    with ProcessPoolExecutor(max_workers=6, mp_context=get_context("spawn")) as pool:
        for i, data in enumerate(
            pool.map(partial(extract, url=url, market=market), inputs, chunksize=10)
        ):
            if data is not None:
                arrays.append(data)
            if i % 500 == 499:
                print(i + 1, flush=True)
    meta = dict(
        dates=[str(d.date()) for d in market.index],
        split=int(market.index.get_loc(boundary)),
        symbols=len(inputs),
        eligible=len(arrays),
    )
    np.save(ROOT / "scores.npy", np.concatenate(arrays))
    (ROOT / "dates.json").write_text(json.dumps(meta))
    print(len(inputs), len(arrays), boundary, flush=True)


CUTS = (45, 50, 55, 60, 65)
BANDS = (0, 25, 40, 55, 70, 85, 101)
BASE = ("押し目", 55)


def period(data, h, start, end):
    """区間の外に満期が出る観測は採用しない。"""
    j = 2 + len(NAMES) + 2 * HORIZONS.index(h)
    valid = (data[0] >= start) & (data[0] + h < end) & np.isfinite(data[j])
    return (
        data[0, valid].astype(int),
        data[2 : 2 + len(NAMES), valid],
        data[j, valid],
        data[j + 1, valid],
    )


def daily(days, net):
    n = np.bincount(days)
    return np.divide(np.bincount(days, weights=net), n, out=np.full(n.size, np.nan), where=n > 0)


def metrics(days, net, adverse, mask, bench):
    selected = net[mask].astype(float)
    if not len(selected):
        return dict(n=0, days=0)
    means = daily(days[mask], selected)
    return dict(
        n=len(selected),
        days=int(np.isfinite(means).sum()),
        mean=float(selected.mean()),
        median=float(np.median(selected)),
        win=float(np.mean(selected > 0) * 100),
        worst=float(adverse[mask].min()),
        daily=float(np.nanmean(means)),
        excess=float(np.nanmean(means - bench[: len(means)])),
    )


def grid(data, start, end):
    """20営業日で日ごとの全採点銘柄との差を比較する。"""
    days, scores, net, _ = period(data, 20, start, end)
    bench = daily(days, net)
    result = {}
    for i, name in enumerate(NAMES):
        if name not in ("押し目", *TRIALS):
            continue
        for cut in CUTS:
            mask = scores[i] >= cut
            means = daily(days[mask], net[mask])
            if np.isfinite(means).sum() >= 60 and mask.sum() >= 1000:
                result[name, cut] = float(np.nanmean(means - bench[: len(means)]))
    return result


def choose(grids):
    """各期間で十分な観測がある候補から、期間平均が最大の組を選ぶ。"""
    common = set.intersection(*(set(g) for g in grids))
    if not common:
        raise ValueError("比較可能な標本がありません")
    return max(sorted(common), key=lambda k: (sum(g[k] for g in grids), k == BASE))


def matched(days, scores, net, pick, h):
    """同じ判定日の平均純損益率差を連続した保有日数単位で再標本化する。"""
    series = []
    for name, cut in (BASE, pick):
        mask = scores[NAMES.index(name)] >= cut
        series.append(daily(days[mask], net[mask]))
    size = min(map(len, series))
    delta = series[1][:size] - series[0][:size]
    delta = delta[np.isfinite(delta)]
    if len(delta) < 2 * h:
        return None
    rng = np.random.default_rng(42)
    starts = rng.integers(0, len(delta), size=(2000, (len(delta) + h - 1) // h))
    blocks = (starts[:, :, None] + np.arange(h)) % len(delta)
    means = delta[blocks.reshape(2000, -1)[:, : len(delta)]].mean(axis=1)
    return dict(
        days=len(delta),
        gain=float(delta.mean()),
        interval=np.quantile(means, [0.025, 0.975]).tolist(),
    )


def report(data, meta):
    split = meta["split"]
    edges = np.linspace(int(data[0].min()), split, 4, dtype=int).tolist()
    grids = [grid(data, a, b) for a, b in zip(edges, edges[1:], strict=False)]
    best = choose(grids)
    folds = []
    for i in (1, 2):
        pick = choose(grids[:i])
        folds.append(dict(pick=pick, excess=grids[i].get(pick), base=grids[i].get(BASE)))
    result = dict(
        meta=meta,
        edges=edges,
        folds=folds,
        best=best,
        contrasts={},
        trials=[
            dict(name=k[0], cut=k[1], excess=[g.get(k) for g in grids])
            for k in sorted(set.union(*(set(g) for g in grids)))
        ],
        rows=[],
    )
    for label, start, end in (("前半", 0, split), ("後半", split, len(meta["dates"]))):
        for h in HORIZONS:
            days, scores, net, adverse = period(data, h, start, end)
            bench = daily(days, net)

            if label == "後半":
                result["contrasts"][h] = matched(days, scores, net, best, h)

            result["rows"].extend(summaries(label, h, days, scores, net, adverse, bench, best))
    return result


def summaries(label, h, days, scores, net, adverse, bench, best):
    """期間・評価軸・点数帯で比較表を作成する。"""
    rows = []

    def record(name, band, mask):
        rows.append(
            dict(
                period=label,
                h=h,
                style=name,
                band=band,
                **metrics(days, net, adverse, mask, bench),
            )
        )

    record("全体", "全件", np.ones(len(net), dtype=bool))
    for i, name in enumerate(NAMES):
        if name in STYLES or name == best[0]:
            for lo, hi in zip(BANDS, BANDS[1:], strict=False):
                record(name, f"{lo}〜{hi - 1}", (scores[i] >= lo) & (scores[i] < hi))
            for cut in (*CUTS, 70):
                record(name, f"{cut}以上", scores[i] >= cut)
    return rows


def analyze():
    """研究用の集計を出力し、運用スコアと日次成績は変更しない。"""
    data = np.load(ROOT / "scores.npy").T.copy()
    meta = json.loads((ROOT / "dates.json").read_text())
    result = report(data, meta)
    (ROOT / "report.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False))
    with (ROOT / "summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "期間",
                "営業日",
                "評価軸",
                "点数",
                "件数",
                "判定日数",
                "平均純損益率%",
                "中央値%",
                "勝率%",
                "最大逆行%",
                "日別平均%",
                "同日全体差pt",
            ]
        )
        for row in result["rows"]:
            writer.writerow(
                [
                    row.get(k, "")
                    for k in (
                        "period",
                        "h",
                        "style",
                        "band",
                        "n",
                        "days",
                        "mean",
                        "median",
                        "win",
                        "worst",
                        "daily",
                        "excess",
                    )
                ]
            )
    print(result["best"], result["folds"])


if __name__ == "__main__":
    collect(os.environ["DATABASE_URL"])
    analyze()
