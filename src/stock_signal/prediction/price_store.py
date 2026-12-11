"""価格予測を入力版ごとに保存し、画面では保存結果だけを参照する。"""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import price_forecasts
from stock_signal.prediction.price import VERSION, input_key, price_forecast


def save_price_forecast(database_url, bars):
    """同一版を再利用し、過去の予測は上書きしない。"""
    if not bars:
        return price_forecast(bars)
    ordered = sorted(bars, key=lambda b: b.trade_date)
    key = input_key(ordered)
    with get_engine(database_url).connect() as connection:
        saved = connection.execute(select(price_forecasts.c.forecast_json).where(
            price_forecasts.c.input_hash == key
        )).scalar_one_or_none()
    if saved is not None:
        return saved
    result = price_forecast(ordered)
    latest = ordered[-1]
    with get_engine(database_url).begin() as connection:
        connection.execute(insert(price_forecasts).values(
            input_hash=key, symbol=latest.symbol, provider=latest.provider,
            as_of_date=latest.trade_date, version=VERSION, forecast_json=result,
        ).on_conflict_do_nothing())
    return result


def read_price_forecast(database_url, bars):
    """価格訂正・更新後に古い予測を重ねないよう、入力の一致を確認する。"""
    if not bars:
        return {"status": "not_generated", "items": []}
    with get_engine(database_url).connect() as connection:
        row = connection.execute(select(
            price_forecasts.c.forecast_json, price_forecasts.c.created_at,
        ).where(price_forecasts.c.input_hash == input_key(bars))).first()
    if row is None:
        return {"status": "not_generated", "items": []}
    return {**row.forecast_json, "generated_at": row.created_at.isoformat()}
