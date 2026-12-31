"""Lightの日別参照データと、決算予定の時点別復元。"""

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert

from stock_signal.domain.market_data import EarningsPublication
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import (
    app_metadata,
    daily_bars,
    daily_valuations,
    earnings_calendar,
    earnings_publications,
    financial_disclosures,
)
from stock_signal.providers.base import LightPlanDataProvider

PUBLICATION_CURSOR = "jquants_earnings_pub_date"
JST = ZoneInfo("Asia/Tokyo")


@dataclass
class StudyHistory:
    """取得日を含む履歴。判定当日以降に初めて取得した内容は使わない。"""

    publications: list[tuple[date, EarningsPublication]]
    disclosures: list[tuple[date, dict]]

    def schedule(self, day: date) -> tuple[bool, date | None, bool]:
        latest: dict[str, EarningsPublication] = {}
        for seen, row in self.publications:
            if max(seen, row.published_date) >= day:
                continue
            current = latest.get(row.fiscal_quarter)
            if not current or row.published_date > current.published_date:
                latest[row.fiscal_quarter] = row
        upcoming = min((r.scheduled_date for r in latest.values()
                        if r.scheduled_date and r.scheduled_date >= day), default=None)
        pending = any(r.scheduled_date is None and (day - r.published_date).days < 120
                      for r in latest.values())
        return bool(latest), upcoming, pending


def load_study_history(url: str, symbol: str, end: date) -> StudyHistory:
    with get_engine(url).connect() as conn:
        publications = [
            (r.first_seen_at.astimezone(JST).date(), EarningsPublication(
                r.symbol, r.published_date, r.scheduled_date,
                r.company_name, r.fiscal_year_end, r.fiscal_quarter,
            ))
            for r in conn.execute(select(earnings_publications).where(
                earnings_publications.c.symbol == symbol,
                earnings_publications.c.published_date < end,
            ).order_by(
                earnings_publications.c.published_date, earnings_publications.c.fiscal_year_end,
            ))
            if r.first_seen_at.astimezone(JST).date() < end
        ]
        disclosures = [
            (r.first_seen_at.astimezone(JST).date(), r.payload)
            for r in conn.execute(select(financial_disclosures).where(
                financial_disclosures.c.symbol == symbol,
                financial_disclosures.c.provider == "jquants",
                financial_disclosures.c.disclosed_date < end,
            ).order_by(financial_disclosures.c.disclosure_no))
            if r.first_seen_at.astimezone(JST).date() < end
        ]
    return StudyHistory(publications, disclosures)


def undecided_symbols(url: str) -> set[str]:
    """直近の公表が未定の銘柄を取得する。別の予定がある場合も警戒を残す。"""
    with get_engine(url).connect() as conn:
        return set(conn.scalars(text("""
            SELECT symbol FROM (
                SELECT DISTINCT ON (symbol, fiscal_quarter)
                       symbol, scheduled_date, published_date
                FROM earnings_publications
                ORDER BY symbol, fiscal_quarter, published_date DESC, fiscal_year_end
            ) latest WHERE scheduled_date IS NULL AND published_date >= :since
        """), {"since": date.today() - timedelta(days=119)}))


def sync_publications(url: str, provider: LightPlanDataProvider, end: date) -> tuple[int, int]:
    """空の公表日も処理済みにし、途中で失敗した場合は前回成功日から再開する。"""
    engine = get_engine(url)
    with engine.connect() as conn:
        cursor = conn.scalar(select(app_metadata.c.value).where(
            app_metadata.c.key == PUBLICATION_CURSOR
        ))
    day = date.fromisoformat(cursor) if cursor else end - timedelta(days=119)
    if day > end:
        raise ValueError("公表履歴の同期基準日を過去に戻せません")
    received = stored = 0
    while day <= end:
        rows = provider.fetch_earnings_publications(day)
        received += len(rows)
        with engine.begin() as conn:
            if rows:
                statement = insert(earnings_publications).values([asdict(r) for r in rows])
                stored += len(conn.scalars(
                    statement.on_conflict_do_nothing().returning(earnings_publications.c.symbol)
                ).all())
            conn.execute(insert(app_metadata).values(
                key=PUBLICATION_CURSOR, value=day.isoformat(),
            ).on_conflict_do_update(
                index_elements=[app_metadata.c.key], set_={"value": day.isoformat()},
            ))
        day += timedelta(days=1)

    # 未定・過去日を取り除く前に最新公表を選ぶ。決算期変更前の予定も復活させない。
    with engine.begin() as conn:
        conn.execute(delete(earnings_calendar).where(earnings_calendar.c.provider == "jquants"))
        conn.execute(text("""
            INSERT INTO earnings_calendar
                (symbol, provider, scheduled_date, company_name, fiscal_year, fiscal_quarter)
            SELECT symbol, 'jquants', scheduled_date, company_name, fiscal_year_end, fiscal_quarter
            FROM (
                SELECT DISTINCT ON (symbol, fiscal_quarter) *
                FROM earnings_publications WHERE published_date <= :day
                ORDER BY symbol, fiscal_quarter, published_date DESC, fiscal_year_end
            ) latest WHERE scheduled_date >= :day
            ON CONFLICT DO NOTHING
        """), {"day": end})
    return received, stored


def sync_valuations(url: str, provider: LightPlanDataProvider, end: date) -> int:
    """初回は直近のTOPIX日、以降は前回分以降を再照会し、休場日を飛ばす。"""
    engine = get_engine(url)
    with engine.connect() as conn:
        last = conn.scalar(select(func.max(daily_valuations.c.trade_date)))
        b = daily_bars.c
        query = select(b.trade_date).where(
            b.provider == "jquants", b.symbol == "TOPIX", b.trade_date <= end
        )
        days = conn.scalars(
            query.where(b.trade_date >= last).order_by(b.trade_date) if last
            else query.order_by(b.trade_date.desc()).limit(1)
        ).all()
    if not days:
        raise ValueError("日次指標の基準となるTOPIX日足がありません")
    stored = 0
    for day in days:
        rows = provider.fetch_daily_valuations(day)
        if not rows:
            raise ValueError(f"{day}の日次指標が未配信または空です")
        with engine.begin() as conn:
            statement = insert(daily_valuations)
            conn.execute(statement.on_conflict_do_update(
                index_elements=["trade_date", "symbol"],
                set_={"metrics": statement.excluded.metrics},
            ), [asdict(row) for row in rows])
        stored += len(rows)
    return stored


def market_comparisons(url: str, day: date) -> dict[str, dict]:
    """基準日当時の普通株で等金額の業種指数と、自銘柄を除いた比較値を作る。"""
    with get_engine(url).connect() as conn:
        metrics = {
            r.symbol: {"valuation": r.metrics, "sectors": {}}
            for r in conn.execute(select(daily_valuations).where(
                daily_valuations.c.trade_date == day
            ))
        }
        rows = conn.execute(text("""
            WITH dates AS (
                SELECT trade_date, close, row_number() OVER (ORDER BY trade_date DESC) - 1 AS n
                FROM daily_bars WHERE symbol='TOPIX' AND provider='jquants'
                  AND trade_date <= :day ORDER BY trade_date DESC LIMIT 61
            ), returns AS (
                SELECT m.symbol, m.sector_33_code, d.n,
                       100 * (s.close / b.close - 1) AS ret,
                       100 * (t.close / d.close - 1) AS market
                FROM sector_memberships m
                JOIN daily_bars s ON s.trade_date=m.as_of_date AND s.symbol=m.symbol
                JOIN dates t ON t.trade_date=s.trade_date AND t.n=0
                JOIN dates d ON d.n IN (20,60)
                JOIN daily_bars b ON b.symbol=m.symbol AND b.trade_date=d.trade_date
                WHERE m.as_of_date=:day AND s.provider='jquants' AND b.provider='jquants'
                  AND s.is_adjusted AND b.is_adjusted AND s.close>0 AND b.close>0
                  AND d.close>0 AND t.close>0
            )
            SELECT *, count(*) OVER w AS members, sum(ret) OVER w AS total
            FROM returns WINDOW w AS (PARTITION BY sector_33_code, n)
        """), {"day": day})
        for row in rows:
            if row.members < 2:
                continue
            peers = (row.total - row.ret) / (row.members - 1)
            item = metrics.setdefault(row.symbol, {"valuation": None, "sectors": {}})
            item["sectors"][row.n] = {
                "sector_code": row.sector_33_code, "window": row.n,
                "index": round(100 + float(row.total / row.members), 4),
                "peer_count": row.members - 1,
                "peer_return_percent": round(float(peers), 4),
                "relative_pp": round(float(row.ret - peers), 4),
                "vs_topix_pp": round(float(peers - row.market), 4),
            }
    return metrics
