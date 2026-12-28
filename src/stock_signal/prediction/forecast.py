"""時系列分割した頻度分類器でパターン成立を推定・検証する。"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import isfinite
from statistics import fmean

from stock_signal.domain.market_data import DailyBar
from stock_signal.prediction.patterns import FormingPattern, forming_patterns

VERSION = "pattern-frequency-v2"
OUTCOMES = ("held_breakout", "failed_breakout", "invalidated_first", "no_event")


def validate_history(bars: Sequence[DailyBar]) -> None:
    """単一系列の調整済みOHLCであることを確認する。"""
    if len({(b.symbol, b.provider) for b in bars}) > 1:
        raise ValueError("一つの銘柄・取得元の実績を指定してください")
    if len({b.trade_date for b in bars}) != len(bars):
        raise ValueError("日付の重複があります")
    for bar in bars:
        prices = [float(bar.open), float(bar.high), float(bar.low), float(bar.close)]
        if not all(isfinite(p) and p > 0 for p in prices):
            raise ValueError("日足価格は有限の正数である必要があります")
        if not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high:
            raise ValueError("日足の高値・安値が始値・終値と整合していません")


@dataclass(frozen=True)
class Sample:
    """同じ形状の観測を予測期間以上離した学習例。"""

    index: int
    end: int
    pattern: FormingPattern
    outcome: int
    breakout_day: int | None


def label(pattern: FormingPattern, future: Sequence[DailyBar]) -> tuple[int, int | None]:
    """安値での無効化を優先し、終値突破後の維持と失敗を区別する。"""
    breakout = None
    for day, bar in enumerate(future, 1):
        if float(bar.low) <= pattern.invalidation:
            return (2, None) if breakout is None else (1, breakout)
        if breakout is None and float(bar.close) > pattern.trigger:
            breakout = day
    if breakout is None:
        return 3, None
    return (0 if float(future[-1].close) > pattern.trigger else 1), breakout


def build_samples(bars: Sequence[DailyBar], horizon: int) -> list[Sample]:
    """同じ形状の予測期間の重複を避け、ラベルが確定した例だけを収集する。"""
    if horizon not in (3, 5):
        raise ValueError("予測期間は3または5営業日です")
    samples = []
    next_index: dict[str, int] = {}
    for index in range(39, len(bars) - horizon):
        for pattern in forming_patterns(bars[max(0, index - 59) : index + 1]):
            if index < next_index.get(pattern.kind, 0):
                continue
            outcome, day = label(pattern, bars[index + 1 : index + horizon + 1])
            samples.append(Sample(index, index + horizon, pattern, outcome, day))
            next_index[pattern.kind] = index + horizon
    return samples


def chronological_split(samples: Sequence[Sample]) -> tuple[list[Sample], ...]:
    """学習60%・校正20%・検証20%。境界を越える未来ラベルは除外する。"""
    if len(samples) < 5:
        return [], [], []
    first = samples[int(len(samples) * 0.6)].index
    second = samples[int(len(samples) * 0.8)].index
    return (
        [s for s in samples if s.end < first],
        [s for s in samples if first <= s.index and s.end < second],
        [s for s in samples if second <= s.index],
    )


def frequencies(samples: Sequence[Sample]) -> list[float]:
    """学習済み標本の相対頻度。空標本から確率を生成しない。"""
    if not samples:
        raise ValueError("確率の学習例がありません")
    return [sum(s.outcome == outcome for s in samples) / len(samples) for outcome in range(4)]


def distribution(model: dict, pattern: FormingPattern) -> list[float]:
    """区間別頻度と学習期間の全体頻度を、校正期間で選んだ重みで混合する。"""
    local = model["buckets"].get(str(pattern.bucket), model["prior"])
    weight = model["weight"]
    return [weight * x + (1 - weight) * y for x, y in zip(local, model["prior"], strict=True)]


def brier(probabilities: Sequence[Sequence[float]], samples: Sequence[Sample]) -> float:
    """4つの排他的な結果に対する多クラスBrierスコア。小さい方が良い。"""
    return fmean(
        sum((p - int(s.outcome == k)) ** 2 for k, p in enumerate(row))
        for row, s in zip(probabilities, samples, strict=True)
    )


def calibration_error(predicted: Sequence[float], observed: Sequence[bool]) -> float:
    """各予測を幅20ポイントの区間に一度だけ数え、加重平均絶対誤差を返す。"""
    residuals = [0.0] * 5
    for probability, event in zip(predicted, observed, strict=True):
        residuals[min(int(probability * 5), 4)] += probability - event
    return sum(map(abs, residuals)) / len(predicted)


def fit(samples: Sequence[Sample]) -> tuple[dict | None, dict, list[Sample]]:
    """未使用期間で基準頻度との比較と成立確率の校正誤差を検証する。"""
    train, calibration, test = chronological_split(samples)
    metrics = {
        "train_count": len(train),
        "calibration_count": len(calibration),
        "test_count": len(test),
    }
    if len(train) < 30 or len(calibration) < 15 or len(test) < 15:
        return None, metrics, test
    model = {
        "prior": frequencies(train),
        "buckets": {},
        "weight": 0.0,
        "trained_through_index": max(s.end for s in train),
        "calibrated_through_index": max(s.end for s in calibration),
    }
    for bucket in range(4):
        group = [s for s in train if s.pattern.bucket == bucket]
        if len(group) >= 8:
            model["buckets"][str(bucket)] = frequencies(group)
    losses = []
    for weight in (0.0, 0.25, 0.5, 0.75, 1.0):
        model["weight"] = weight
        losses.append(
            (brier([distribution(model, s.pattern) for s in calibration], calibration), weight)
        )
    model["weight"] = min(losses)[1]
    probabilities = [distribution(model, s.pattern) for s in test]
    breakout = [sum(p[:2]) for p in probabilities]
    held = [p[0] for p in probabilities]
    risk = [sum(p[1:3]) for p in probabilities]
    error = calibration_error(breakout, [s.outcome < 2 for s in test])
    hold_error = calibration_error(held, [s.outcome == 0 for s in test])
    risk_error = calibration_error(risk, [s.outcome in (1, 2) for s in test])
    score = brier(probabilities, test)
    baseline = brier([model["prior"]] * len(test), test)
    metrics.update(
        brier=score,
        baseline_brier=baseline,
        breakout_calibration_error=error,
        hold_calibration_error=hold_error,
        risk_calibration_error=risk_error,
        eligible=score < baseline - 1e-12 and error <= 0.15,
        tested_through_index=max(s.end for s in test),
    )
    return model, metrics, test


def fingerprint(bars: Sequence[DailyBar]) -> str:
    """訂正された価格・出来高・調整状態も別の入力として識別する。"""
    digest = sha256(VERSION.encode())
    for bar in bars:
        digest.update(
            str(
                (
                    bar.symbol,
                    bar.provider,
                    bar.trade_date,
                    bar.open,
                    bar.high,
                    bar.low,
                    bar.close,
                    bar.volume,
                    bar.is_adjusted,
                )
            ).encode()
        )
    return digest.hexdigest()


def forecast(bars: Sequence[DailyBar]) -> dict:
    """実績分析を変更せず、生成できた先行分析だけを返す。"""
    ordered = sorted(bars, key=lambda b: b.trade_date)
    validate_history(ordered)
    result = {
        "version": VERSION,
        "input_hash": fingerprint(ordered),
        "as_of_date": ordered[-1].trade_date.isoformat() if ordered else None,
        "mode": "shadow",
        "items": [],
        "message": (
            "予測ベースの分析情報です。"
            "実績・財務に基づく既存の投資検討区分とは分けて表示します。"
        ),
    }
    if any(not b.is_adjusted for b in ordered):
        result["status"] = "unadjusted_data"
        result["message"] = "調整済み日足が必要なため、先行予測は未生成です。"
        return result
    setups = forming_patterns(ordered)
    result["status"] = "forming" if setups else "no_setup"
    if len(ordered) < 40:
        result["status"] = "insufficient_data"
        result["message"] = "形成条件の評価には40営業日以上の日足が必要です。"
    for horizon in (3, 5):
        if not setups:
            break
        samples = build_samples(ordered, horizon)
        for setup in setups:
            model, metrics, _ = fit([s for s in samples if s.pattern.kind == setup.kind])
            status = "validated" if metrics.get("eligible") else "validation_failed"
            if model is None:
                status = "insufficient_data"
            item = {
                **asdict(setup),
                "horizon_days": horizon,
                "status": status,
                "probabilities": None,
                "metrics": metrics,
                "model": model,
                "model_id": f"{VERSION}:{result['input_hash'][:16]}:{setup.kind}:{horizon}",
            }
            if model:
                item["trained_through"] = ordered[
                    model["trained_through_index"]
                ].trade_date.isoformat()
                item["calibrated_through"] = ordered[
                    model["calibrated_through_index"]
                ].trade_date.isoformat()
                item["tested_through"] = ordered[
                    metrics["tested_through_index"]
                ].trade_date.isoformat()
            if status == "validated":
                values = distribution(model, setup)
                item["probabilities"] = dict(zip(OUTCOMES, values, strict=True))
            result["items"].append(item)
    return result
