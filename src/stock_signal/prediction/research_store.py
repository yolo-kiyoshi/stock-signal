"""銘柄横断の比較結果をDBへ保存し、画面に最新結果を返す。"""

from uuid import uuid4

from sqlalchemy import insert, select

from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import forecast_research_runs


def save_research(database_url, report):
    """モデルの自動採用を行わず、実行単位で比較結果を保存する。"""
    from stock_signal.prediction.research_audit import audit_saved_calendar

    audit_saved_calendar(database_url, report)
    run_id = str(uuid4())
    with get_engine(database_url).begin() as connection:
        connection.execute(insert(forecast_research_runs).values(id=run_id, report_json=report))
    return run_id


def latest_research(database_url):
    """学習を起動せず、保存済みの比較を読む。"""
    with get_engine(database_url).connect() as connection:
        row = (
            connection.execute(
                select(forecast_research_runs)
                .order_by(forecast_research_runs.c.created_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
    if row is None:
        return {"report": None}
    return {
        "id": row["id"],
        "created_at": row["created_at"].isoformat(),
        "report": row["report_json"],
    }
