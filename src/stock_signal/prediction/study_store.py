"""比較検証レポートをDBへ保存し、同一条件の再計算を避ける。"""

from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from stock_signal.database import load_daily_bars
from stock_signal.domain.analysis import ANALYSIS_ENGINE_VERSION
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import pattern_forecast_studies
from stock_signal.prediction.decision import POLICY_VERSION
from stock_signal.prediction.forecast import fingerprint
from stock_signal.prediction.study import walk_forward_study

STUDY_VERSION = "pattern-study-v2"


def _inputs(database_url: str, symbol: str, provider: str, cost_bps: float):
    bars = load_daily_bars(database_url, symbol, provider=provider)
    market = load_daily_bars(database_url, "TOPIX", provider="jquants")
    key = sha256(
        str(
            (
                fingerprint(bars),
                fingerprint(market),
                float(cost_bps),
                STUDY_VERSION,
                POLICY_VERSION,
                ANALYSIS_ENGINE_VERSION,
            )
        ).encode()
    ).hexdigest()
    return bars, market, key


def save_study(database_url: str, symbol: str, provider: str, cost_bps: float = 20) -> dict:
    """現在の保存データで比較し、入力・モデル・コストの組み合わせごとに残す。"""
    bars, market, key = _inputs(database_url, symbol, provider, cost_bps)
    if not bars:
        raise ValueError("比較検証に使う日足データがありません")
    with get_engine(database_url).connect() as connection:
        saved = connection.execute(
            select(pattern_forecast_studies.c.report_json).where(
                pattern_forecast_studies.c.cache_key == key,
            )
        ).scalar_one_or_none()
    if saved is not None:
        return {"report": saved, "stale": False}
    report = walk_forward_study(bars, cost_bps=cost_bps, market_bars=market)
    with get_engine(database_url).begin() as connection:
        connection.execute(
            insert(pattern_forecast_studies)
            .values(
                cache_key=key,
                symbol=symbol,
                provider=provider,
                report_json=report,
            )
            .on_conflict_do_nothing()
        )
    return {"report": report, "stale": False}


def latest_study(database_url: str, symbol: str, provider: str) -> dict:
    """再計算せず保存済み比較を読み、入力の変更を明示する。"""
    with get_engine(database_url).connect() as connection:
        row = (
            connection.execute(
                select(pattern_forecast_studies)
                .where(
                    pattern_forecast_studies.c.symbol == symbol,
                    pattern_forecast_studies.c.provider == provider,
                )
                .order_by(pattern_forecast_studies.c.created_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
    if row is None:
        return {"report": None, "stale": False}
    report = row["report_json"]
    _, _, key = _inputs(database_url, symbol, provider, report["cost_bps"])
    return {"report": report, "stale": key != row["cache_key"]}
