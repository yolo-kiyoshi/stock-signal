"""5営業日モデルの予測を先に固定し、将来の日足だけで模擬取引を精算する。"""

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, time, timedelta
from hashlib import sha256
from io import BytesIO
from math import isfinite
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo

import joblib
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from stock_signal.database import load_daily_bars
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import daily_bars, forecast_research_runs, shadow_days
from stock_signal.prediction.forecast import OUTCOMES, label, validate_history
from stock_signal.prediction.patterns import FormingPattern, forming_patterns
from stock_signal.prediction.study import trade_outcome

JST = ZoneInfo("Asia/Tokyo")
RUN = "aaad6715-4bc8-4536-ad0c-5fe7b62a85ce"
MODEL = Path("models") / f"shadow-{RUN}.joblib"
DIGEST = "b2abddd37f186da803ee2c9503eef797839a0f83f22fec990ae4793dc783da6c"
COST = 20


def enabled(url):
    """このDBで検証したモデルに限り日次処理へ接続する。"""
    with get_engine(url).connect() as conn:
        return (
            conn.scalar(
                select(forecast_research_runs.c.id).where(forecast_research_runs.c.id == RUN)
            )
            is not None
        )


def load_model():
    """検証したファイルと一致する場合だけ読み込む。"""
    data = MODEL.read_bytes()
    if sha256(data).hexdigest() != DIGEST:
        raise ValueError("並行予測モデルのハッシュ不一致")
    return joblib.load(BytesIO(data))


def choose(items):
    """同一銘柄の回避を優先し、研究条件を満たす代表形状を一つ選ぶ。"""
    eligible = []
    for item in items:
        p = item["probabilities"]
        risk = p[1] + p[2]
        if risk >= 0.60 - 1e-12:
            return None
        if p[0] >= 0.40 - 1e-12 and risk <= 0.15 + 1e-12:
            eligible.append((p[0], -risk, item["pattern"]["kind"]))
    return max(eligible)[2] if eligible else None


def predict(url, market, excluded):
    """当日の調整済み日足がある銘柄を横断し、形状別に確率を保存する。"""
    from stock_signal.prediction.research import features, temperature_scale

    model, temp = load_model()
    day = market[-1].trade_date
    with get_engine(url).connect() as conn:
        symbols = conn.scalars(
            select(daily_bars.c.symbol)
            .where(
                daily_bars.c.provider == "jquants",
                daily_bars.c.trade_date == day,
                daily_bars.c.symbol != "TOPIX",
                daily_bars.c.is_adjusted,
            )
            .order_by(daily_bars.c.symbol)
        ).all()
    if not symbols:
        raise ValueError("同日の日足が未取得です")
    inputs, records = [], []
    for symbol in symbols:
        bars = load_daily_bars(
            url, symbol, provider="jquants", start=day - timedelta(days=150), end=day
        )
        if len(bars) < 40 or bars[-1].trade_date != day:
            continue
        validate_history(bars)
        for pattern in forming_patterns(bars):
            if (symbol, pattern.kind) in excluded:
                continue
            inputs.append(features(bars, pattern, market[-21:]))
            records.append((symbol, pattern, str(bars[-1].close)))
    forecasts = defaultdict(list)
    if inputs:
        probabilities = temperature_scale(model.predict_proba(inputs), temp).tolist()
        for (symbol, pattern, close), p in zip(records, probabilities, strict=True):
            if (
                len(p) != 4
                or not all(isfinite(v) and 0 <= v <= 1 for v in p)
                or abs(sum(p) - 1) > 1e-8
            ):
                raise ValueError("横断モデルの確率が不正です")
            forecasts[symbol].append(dict(pattern=asdict(pattern), probabilities=p, close=close))
    return {s: {"items": items, "candidate": choose(items)} for s, items in forecasts.items()}


def settle(predictions, dates, history):
    """予測後の市場5日が揃った銘柄でのみ約定とコスト控除後の損益を計算する。"""
    results = {}
    for symbol, signal in predictions.items():
        bars = history(symbol)
        if (
            [b.trade_date for b in bars] != dates
            or not all(b.is_adjusted for b in bars)
            or str(bars[0].close) != signal["items"][0]["close"]
        ):
            results[symbol] = {"status": "data_gap"}
            continue
        path = bars[1:]
        outcomes = {}
        trade = None
        status = "observed"
        for item in signal["items"]:
            pattern = FormingPattern(**item["pattern"])
            outcomes[pattern.kind] = OUTCOMES[label(pattern, path)[0]]
            if pattern.kind == signal["candidate"]:
                trade = trade_outcome(path, pattern.invalidation, COST)
                status = "traded" if trade else "no_entry"
                if trade:
                    exit_bar = next(
                        (b for b in path if float(b.low) <= pattern.invalidation), path[-1]
                    )
                    trade.update(
                        entry_date=str(path[0].trade_date),
                        entry_price=float(path[0].open),
                        exit_date=str(exit_bar.trade_date),
                        exit_price=min(float(exit_bar.open), pattern.invalidation)
                        if float(exit_bar.low) <= pattern.invalidation
                        else float(exit_bar.close),
                    )
        results[symbol] = dict(status=status, outcomes=outcomes, trade=trade, end=str(dates[-1]))
    return results


def timely(day, now):
    """当日引け以降、次の平日の寄り前までに作成できる予測に限定する。"""
    next_day = day + timedelta(days=1)
    while next_day.weekday() >= 5:
        next_day += timedelta(days=1)
    return (
        datetime.combine(day, time(15, 30), JST) <= now < datetime.combine(next_day, time(9), JST)
    )


def refresh(url, clock=lambda: datetime.now(JST)):
    """未精算日を先に処理し、最新日だけを新規登録する。"""
    market = load_daily_bars(url, "TOPIX", provider="jquants")
    if not market:
        return False
    days = [b.trade_date for b in market]
    day = days[-1]
    engine = get_engine(url)
    with engine.connect() as conn:
        pending = conn.execute(
            select(shadow_days).where(
                shadow_days.c.model_id == RUN, shadow_days.c.results.is_(None)
            )
        ).all()
        last = conn.scalar(
            select(func.max(daily_bars.c.trade_date)).where(
                daily_bars.c.provider == "jquants", daily_bars.c.symbol != "TOPIX"
            )
        )
    if last != day:
        raise ValueError("TOPIXと個別株の最新日が一致しません")
    excluded = set()
    registered = False
    for row in pending:
        if row.signal_date not in days:
            raise ValueError("予測基準日のTOPIXがありません")
        index = days.index(row.signal_date)
        dates = days[index : index + 6]
        if len(dates) < 6:
            registered |= row.signal_date == day
            excluded.update(
                (s, i["pattern"]["kind"]) for s, v in row.predictions.items() for i in v["items"]
            )
            continue
        results = settle(
            row.predictions,
            dates,
            lambda s, dates=dates: load_daily_bars(
                url, s, provider="jquants", start=dates[0], end=dates[-1]
            ),
        )
        with engine.begin() as conn:
            conn.execute(
                update(shadow_days)
                .where(
                    shadow_days.c.model_id == RUN,
                    shadow_days.c.signal_date == row.signal_date,
                    shadow_days.c.results.is_(None),
                )
                .values(results=results, settled_at=func.now())
            )
    if registered or len(days) < 21 or not timely(day, clock()):
        return False
    forecasts = predict(url, market, excluded)
    now = clock()
    if not timely(day, now):
        return False
    with engine.begin() as conn:
        return bool(
            conn.scalar(
                insert(shadow_days)
                .values(model_id=RUN, signal_date=day, predictions=forecasts, created_at=now)
                .on_conflict_do_nothing()
                .returning(shadow_days.c.signal_date)
            )
        )


def summary(url):
    """実運用開始後の模擬成績だけを集計し、未確定の収益率は返さない。"""
    with get_engine(url).connect() as conn:
        rows = conn.execute(
            select(shadow_days)
            .where(shadow_days.c.model_id == RUN)
            .order_by(shadow_days.c.signal_date.desc())
        ).all()
    returns = []
    dates = set()
    pending = skipped = gaps = 0
    trades = []
    for row in rows:
        for symbol, signal in row.predictions.items():
            if not signal["candidate"]:
                continue
            if row.results is None:
                pending += 1
                continue
            result = row.results[symbol]
            if result["status"] == "traded":
                returns.append(result["trade"]["net_return_percent"])
                dates.add(row.signal_date)
                trades.append(
                    dict(symbol=symbol, signal_date=str(row.signal_date), **result["trade"])
                )
            elif result["status"] == "data_gap":
                gaps += 1
            else:
                skipped += 1
    return dict(
        model_id=RUN,
        days=len(rows),
        latest=str(rows[0].signal_date) if rows else None,
        latest_count=len(rows[0].predictions) if rows else 0,
        pending=pending,
        no_entry=skipped,
        data_gap=gaps,
        trade_count=len(returns),
        trade_dates=len(dates),
        mean_net_percent=fmean(returns) if returns else None,
        double_cost_percent=fmean(returns) - COST / 100 if returns else None,
        recent_trades=trades[:20],
    )
