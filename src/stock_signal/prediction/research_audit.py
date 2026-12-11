"""保存日足の共通日付を基準に、観測期間内の欠落を監査する。"""

from bisect import bisect_left, bisect_right
from collections import defaultdict

from sqlalchemy import func, select

from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import daily_bars


def summarize_gaps(audit, dates_by_symbol):
    """正式な営業日カレンダーではなく、保存市場日付との差分を明示する。"""
    calendar = sorted({day for dates in dates_by_symbol.values() for day in dates})
    missing = {}
    mismatch = []
    for row in audit:
        dates = sorted(dates_by_symbol.get(row["symbol"], []))
        if not dates:
            if row["bars"]:
                mismatch.append(row["symbol"])
            continue
        if (
            len(dates) != row["bars"]
            or str(dates[0]) != row["start"]
            or str(dates[-1]) != row["end"]
        ):
            mismatch.append(row["symbol"])
        expected = bisect_right(calendar, dates[-1]) - bisect_left(calendar, dates[0])
        gap = expected - len(dates)
        if gap:
            missing[row["symbol"]] = gap
    return {
        "calendar_days": len(calendar),
        "symbols_with_gaps": len(missing),
        "missing_observations": sum(missing.values()),
        "missing_by_symbol": missing,
        "changed_date_coverage": mismatch,
        "note": "保存市場日付との差分であり、取得欠損・売買停止を区別しません。"
        "予測期間は保存された3／5本の日足で評価し、欠落日を補完していません。"
        "当時の上場銘柄集合と正式な取引日カレンダーによる検証は未実施です。",
    }


def audit_saved_calendar(database_url, report):
    """保存時点のデータ品質を比較レポートへ付加する。"""
    if "provider" not in report or "audit" not in report:
        return
    statement = (
        select(daily_bars.c.symbol, func.array_agg(daily_bars.c.trade_date))
        .where(
            daily_bars.c.provider == report["provider"],
            daily_bars.c.symbol != "TOPIX",
        )
        .group_by(daily_bars.c.symbol)
    )
    with get_engine(database_url).connect() as connection:
        dates = defaultdict(list, connection.execute(statement).all())
    report["data_quality"] = summarize_gaps(report["audit"], dates)
