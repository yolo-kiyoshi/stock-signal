"""保存済み日足で銘柄横断モデルを学習し、未使用期間で比較する。"""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from math import isfinite
from statistics import fmean

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from stock_signal.analysis.indicators import wilder_atr
from stock_signal.prediction.decision import classify_forecast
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

VERSION = "pooled-research-v1"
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
    """形成抽出を両期間で共有し、同じ形状の近接観測を5本離す。"""
    validate_history(bars)
    market_dates = [b.trade_date for b in market]
    observations = []
    next_index = {}
    for index in range(39, len(bars) - 3):
        recent = bars[max(0, index - 59) : index + 1]
        for pattern in forming_patterns(recent):
            if index < next_index.get(pattern.kind, 0):
                continue
            next_index[pattern.kind] = index + 5
            stop = bisect_right(market_dates, bars[index].trade_date)
            x = features(recent, pattern, market[max(0, stop - 21) : stop])
            for horizon in (3, 5):
                if index + horizon >= len(bars):
                    continue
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


def train_predict(train, calibration, evaluation, algorithm):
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
            models[key] = model
    return [
        distribution(models[key], row.sample.pattern) if key in models else None
        for row in evaluation
        for key in [(row.symbol, row.sample.pattern.kind)]
    ]


def evaluate(rows, probabilities):
    """銘柄・日付で競合形状をまとめ、回避優先の分類をそのまま再現する。"""
    available = [(r, p) for r, p in zip(rows, probabilities, strict=True) if p is not None]
    metrics = losses([r for r, _ in available], [p for _, p in available])
    groups = defaultdict(list)
    for row, p in zip(rows, probabilities, strict=True):
        groups[(row.symbol, row.date)].append((row, p))
    actions = Counter()
    buys, trades = [], []
    evaluated = 0
    for group in groups.values():
        valid = [(r, p) for r, p in group if p is not None]
        forecast = {
            "status": "forming",
            "items": [
                {
                    "status": "validated",
                    "horizon_days": r.horizon,
                    "kind": r.sample.pattern.kind,
                    "name": r.sample.pattern.kind,
                    "probabilities": dict(zip(OUTCOMES, p, strict=True)),
                }
                for r, p in valid
            ],
        }
        decision = classify_forecast(forecast, group[0][0].horizon)
        actions[decision["action"]] += 1
        evaluated += int(decision["evaluated"])
        if decision["action"] == "buy_candidate":
            chosen = next(r for r, _ in valid if r.sample.pattern.kind == decision["pattern_name"])
            buys.append(chosen.sample.outcome == 0)
            if chosen.trade is not None:
                trades.append(chosen.trade)
    return {
        **metrics,
        "observations": len(rows),
        "probability_count": len(available),
        "stock_dates": len(groups),
        "evaluated": evaluated,
        "coverage": evaluated / len(groups) if groups else None,
        "actions": {k: actions[k] for k in ("buy_candidate", "watch", "avoid_new_buy")},
        "buy_hold_rate": fmean(buys) if buys else None,
        "trade_count": len(trades),
        "mean_net_return_percent": fmean(t["net_return_percent"] for t in trades)
        if trades
        else None,
        "worst_adverse_percent": min(t["maximum_adverse_percent"] for t in trades)
        if trades
        else None,
    }


def compare(rows):
    """2開発期間でモデルを選び、最後の期間を選択に使わず評価する。"""
    dates = sorted({r.date for r in rows})
    if len(dates) < 100:
        return {"status": "insufficient_data", "reason": "共通日付が100日未満です", "folds": []}
    # 最終20%を未使用に保ち、全銘柄を同じ日付で切る。
    boundaries = [dates[int(len(dates) * f)] for f in (0.4, 0.5, 0.6, 0.7, 0.8)]
    windows = [
        (boundaries[0], boundaries[1], boundaries[2]),
        (boundaries[1], boundaries[2], boundaries[3]),
        (boundaries[3], boundaries[4], max(r.end for r in rows)),
    ]
    folds, scores = [], defaultdict(list)
    selected = None
    for index, (cal_start, start, end) in enumerate(windows):
        train, calibration, evaluation = split_dates(rows, cal_start, start, end)
        if index == 2:
            eligible = {k: v for k, v in scores.items() if len(v) == 2}
            selected = min(eligible, key=lambda k: fmean(eligible[k])) if eligible else None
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
        baseline = baseline_predict(train, calibration, evaluation)
        prior_counts = Counter(r.sample.outcome for r in train)
        if not train:
            folds.append(result)
            continue
        prior = [prior_counts[k] / len(train) for k in range(4)]
        result["models"]["prior"] = evaluate(evaluation, [prior] * len(evaluation))
        result["models"]["current"] = evaluate(evaluation, baseline)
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
            metrics = evaluate(evaluation, predictions)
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
    # 採用は自動化しない。最低標本・校正・基準頻度・共通範囲での改善を明示する。
    checks = (
        {}
        if final is None
        else {
            "enough_final_examples": final["probability_count"] >= 200,
            "enough_candidates": final["actions"]["buy_candidate"] >= 30,
            "beats_prior": final["brier"] < folds[-1]["models"]["prior"]["brier"],
            "hold_calibrated": final["hold_ece"] <= 0.10,
            "risk_calibrated": final["risk_ece"] <= 0.10,
            "beats_current_on_common": final["common_count"] >= 100
            and (final["common_brier"] < final["current_common_brier"]),
            "positive_after_cost": final["mean_net_return_percent"] is not None
            and (final["mean_net_return_percent"] > 0),
        }
    )
    return {
        "status": "evaluated" if final else "insufficient_data",
        "selected_model": selected,
        "checks": checks,
        "review_ready": bool(checks) and all(checks.values()),
        "folds": folds,
    }


def run_research(database_url, provider="jquants", limit=0, cost_bps=20, progress=None):
    """保存データだけを読み、品質監査と比較結果を返す。外部APIは呼ばない。"""
    from sqlalchemy import select

    from stock_signal.database import load_daily_bars
    from stock_signal.persistence.engine import get_engine
    from stock_signal.persistence.schema import daily_bars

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
    for count, symbol in enumerate(symbols, 1):
        raw = load_daily_bars(database_url, symbol, provider=provider, include_unadjusted=True)
        digest.update(fingerprint(raw).encode())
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
                observations.extend(samples)
                row.update(status="ready", samples=len(samples))
            except ValueError:
                row["status"] = "invalid_history"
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
        "groups": {str(h): compare([r for r in observations if r.horizon == h]) for h in (3, 5)},
        "adopted": False,
        "note": "研究用比較です。日次予測は現行モデルを維持します。保存銘柄のみの検証で、"
        "上場廃止銘柄の網羅性は保証しません。候補の重複保有・資金制約は再現しません。",
    }
