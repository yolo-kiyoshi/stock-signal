"""先行分析を実績・方向確率と混ぜず、入力版ごとにDBへ保存する。"""

from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from stock_signal.domain.market_data import DailyBar
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import pattern_forecasts
from stock_signal.prediction.forecast import VERSION, fingerprint, forecast


def load_or_create_forecast(database_url: str, bars: Sequence[DailyBar]) -> dict:
    """同一実績・モデル版なら保存結果を再利用する。価格訂正時は再生成する。"""
    ordered = sorted(bars, key=lambda b: b.trade_date)
    if not ordered:
        return forecast(ordered)
    key = fingerprint(ordered)
    with get_engine(database_url).connect() as connection:
        saved = connection.execute(
            select(pattern_forecasts.c.forecast_json).where(pattern_forecasts.c.input_hash == key)
        ).scalar_one_or_none()
    if saved is not None:
        with get_engine(database_url).begin() as connection:
            connection.execute(
                update(pattern_forecasts)
                .where(
                    pattern_forecasts.c.input_hash == key,
                )
                .values(checked_at=func.now())
            )
        return saved
    result = forecast(ordered)
    latest = ordered[-1]
    with get_engine(database_url).begin() as connection:
        connection.execute(
            insert(pattern_forecasts)
            .values(
                input_hash=key,
                symbol=latest.symbol,
                provider=latest.provider,
                as_of_date=latest.trade_date,
                version=VERSION,
                forecast_json=result,
            )
            .on_conflict_do_nothing()
        )
    return result
