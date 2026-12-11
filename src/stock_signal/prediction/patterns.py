"""実績だけから形成途中の形状と固定した成立・無効化水準を抽出する。"""

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import fmean

from stock_signal.analysis.indicators import wilder_atr
from stock_signal.analysis.patterns import _linear_slope, _local_extrema, _percentile
from stock_signal.domain.market_data import DailyBar


@dataclass(frozen=True)
class FormingPattern:
    """基準日までに観測できる形成条件。水準は予測期間中に動かさない。"""

    kind: str
    name: str
    trigger: float
    invalidation: float
    distance_atr: float
    momentum_atr: float

    @property
    def bucket(self) -> int:
        return int(self.distance_atr > 1) * 2 + int(self.momentum_atr > 0)


def forming_patterns(bars: Sequence[DailyBar]) -> tuple[FormingPattern, ...]:
    """直近60本以内の実績を使い、未成立・未無効化の形だけを返す。"""
    if len(bars) < 40:
        return ()
    recent = bars[-60:]
    atr = wilder_atr(recent)
    if atr is None or atr <= 0:
        return ()
    close = float(recent[-1].close)
    momentum = (close - float(recent[-4].close)) / atr
    found = []

    def add(kind: str, name: str, level: float, bottom: float) -> None:
        trigger = level + atr * 0.1
        invalidation = bottom - atr * 0.5
        distance = (trigger - close) / atr
        if 0 <= distance <= 3 and invalidation < close and level - bottom >= atr:
            found.append(FormingPattern(kind, name, trigger, invalidation, distance, momentum))

    formation = recent[-31:-1]
    highs = [float(bar.high) for bar in formation]
    lows = [float(bar.low) for bar in formation]
    average = fmean(float(bar.close) for bar in formation)
    resistance, support = _percentile(highs, 0.9), _percentile(lows, 0.1)
    if (
        average > 0
        and abs(_linear_slope(highs) / average) <= 0.0015
        and abs(_linear_slope(lows) / average) <= 0.0015
        and sum(abs(x - resistance) <= atr * 0.4 for x in highs) >= 2
        and sum(abs(x - support) <= atr * 0.4 for x in lows) >= 2
        and float(recent[-1].low) > support - atr * 0.5
    ):
        add("rectangle", "レンジ上抜け", resistance, support)

    lows = [float(bar.low) for bar in recent]
    highs = [float(bar.high) for bar in recent]
    troughs = _local_extrema(lows, maximum=False)
    for left, right in reversed(list(zip(troughs, troughs[1:], strict=False))):
        if not 10 <= right - left <= 35 or lows[right] <= 0:
            continue
        bottom = min(lows[left], lows[right])
        if abs(lows[left] / lows[right] - 1) > 0.03:
            continue
        if min(lows[left + 1 : right], default=bottom) < bottom * 0.985:
            continue
        prior = recent[max(0, left - 20) : left]
        if len(prior) < 10 or fmean(float(b.close) for b in prior[-5:]) >= fmean(
            float(b.close) for b in prior[:5]
        ):
            continue
        level = max(highs[left : right + 1])
        if any(float(b.close) > level + atr * 0.1 for b in recent[right + 1 :]):
            continue
        if min(lows[right:]) <= bottom - atr * 0.5:
            continue
        add("double_bottom", "ダブルボトム", level, bottom)
        break
    return tuple(found)
