"""確認済み比較の5営業日モデルを再現し、並行検証用に固定する。"""

from concurrent.futures import ProcessPoolExecutor
from datetime import date
from functools import partial
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path

import joblib
from sklearn import __version__
from sqlalchemy import select

from stock_signal.database import load_daily_bars
from stock_signal.persistence.engine import get_engine
from stock_signal.persistence.schema import daily_bars
from stock_signal.prediction.forecast import fingerprint
from stock_signal.prediction.research import VERSION, _extract, fit_classifier
from stock_signal.prediction.research_store import latest_research


def prepare(url):
    """入力と学習区間が比較時と一致した場合だけ新規ファイルに保存する。"""
    run = latest_research(url)
    report = run["report"]
    group = report["groups"]["5"]
    fold = group["folds"][-1]
    if (
        report["version"] != VERSION
        or report["provider"] != "jquants"
        or group["selected_model"] != "gradient_boosting"
        or group["threshold"]["hold_min"] != 0.4
        or group["threshold"]["risk_max"] != 0.15
        or report["cost_bps"] != 20
    ):
        raise ValueError("並行検証対象の比較結果と一致しません")
    market = load_daily_bars(url, "TOPIX", provider="jquants")
    digest = sha256((VERSION + fingerprint(market) + str(report["cost_bps"])).encode())
    with get_engine(url).connect() as conn:
        symbols = list(
            conn.scalars(
                select(daily_bars.c.symbol)
                .where(daily_bars.c.provider == "jquants", daily_bars.c.symbol != "TOPIX")
                .distinct()
                .order_by(daily_bars.c.symbol)
            )
        )
    extract = partial(_extract, database_url=url, provider="jquants", market=market, cost_bps=20)
    train, cal = [], []
    boundary = date.fromisoformat(fold["calibration_start"])
    end = date.fromisoformat(fold["evaluation_start"])
    with ProcessPoolExecutor(max_workers=5, mp_context=get_context("spawn")) as pool:
        for i, (key, _, rows) in enumerate(pool.map(extract, symbols, chunksize=10), 1):
            digest.update(key.encode())
            train.extend(r for r in rows if r.horizon == 5 and r.end < boundary)
            cal.extend(r for r in rows if r.horizon == 5 and boundary <= r.date and r.end < end)
            if i % 500 == 0:
                print(i, flush=True)
    if (
        digest.hexdigest() != report["input_hash"]
        or len(train) != fold["train_count"]
        or len(cal) != fold["calibration_count"]
    ):
        raise ValueError("比較時点から入力が変化しました")
    model, temp = fit_classifier(train, cal, "gradient_boosting")
    if temp != fold["models"]["gradient_boosting"]["temperature"]:
        raise ValueError("校正結果が一致しません")
    path = Path("models") / f"shadow-{run['id']}.joblib"
    with path.open("xb") as stream:
        joblib.dump((model, temp), stream)
    print(run["id"], sha256(path.read_bytes()).hexdigest(), __version__, len(train), len(cal))
