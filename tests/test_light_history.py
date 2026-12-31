"""公表履歴の時点整合、日次指標と業種比較の検証。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_batch import LightRecordingProvider, make_bar

from stock_signal.database import next_earnings_date, replace_instruments, upsert_daily_bars
from stock_signal.domain.market_data import EarningsPublication
from stock_signal.light_history import (
    StudyHistory,
    market_comparisons,
    sync_publications,
    sync_valuations,
    undecided_symbols,
)
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import earnings_publications


def test_postponement_withdrawal_and_first_seen_cutoff(database_url):
    today = date.today()
    first = today - timedelta(days=3)
    row = EarningsPublication("7203", first, today + timedelta(days=5), "試験", "0331", "FY")
    change = replace(row, published_date=first + timedelta(days=1),
                     scheduled_date=today + timedelta(days=8), fiscal_year_end="1231")
    withdrawn = replace(change, published_date=today, scheduled_date=None)

    class Provider(LightRecordingProvider):
        def fetch_earnings_publications(self, day):
            return [r for r in (row, change, withdrawn) if r.published_date == day]

    provider = Provider()
    assert sync_publications(database_url, provider, first) == (1, 1)
    assert next_earnings_date(database_url, row.symbol, first) == row.scheduled_date
    assert sync_publications(database_url, provider, change.published_date) == (2, 1)
    assert next_earnings_date(database_url, row.symbol, today) == change.scheduled_date
    assert sync_publications(database_url, provider, today) == (2, 1)
    assert sync_publications(database_url, provider, today) == (1, 0)
    assert next_earnings_date(database_url, row.symbol, today) is None
    assert undecided_symbols(database_url) == {"7203"}
    with get_engine(database_url).connect() as conn:
        assert conn.scalar(select(func.count()).select_from(earnings_publications)) == 3
    history = StudyHistory([(first, row), (today, change), (today, withdrawn)], [])
    assert history.schedule(first) == (False, None, False)
    assert history.schedule(today) == (True, row.scheduled_date, False)
    assert history.schedule(today + timedelta(days=1)) == (True, None, True)


def test_daily_comparisons_use_only_same_day_members_and_exclude_self(database_url):
    day = date(2026, 12, 30)
    bars = [replace(make_bar("TOPIX", day - timedelta(days=n), "jquants"),
                    open=Decimal(100), low=Decimal(99), high=Decimal(101), close=Decimal(100))
            for n in range(61)]
    members = []
    for symbol, price, sector in [("7203", 112, "1"), ("1111", 103, "1"),
                                  ("2222", 107, "1"), ("3333", 150, "2")]:
        members.append(dict(symbol=symbol, provider="jquants", market="試験", display_name=symbol,
                            instrument_type="stock", sector_33_code=sector, as_of_date=day))
        bars.extend(replace(bars[n], symbol=symbol, high=Decimal(101 if n else price + 1),
                            close=Decimal(100 if n else price))
                    for n in (0, 20, 60))
    upsert_daily_bars(database_url, bars)
    replace_instruments(database_url, "jquants", members)
    sync_valuations(database_url, LightRecordingProvider(), day)
    replace_instruments(database_url, "jquants", [
        dict(m, sector_33_code="2", as_of_date=day + timedelta(days=1)) for m in members
    ])
    result = market_comparisons(database_url, day)
    assert result["7203"]["valuation"] == {"PER": 10}
    assert "3333" not in result
    for window in (20, 60):
        sector = result["7203"]["sectors"][window]
        assert sector["index"] == pytest.approx(107.3333)
        assert sector["relative_pp"] == 7
        assert sector["vs_topix_pp"] == 5
        assert sector["peer_count"] == 2
    assert not market_comparisons(database_url, day - timedelta(days=1))
