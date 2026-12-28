"""保存済み日足で銘柄横断モデルを学習し、未使用期間で比較する。"""

from bisect import bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from hashlib import sha256
from math import isfinite
from multiprocessing import get_context
from statistics import fmean

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from stock_signal.analysis.indicators import wilder_atr
from stock_signal.prediction.decision import AVOID_RISK_MIN, BUY_HOLD_MIN, BUY_RISK_MAX, _calibrated
from stock_signal.prediction.forecast import (
    OUTCOMES,
    Sample,
    distribution,
    fingerprint,
    fit,
    label,
    validate_history,
)
from stock_signal.prediction.patterns import forming_patterns
from stock_signal.prediction.study import trade_outcome

VERSION = "pooled-research-v2"
FEATURES = [
    "突破距離ATR比",
    "無効化距離ATR比",
    "短期変化ATR比",
    "20日騰落率",
    "出来高20日比",
    "ATR終値比",
    "5日値幅20日比",
    "平均線からの乖離",
    "TOPIX20日騰落率",
    "対TOPIX相対騰落率",
    "TOPIX欠損",
    "ダブルボトム",
]


@dataclass
class Observation:
    """特徴量は基準日まで、目的変数はラベル確定日までに限定する。"""

    symbol: str
    date: date
    end: date
    horizon: int
    sample: Sample
    x: list[float]
    trade: dict | None


def features(bars, pattern, market):
    """銘柄間で比較できる比率に変換し、未来の市場データを参照しない。"""
    recent = bars[-60:]
    close = float(recent[-1].close)
    atr = wilder_atr(recent)
    if atr is None or atr <= 0:
        raise ValueError("特徴量には正のATRが必要です")
    mean_volume = fmean(b.volume for b in recent[-21:-1])
    ranges = [float(b.high - b.low) for b in recent[-20:]]
    stock_return = close / float(recent[-21].close) - 1
    known_market = [b for b in market if b.trade_date <= bars[-1].trade_date][-21:]
    market_missing = len(known_market) < 21 or known_market[-1].trade_date != bars[-1].trade_date
    market_return = (
        0 if market_missing else (float(known_market[-1].close / known_market[-21].close) - 1)
    )
    result = [
        pattern.distance_atr,
        (close - pattern.invalidation) / atr,
        pattern.momentum_atr,
        stock_return,
        recent[-1].volume / mean_volume if mean_volume else 0,
        atr / close,
        fmean(ranges[-5:]) / fmean(ranges) if fmean(ranges) else 0,
        close / fmean(float(b.close) for b in recent[-20:]) - 1,
        market_return,
        stock_return - market_return,
        float(market_missing),
        float(pattern.kind == "double_bottom"),
    ]
    if not all(isfinite(v) for v in result):
        raise ValueError("特徴量に有限でない値があります")
    return result


def make_observations(symbol, bars, market, cost_bps):
    """形成抽出を両期間で共有し、同じ形状の観測を予測期間以上離す。"""
    validate_history(bars)
    market_dates = [b.trade_date for b in market]
    observations = []
    next_index = {}
    for index in range(39, len(bars) - 3):
        recent = bars[max(0, index - 59) : index + 1]
        for pattern in forming_patterns(recent):
            stop = bisect_right(market_dates, bars[index].trade_date)
            x = features(recent, pattern, market[max(0, stop - 21) : stop])
            for horizon in (3, 5):
                key = pattern.kind, horizon
                if index + horizon >= len(bars) or index < next_index.get(key, 0):
                    continue
                next_index[key] = index + horizon
                path = bars[index + 1 : index + horizon + 1]
                outcome, day = label(pattern, path)
                observations.append(
                    Observation(
                        symbol,
                        bars[index].trade_date,
                        bars[index + horizon].trade_date,
                        horizon,
                        Sample(index, index + horizon, pattern, outcome, day),
                        x,
                        trade_outcome(path, pattern.invalidation, cost_bps),
                    )
                )
    return observations


def split_dates(rows, calibration_start, evaluation_start, evaluation_end):
    """全銘柄で共通の暦日境界を使い、境界をまたぐ未来ラベルを除外する。"""
    return (
        [r for r in rows if r.end < calibration_start],
        [r for r in rows if calibration_start <= r.date and r.end < evaluation_start],
        [r for r in rows if evaluation_start <= r.date and r.end < evaluation_end],
    )


def temperature_scale(probabilities, temperature):
    """独立校正期間で選ぶ温度で確率の総和を保って校正する。"""
    logp = np.log(np.clip(probabilities, 1e-12, 1)) / temperature
    exp = np.exp(logp - logp.max(axis=1, keepdims=True))
    return exp / exp.sum(axis=1, keepdims=True)


def losses(rows, probabilities):
    """分類に使う維持と失敗・無効化も個別に測定する。"""
    if not rows:
        return {key: None for key in ("brier", "hold_brier", "risk_brier", "hold_ece", "risk_ece")}
    y = np.array([r.sample.outcome for r in rows])
    p = np.asarray(probabilities)
    result = {"brier": float(np.mean(np.sum((p - np.eye(4)[y]) ** 2, axis=1)))}
    for name, pred, target in (
        ("hold", p[:, 0], y == 0),
        ("risk", p[:, 1] + p[:, 2], (y == 1) | (y == 2)),
    ):
        result[name + "_brier"] = float(np.mean((pred - target) ** 2))
        error = 0.0
        for lower in np.arange(0, 1, 0.2):
            mask = (pred >= lower) & (pred < lower + 0.2 if lower < 0.8 else pred <= 1)
            if mask.any():
                error += float(mask.mean() * abs(pred[mask].mean() - target[mask].mean()))
        result[name + "_ece"] = error
    return result


def fit_classifier(train, calibration, algorithm):
    """正規化は学習期間だけ、温度の選択は校正期間だけで行う。"""
    counts = Counter(r.sample.outcome for r in train)
    if len(train) < 200 or len(calibration) < 80 or any(counts[k] < 10 for k in range(4)):
        return None
    if algorithm == "logistic":
        model = make_pipeline(StandardScaler(), LogisticRegression(C=1.0, max_iter=500))
    else:
        model = HistGradientBoostingClassifier(
            max_iter=80,
            max_leaf_nodes=15,
            min_samples_leaf=40,
            l2_regularization=1.0,
            early_stopping=False,
            random_state=0,
        )
    model.fit([r.x for r in train], [r.sample.outcome for r in train])
    raw = model.predict_proba([r.x for r in calibration])
    temperature = min(
        (0.75, 1.0, 1.5, 2.0), key=lambda t: losses(calibration, temperature_scale(raw, t))["brier"]
    )
    return model, temperature


def train_predict(train, calibration, evaluation, algorithm):
    """独立した評価期間だけを予測する。"""
    fitted = fit_classifier(train, calibration, algorithm)
    if fitted is None:
        return None
    model, temperature = fitted
    probabilities = temperature_scale(model.predict_proba([r.x for r in evaluation]), temperature)
    return probabilities.tolist(), temperature


def baseline_predict(train, calibration, evaluation):
    """現行頻度モデルを評価開始前の履歴だけで固定して比較する。"""
    history = defaultdict(list)
    for row in train + calibration:
        history[(row.symbol, row.sample.pattern.kind)].append(row.sample)
    models = {}
    for key, samples in history.items():
        model, metrics, _ = fit(sorted(samples, key=lambda s: s.index))
        if model is not None and metrics.get("eligible"):
            models[key] = model, metrics
    return [
        distribution(models[key][0], row.sample.pattern) if key in models else None
        for row in evaluation
        for key in [(row.symbol, row.sample.pattern.kind)]
    ], {key for key, (_, metrics) in models.items() if _calibrated({"metrics": metrics})}


def candidates(rows, probabilities, allowed=None):
    """回避に該当する銘柄日を先に除き、各リスク上限で維持確率が最大の形状を選ぶ。"""
    groups = defaultdict(list)
    for row, p in zip(rows, probabilities, strict=True):
        group = groups[(row.symbol, row.date)]
        if p is not None:
            group.append((row, p[0], p[1] + p[2]))
    avoid = 0
    picks = {risk: [] for risk in (0.10, 0.15, BUY_RISK_MAX)}
    for group in groups.values():
        if any(risk >= AVOID_RISK_MIN - 1e-12 for _, _, risk in group):
            avoid += 1
            continue
        for cap, choices in picks.items():
            valid = [
                (r, h, risk)
                for r, h, risk in group
                if risk <= cap + 1e-12
                and (allowed is None or (r.symbol, r.sample.pattern.kind) in allowed)
            ]
            if valid:
                r, h, _ = max(valid, key=lambda t: (t[1], -t[2], t[0].sample.pattern.kind))
                choices.append((r, h))
    return len(groups), sum(bool(g) for g in groups.values()), avoid, picks


def trade_stats(choices, minimum):
    """候補と実際に翌朝の始値で開始できる取引を区別する。"""
    buys = [r for r, h in choices if h >= minimum - 1e-12]
    trades = [r.trade for r in buys if r.trade is not None]
    return {
        "candidate_count": len(buys),
        "trade_dates": len({r.date for r in buys if r.trade is not None}),
        "buy_hold_rate": fmean(r.sample.outcome == 0 for r in buys) if buys else None,
        "trade_count": len(trades),
        "mean_net_return_percent": fmean(t["net_return_percent"] for t in trades)
        if trades
        else None,
        "worst_adverse_percent": min((t["maximum_adverse_percent"] for t in trades), default=None),
    }


def select_threshold(grids):
    """両開発期間で取引数と日数を確保し、低い方の平均純リターンを最大化する。"""
    if len(grids) != 2:
        return None
    options = []
    for a, b in zip(*grids, strict=True):
        if all(
            x["trade_count"] >= 30 and x["trade_dates"] >= 10 and x["mean_net_return_percent"] > 0
            for x in (a, b)
        ):
            options.append(
                (min(x["mean_net_return_percent"] for x in (a, b)), a["hold_min"], -a["risk_max"])
            )
    if not options:
        return None
    score, hold, risk = max(options)
    return {"hold_min": hold, "risk_max": -risk, "worst_development_mean_percent": score}


def evaluate(rows, probabilities, *, allowed=None, grid=False, threshold=None):
    """銘柄・日付で競合形状をまとめ、回避優先の分類をそのまま再現する。"""
    available = [(r, p) for r, p in zip(rows, probabilities, strict=True) if p is not None]
    metrics = losses([r for r, _ in available], [p for _, p in available])
    count, evaluated, avoid, picks = candidates(rows, probabilities, allowed)
    stats = trade_stats(picks[BUY_RISK_MAX], BUY_HOLD_MIN)
    buys = stats["candidate_count"]
    if grid:
        metrics["grid"] = [
            {"hold_min": h, "risk_max": cap, **trade_stats(choices, h)}
            for cap, choices in picks.items()
            for h in (0.30, 0.35, 0.40, 0.45, 0.50, 0.55, BUY_HOLD_MIN)
        ]
    if threshold:
        metrics["optimized"] = trade_stats(picks[threshold["risk_max"]], threshold["hold_min"])
    return {
        **metrics,
        **stats,
        "observations": len(rows),
        "probability_count": len(available),
        "stock_dates": count,
        "evaluated": evaluated,
        "coverage": evaluated / count if count else None,
        "actions": {"buy_candidate": buys, "avoid_new_buy": avoid, "watch": count - buys - avoid},
    }


def compare(rows, cost_bps=20):
    """2開発期間でモデルと閾値を固定し、最後の期間で一度だけ評価する。"""
    threshold = None
    dates = sorted({r.date for r in rows})
    if len(dates) < 100:
        return {"status": "insufficient_data", "reason": "共通日付が100日未満です", "folds": []}
    # 最終20%を未使用に保ち、全銘柄を同じ日付で切る。
    boundaries = [dates[int(len(dates) * f)] for f in (0.4, 0.5, 0.6, 0.7, 0.8)]
    windows = [
        (boundaries[0], boundaries[1], boundaries[2]),
        (boundaries[1], boundaries[2], boundaries[3]),
        (boundaries[3], boundaries[4], max(r.end for r in rows) + timedelta(days=1)),
    ]
    folds, scores = [], defaultdict(list)
    selected = None
    for index, (cal_start, start, end) in enumerate(windows):
        train, calibration, evaluation = split_dates(rows, cal_start, start, end)
        if index == 2:
            eligible = {k: v for k, v in scores.items() if len(v) == 2}
            selected = min(eligible, key=lambda k: fmean(eligible[k])) if eligible else None
            if selected:
                threshold = select_threshold([f["models"][selected]["grid"] for f in folds])
        result = {
            "phase": "final" if index == 2 else "development",
            "train_count": len(train),
            "calibration_count": len(calibration),
            "test_count": len(evaluation),
            "calibration_start": str(cal_start),
            "evaluation_start": str(start),
            "evaluation_end_exclusive": str(end),
            "train_label_end": str(max((r.end for r in train), default="")),
            "calibration_label_end": str(max((r.end for r in calibration), default="")),
            "models": {},
        }
        if not evaluation:
            folds.append(result)
            continue
        baseline, allowed = baseline_predict(train, calibration, evaluation)
        prior_counts = Counter(r.sample.outcome for r in train)
        if not train:
            folds.append(result)
            continue
        prior = [prior_counts[k] / len(train) for k in range(4)]
        result["models"]["prior"] = evaluate(evaluation, [prior] * len(evaluation))
        result["models"]["current"] = evaluate(evaluation, baseline, allowed=allowed)
        algorithms = (
            [selected]
            if index == 2 and selected
            else ([] if index == 2 else ["logistic", "gradient_boosting"])
        )
        for algorithm in algorithms:
            trained = train_predict(train, calibration, evaluation, algorithm)
            if trained is None:
                continue
            predictions, temperature = trained
            metrics = evaluate(evaluation, predictions, grid=index < 2, threshold=threshold)
            metrics["temperature"] = temperature
            common = [
                (r, p, b)
                for r, p, b in zip(evaluation, predictions, baseline, strict=True)
                if b is not None
            ]
            metrics["common_count"] = len(common)
            metrics["common_brier"] = losses([r for r, _, _ in common], [p for _, p, _ in common])[
                "brier"
            ]
            metrics["current_common_brier"] = losses(
                [r for r, _, _ in common], [b for _, _, b in common]
            )["brier"]
            result["models"][algorithm] = metrics
            if index < 2:
                scores[algorithm].append(metrics["brier"])
        folds.append(result)
    final = folds[-1]["models"].get(selected) if selected else None
    optimized = final.get("optimized", {}) if final else {}
    net = optimized.get("mean_net_return_percent")
    if net is not None:
        optimized["double_cost_return_percent"] = net - cost_bps / 100
    # 採用は自動化しない。最低標本・校正・基準頻度・共通範囲での改善を明示する。
    checks = (
        {}
        if final is None
        else {
            "enough_final_examples": final["probability_count"] >= 200,
            "enough_candidates": optimized.get("trade_count", 0) >= 30
            and optimized.get("trade_dates", 0) >= 10,
            "beats_prior": final["brier"] < folds[-1]["models"]["prior"]["brier"],
            "hold_calibrated": final["hold_ece"] <= 0.10,
            "risk_calibrated": final["risk_ece"] <= 0.10,
            "beats_current_on_common": final["common_count"] >= 100
            and (final["common_brier"] < final["current_common_brier"]),
            "positive_after_cost": net is not None and net > 0,
            "positive_double_cost": net is not None and net > cost_bps / 100,
        }
    )
    return {
        "status": "evaluated" if final else "insufficient_data",
        "selected_model": selected,
        "threshold": threshold,
        "checks": checks,
        "review_ready": bool(checks) and all(checks.values()),
        "folds": folds,
    }


def _extract(symbol, *, database_url, provider, market, cost_bps):
    """銘柄ごとに品質を監査し、日足から学習例を作る。"""
    from stock_signal.database import load_daily_bars

    samples = []
    raw = load_daily_bars(database_url, symbol, provider=provider, include_unadjusted=True)
    bars = load_daily_bars(database_url, symbol, provider=provider)
    row = {
        "symbol": symbol,
        "bars": len(raw),
        "usable_bars": len(bars),
        "start": str(raw[0].trade_date) if raw else None,
        "end": str(raw[-1].trade_date) if raw else None,
        "unadjusted": sum(not b.is_adjusted for b in raw),
        "samples": 0,
    }
    if len(bars) < 40 or any(not b.is_adjusted for b in bars):
        row["status"] = "insufficient_or_unadjusted"
    else:
        try:
            samples = make_observations(symbol, bars, market, cost_bps)
            row.update(status="ready", samples=len(samples))
        except ValueError:
            row["status"] = "invalid_history"
    return fingerprint(raw), row, samples


def run_research(
    database_url, provider="jquants", limit=0, cost_bps=20, progress=None, *, workers=1
):
    """保存データだけを読み、品質監査と比較結果を返す。外部APIは呼ばない。"""
    from sqlalchemy import select

    from stock_signal.database import load_daily_bars
    from stock_signal.persistence.engine import get_engine
    from stock_signal.persistence.schema import daily_bars

    if workers < 1:
        raise ValueError("日足集計の並列数は1以上です")
    if limit < 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("対象数と往復コストは0以上です")
    statement = (
        select(daily_bars.c.symbol)
        .where(daily_bars.c.provider == provider, daily_bars.c.symbol != "TOPIX")
        .distinct()
        .order_by(daily_bars.c.symbol)
    )
    if limit:
        statement = statement.limit(limit)
    with get_engine(database_url).connect() as connection:
        symbols = list(connection.execute(statement).scalars())
    market = load_daily_bars(database_url, "TOPIX", provider="jquants")
    digest = sha256((VERSION + fingerprint(market) + str(cost_bps)).encode())
    observations, audit = [], []
    extract = partial(
        _extract, database_url=database_url, provider=provider, market=market, cost_bps=cost_bps
    )
    with (
        ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"))
        if workers > 1
        else nullcontext() as pool
    ):
        results = pool.map(extract, symbols, chunksize=10) if pool else map(extract, symbols)
        for count, (key, row, samples) in enumerate(results, 1):
            digest.update(key.encode())
            observations.extend(samples)
            audit.append(row)
            if progress and count % 100 == 0:
                progress(f"日足監査・学習例作成 {count}/{len(symbols)}銘柄")
    return {
        "version": VERSION,
        "input_hash": digest.hexdigest(),
        "provider": provider,
        "limit": limit,
        "cost_bps": cost_bps,
        "features": FEATURES,
        "audit": audit,
        "symbol_count": len(symbols),
        "sample_count": len(observations),
        "outcomes": {
            str(h): dict(
                Counter(OUTCOMES[r.sample.outcome] for r in observations if r.horizon == h)
            )
            for h in (3, 5)
        },
        "groups": {
            str(h): compare([r for r in observations if r.horizon == h], cost_bps) for h in (3, 5)
        },
        "adopted": False,
        "note": "研究用比較です。日次予測は現行モデルを維持します。保存銘柄のみの検証で、"
        "上場廃止銘柄の網羅性は保証しません。候補の重複保有・資金制約は再現しません。",
    }
