"""初回採点を固定し、満期後にスコア帯別の仮想成績を確定する。"""

from collections import defaultdict
from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from stock_signal.persistence.schema import daily_bars as bars
from stock_signal.persistence.schema import value_forward as ledger
from stock_signal.quality import find_corporate_action_gaps

VERSION = "value-v1"
HORIZONS = (5, 10, 20, 60)


def freeze(conn, day, values, recorded):
    scores = {s: v["detail"]["scores"] for s, v in values.items() if v.get("detail")}
    if scores:
        conn.execute(
            insert(ledger)
            .values(as_of=day, version=VERSION, recorded_at=recorded, scores=scores, results={})
            .on_conflict_do_nothing()
        )


def band(score):
    return next(str(n) for n in (85, 70, 55, 40, 25, 0) if score >= n)


def add(groups, key, n, wins, net, worst):
    g = groups.setdefault(key, dict(n=0, wins=0, net=0, worst=0))
    g["n"] += n
    g["wins"] += wins
    g["net"] += net
    g["worst"] = min(g["worst"], worst)


def evaluate(scores, paths, h):
    """銘柄別に寄り付きからの騰落率を計算し、同じ標本を全スタイルで比較する。"""
    result = {}
    for symbol, styles in scores.items():
        path = paths.get(symbol, [])[:h]
        if (
            len(path) != h
            or any(not b.is_adjusted or min(b.open, b.low, b.close) <= 0 for b in path)
            or find_corporate_action_gaps(path)
        ):
            continue
        entry = path[0].open
        net = round(float(path[-1].close / entry - 1) * 100 - 0.2, 10)
        worst = float(min(b.low for b in path) / entry - 1) * 100
        for style, score in styles.items():
            groups = result.setdefault(style, {})
            for k in ("all", band(score)):
                add(groups, k, 1, int(net > 0), net, worst)
    return result


def settle(conn, day):
    """TOPIXの取引日で満期を特定し、同期が飛んだ日も追いつく。"""
    pending = conn.execute(
        select(ledger.c.as_of, ledger.c.recorded_at, ledger.c.results)
        .where(
            ledger.c.version == VERSION,
            ledger.c.as_of < day,
            ~ledger.c.results.has_key("60"),
            ~ledger.c.results.has_key("late"),
        )
        .with_for_update()
    ).all()
    for row in pending:
        dates = conn.scalars(
            select(bars.c.trade_date)
            .where(
                bars.c.provider == "jquants",
                bars.c.symbol == "TOPIX",
                bars.c.trade_date > row.as_of,
                bars.c.trade_date <= day,
            )
            .order_by(bars.c.trade_date)
            .limit(60)
        ).all()
        if not dates:
            continue
        key = (ledger.c.version == VERSION, ledger.c.as_of == row.as_of)
        due = [h for h in HORIZONS if h <= len(dates) and str(h) not in row.results]
        if row.recorded_at >= datetime.combine(dates[0], time(9), ZoneInfo("Asia/Tokyo")):
            conn.execute(update(ledger).where(*key).values(results={"late": True}))
        elif due:
            paths = defaultdict(list)
            for bar in conn.execute(
                select(bars)
                .where(bars.c.provider == "jquants", bars.c.trade_date.in_(dates[: max(due)]))
                .order_by(bars.c.trade_date)
            ):
                paths[bar.symbol].append(bar)
            scores = conn.scalar(select(ledger.c.scores).where(*key))
            for h in due:
                complete = {
                    s: p
                    for s, p in paths.items()
                    if len(p) >= h and p[h - 1].trade_date == dates[h - 1]
                }
                row.results[str(h)] = {
                    "end": dates[h - 1].isoformat(),
                    "groups": evaluate(scores, complete, h),
                }
            conn.execute(update(ledger).where(*key).values(results=row.results))


def summary(conn, day):
    """満期を迎えた記録だけを集計する。"""
    out = {str(h): dict(days=0, groups={}) for h in HORIZONS}
    for results in conn.scalars(
        select(ledger.c.results).where(ledger.c.version == VERSION, ledger.c.as_of <= day)
    ):
        for h, record in results.items():
            if h not in out or record["end"] > day.isoformat() or not record["groups"]:
                continue
            out[h]["days"] += 1
            for style, groups in record["groups"].items():
                for k, v in groups.items():
                    add(out[h]["groups"].setdefault(style, {}), k, **v)
    return out
