"""投資妙味の日別スナップショットと全市場検証を分けて保持する。"""

from datetime import date

from sqlalchemy import func, null, select
from sqlalchemy.dialects.postgresql import insert

from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import value_snapshots as table
from stock_signal.prediction.value_forward import VERSION, freeze, settle
from stock_signal.prediction.value_score import profiles


def save(url, report, rows):
    """同日再計算では検証結果を日次の空レポートで消さない。"""
    values = profiles(rows, report["end"])
    if not values:
        raise ValueError("市場基準日と同日の日足がありません")
    stmt = insert(table).values(
        as_of=date.fromisoformat(report["end"]),
        version=VERSION,
        profiles=values,
        study=report if report["results"] else null(),
    )
    with get_engine(url).begin() as conn:
        recorded = conn.scalar(
            stmt.on_conflict_do_update(
                index_elements=["as_of", "version"],
                set_={
                    "profiles": stmt.excluded.profiles,
                    "created_at": func.now(),
                    "study": func.coalesce(stmt.excluded.study, table.c.study),
                },
            ).returning(table.c.created_at)
        )
        day = date.fromisoformat(report["end"])
        freeze(conn, day, values, recorded)
        settle(conn, day)
    return len(values)


def refresh(url, study=False):
    """通常更新では価格位置だけを再計算し、全市場比較は明示実行する。"""
    from stock_signal.prediction.value_study import run

    report, rows = run(url, study=study)
    return save(url, report, rows)


def load(conn, day):
    """最新日と一致した価格位置だけを返し、検証は期間を明記して返す。"""
    base = (
        select(table.c.study)
        .where(table.c.version == VERSION, table.c.study.is_not(None), table.c.as_of <= day)
        .order_by(table.c.as_of.desc())
        .limit(1)
    )
    row = conn.execute(
        select(table.c.profiles, table.c.created_at).where(
            table.c.version == VERSION, table.c.as_of == day
        )
    ).first()
    return (row.profiles if row else {}, row.created_at if row else None, conn.scalar(base))
