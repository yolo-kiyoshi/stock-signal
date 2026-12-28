"""日次の分類履歴と翌日始値からの比較用リターンを保存する。"""

from collections import defaultdict
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import daily_bars as bars
from stock_signal.persistence.schema import opportunity_days as days


def performance(grades, future, prices):
    """同じ期間・取引コストで区分を比較する。欠損は集計対象外とする。"""
    totals = {}
    for symbol, grade in grades.items():
        if grade == "N":
            continue
        group = totals.setdefault(grade, dict(n=0, wins=0, net=0, worst=0, tracked=0, promoted=0))
        if grade in "BCDE" and all(d.get(symbol) not in (None, "N") for d in future):
            group["tracked"] += 1
            group["promoted"] += int(any(d[symbol] in ("S", "A") for d in future))
        path = prices.get(symbol, [])
        if len(path) != len(future) or any(not b.is_adjusted for b in path):
            continue
        entry = float(path[0].open)
        net = (float(path[-1].close) / entry - 1) * 100 - 0.2
        group["n"] += 1
        group["wins"] += int(net > 0)
        group["net"] += net
        group["worst"] = min(group["worst"], (min(float(b.low) for b in path) / entry - 1) * 100)
    return totals


def calendar(conn, provider, end, limit):
    return list(
        reversed(
            conn.scalars(
                select(bars.c.trade_date)
                .where(bars.c.provider == provider, bars.c.trade_date <= end)
                .distinct()
                .order_by(bars.c.trade_date.desc())
                .limit(limit)
            ).all()
        )
    )


def record(url, items):
    """同じ日付は最初の全件更新を保持し、期間経過後に一度だけ成績を確定する。"""
    for provider in {i["provider"] for i in items}:
        subset = [i for i in items if i["provider"] == provider]
        latest = max(i["latest_date"] for i in subset)
        day = date.fromisoformat(latest)
        with get_engine(url).begin() as conn:
            for h in (3, 5):
                grades = {
                    i["symbol"]: i["decisions"][str(h)]["view"]["grade"]
                    for i in subset
                    if i["latest_date"] == latest
                }
                conn.execute(
                    insert(days)
                    .values(provider=provider, as_of=day, horizon=h, grades=grades)
                    .on_conflict_do_nothing()
                )
            pending = conn.execute(
                select(days).where(
                    days.c.provider == provider, days.c.performance.is_(None), days.c.as_of < day
                )
            ).all()
            for row in pending:
                dates = conn.scalars(
                    select(bars.c.trade_date)
                    .where(
                        bars.c.provider == provider,
                        bars.c.trade_date > row.as_of,
                        bars.c.trade_date <= day,
                    )
                    .distinct()
                    .order_by(bars.c.trade_date)
                    .limit(row.horizon)
                ).all()
                if len(dates) < row.horizon:
                    continue
                future = dict(
                    conn.execute(
                        select(days.c.as_of, days.c.grades).where(
                            days.c.provider == provider,
                            days.c.horizon == row.horizon,
                            days.c.as_of.in_(dates),
                        )
                    ).all()
                )
                prices = defaultdict(list)
                for b in conn.execute(
                    select(bars.c.symbol, bars.c.open, bars.c.close, bars.c.low, bars.c.is_adjusted)
                    .where(bars.c.provider == provider, bars.c.trade_date.in_(dates))
                    .order_by(bars.c.trade_date)
                ):
                    prices[b.symbol].append(b)
                stats = performance(row.grades, [future.get(d, {}) for d in dates], prices)
                conn.execute(
                    update(days)
                    .where(
                        days.c.provider == provider,
                        days.c.as_of == row.as_of,
                        days.c.horizon == row.horizon,
                        days.c.performance.is_(None),
                    )
                    .values(performance=stats)
                )


def history(conn, provider, day):
    """直近5市場日の履歴と当日までに確定した区分別成績を返す。"""
    dates = calendar(conn, provider, day, 6)[:-1]
    past = {
        (r.horizon, r.as_of): r.grades
        for r in conn.execute(
            select(days.c.horizon, days.c.as_of, days.c.grades).where(
                days.c.provider == provider, days.c.as_of.in_(dates)
            )
        )
    }
    stats = {"3": {}, "5": {}}
    for h, values in conn.execute(
        select(days.c.horizon, days.c.performance).where(
            days.c.provider == provider, days.c.performance.is_not(None)
        )
    ):
        for grade, v in values.items():
            g = stats[str(h)].setdefault(
                grade, dict(n=0, wins=0, net=0, worst=0, tracked=0, promoted=0)
            )
            for key in g:
                g[key] = min(g[key], v[key]) if key == "worst" else g[key] + v[key]
    return dates, past, stats
