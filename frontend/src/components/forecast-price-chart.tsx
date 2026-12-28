"use client";

import { useEffect, useState } from "react";
import { PriceChart } from "@/components/price-chart";
import type { DailyBarsResponse } from "@/types/api";

const ranges = { "1m": "1か月", "3m": "3か月", "6m": "6か月", "1y": "1年", all: "全期間" };
const overlays = { movingAverage: "移動平均線", rsi: "RSI", resistance: "抵抗帯", support: "支持帯" };
type Indicators = Record<keyof typeof overlays, boolean>;

type Levels = {zone?: import("./value-panel").Zone|null; day?: string};
function ChartData({ path, indicators, zone, day }: Levels & { path: string; indicators: Indicators }) {
  const [payload, setPayload] = useState<DailyBarsResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    fetch(path, { cache: "no-store", signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error();
        const data: DailyBarsResponse = await response.json();
        if (!controller.signal.aborted) setPayload(data);
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [path, attempt]);

  if (failed) return <p role="alert">日足を取得できませんでした。
    <button className="quiet-button" onClick={() => { setFailed(false); setAttempt(n => n + 1); }}>再試行</button>
  </p>;
  if (!payload) return <p role="status">日足を読み込んでいます…</p>;
  const latest = payload.bars.at(-1);
  if (!latest) return <p>この期間に表示できる日足がありません。</p>;
  return <>
    <p className="forecast-muted">{payload.range.from} 〜 {payload.range.to} ／ {payload.source.is_adjusted ? "調整済み" : "未調整"}
      {" ／ "}終値 <strong>{Number(latest.close).toLocaleString("ja-JP")}円</strong></p>
    <PriceChart payload={payload} horizon={5} indicators={indicators} historyOnly zone={payload.source.is_adjusted && latest.trade_date===day ? zone : null} />
  </>;
}

export function ForecastPriceChart({ symbol, provider, revision, zone, day }: Levels & {
  symbol: string; provider: string; revision: number;
}) {
  const [range, setRange] = useState("6m");
  const [indicators, setIndicators] = useState<Indicators>({
    movingAverage: true, rsi: false, resistance: true, support: true,
  });
  const params = new URLSearchParams({ provider, range });
  const path = `/api/backend/instruments/${encodeURIComponent(symbol)}/daily-bars?${params}`;

  return <section className="forecast-price-chart" aria-label={`${symbol}の日足・出来高`}>
    <div className="chart-controls">
      <div className="range-switch" role="group" aria-label="実績チャートの表示期間">
        {Object.entries(ranges).map(([key, label]) =>
          <button key={key} className={range === key ? "active" : ""} aria-pressed={range === key}
            onClick={() => setRange(key)}>{label}</button>)}
      </div>
      <div className="indicator-switches">
        {(Object.keys(overlays) as (keyof Indicators)[]).map(key =>
          <label key={key}><input type="checkbox" checked={indicators[key]}
            onChange={() => setIndicators(old => ({ ...old, [key]: !old[key] }))} />{overlays[key]}</label>)}
      </div>
    </div>
    <ChartData day={day} zone={zone} key={`${path}:${revision}`} path={path} indicators={indicators} />
  </section>;
}
