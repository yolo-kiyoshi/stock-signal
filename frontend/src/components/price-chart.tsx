"use client";

import {
  CandlestickSeries,
  ColorType,
  createChart,
  HistogramSeries,
  LineStyle,
  LineSeries,
  type Time,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";

import type { DailyBarsResponse } from "@/types/api";

type Props = {
  payload: DailyBarsResponse;
  horizon: 5 | 20;
  zone?: import("./value-panel").Zone|null;
  historyOnly?: boolean;
  indicators: {
    movingAverage: boolean;
    rsi: boolean;
    resistance: boolean;
    support: boolean;
  };
};

const movingAverageColors: Record<number, string> = {
  5: "#b56b2f",
  20: "#3476a5",
  60: "#75549a",
};

export function PriceChart({ payload, horizon, indicators, zone, historyOnly = false }: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ReturnType<typeof createChart> | null>(null);
  const fullRangeRef = useRef({ from: 0, to: 0 });
  const [zoomPercent, setZoomPercent] = useState(100);
  const [showForecast, setShowForecast] = useState(true);
  const forecast = historyOnly ? undefined : payload.price_forecast;
  const forecastItem = forecast?.items.find((item) => item.horizon_days === horizon);
  const forecastPoint = forecastItem?.status === "validated" ? forecastItem.point : null;
  const forecastVisible = Boolean(showForecast && forecastPoint && forecast?.as_of_date &&
    payload.bars.some((bar) => bar.trade_date === forecast.as_of_date) && payload.source.is_adjusted);
  const forecastStatus = forecastItem?.status ?? forecast?.status ?? "not_generated";
  const forecastMessages: Record<string, string> = {
    not_generated: "価格予測は未生成です。日次更新で生成します。",
    insufficient_data: "価格予測の学習・検証に必要な実績が不足しています。",
    validation_failed: "未使用期間での精度・区間検証を通過していないため、価格予測は表示しません。",
    unadjusted_data: "調整済み日足が必要なため、価格予測は未生成です。",
    unsupported_market: "価格予測はJ-Quantsの日本株データに対応しています。",
    invalid_prediction: "価格予測の値が品質条件を満たしていません。",
  };

  function zoom(factor: number): void {
    const chart = chartRef.current;
    if (!chart) return;
    const fullRange = fullRangeRef.current;
    const fullSpan = Math.max(fullRange.to - fullRange.from, 1);
    const visibleRange = chart.timeScale().getVisibleLogicalRange() ?? fullRange;
    const visibleSpan = Math.max(Number(visibleRange.to) - Number(visibleRange.from), 1);
    const nextSpan = Math.min(fullSpan, Math.max(10, visibleSpan * factor));
    if (nextSpan >= fullSpan) {
      chart.timeScale().fitContent();
      setZoomPercent(100);
      return;
    }
    const center = (Number(visibleRange.from) + Number(visibleRange.to)) / 2;
    const unclampedFrom = center - nextSpan / 2;
    const from = Math.min(
      Math.max(unclampedFrom, fullRange.from),
      fullRange.to - nextSpan,
    );
    chart.timeScale().setVisibleLogicalRange({ from, to: from + nextSpan });
    setZoomPercent(Math.round((fullSpan / nextSpan) * 100));
  }

  function resetZoom(): void {
    chartRef.current?.timeScale().fitContent();
    setZoomPercent(100);
  }

  useEffect(() => {
    const container = containerRef.current;
    if (!container || payload.bars.length === 0) return;

    const chart = createChart(container, {
      width: container.clientWidth,
      height: indicators.rsi ? 560 : 460,
      layout: {
        background: { type: ColorType.Solid, color: "#fffdf8" },
        textColor: "#38433f",
      },
      grid: {
        vertLines: { color: "#eef0e9" },
        horzLines: { color: "#eef0e9" },
      },
      rightPriceScale: { borderColor: "#d8ddd5" },
      timeScale: { borderColor: "#d8ddd5", timeVisible: false },
      handleScroll: {
        mouseWheel: false,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: false,
      },
      handleScale: {
        mouseWheel: false,
        pinch: false,
        axisPressedMouseMove: false,
        axisDoubleClickReset: false,
      },
    });
    chartRef.current = chart;
    fullRangeRef.current = { from: 0, to: payload.bars.length - 1 };
    setZoomPercent(100);
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: "#267551",
      downColor: "#b5453e",
      wickUpColor: "#267551",
      wickDownColor: "#b5453e",
      borderVisible: false,
    });
    candles.setData(payload.bars.map((bar) => ({
      time: bar.trade_date as Time,
      open: Number(bar.open),
      high: Number(bar.high),
      low: Number(bar.low),
      close: Number(bar.close),
    })));

    if (forecastVisible && forecastPoint && forecast?.as_of_date && forecast.base_price) {
      const anchor = { time: forecast.as_of_date as Time, value: forecast.base_price };
      for (const [key, title, color] of [
        ["price", "予測終値", "#7652b3"],
        ["lower", "80%予測区間 下限", "#9b8aae"],
        ["upper", "80%予測区間 上限", "#9b8aae"],
      ] as const) {
        const series = chart.addSeries(LineSeries, {
          title, color, lineWidth: key === "price" ? 2 : 1,
          lineStyle: LineStyle.Dashed, pointMarkersVisible: true,
          pointMarkersRadius: key === "price" ? 5 : 3, priceLineVisible: false,
        });
        series.setData([
          anchor,
          ...(forecast.trading_dates ?? []).filter((date) => date < forecastPoint.target_date)
            .map((date) => ({ time: date as Time })),
          { time: forecastPoint.target_date as Time, value: forecastPoint[key] },
        ]);
      }
      const extraDates = (forecast.trading_dates ?? []).filter((date) =>
        date > payload.bars.at(-1)!.trade_date && date <= forecastPoint.target_date);
      fullRangeRef.current = { from: 0, to: payload.bars.length - 1 + extraDates.length };
    }

    const volume = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
      color: "rgba(87, 103, 98, .28)",
    });
    chart.priceScale("volume").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    volume.setData(payload.bars.map((bar) => ({
      time: bar.trade_date as Time,
      value: bar.volume,
      color: Number(bar.close) >= Number(bar.open)
        ? "rgba(38, 117, 81, .28)"
        : "rgba(181, 69, 62, .28)",
    })));

    if (indicators.movingAverage) {
      const windows = horizon === 5 ? [5, 20] : [20, 60];
      windows.forEach((window) => {
        const series = chart.addSeries(LineSeries, {
          color: movingAverageColors[window],
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: false,
          title: `${window}日線`,
        });
        const values = payload.indicators.moving_averages[String(window)] ?? [];
        series.setData(values.flatMap((value, index) => (
          value == null
            ? []
            : [{ time: payload.bars[index].trade_date as Time, value }]
        )));
      });
    }

    for (const kind of ["resistance", "support"] as const) {
      if (!indicators[kind]) continue;
      const lookback = horizon === 5 ? "60" : "120";
      const bands = (payload.indicators[`${kind}_bands`]?.[lookback] ?? [])
        .toSorted((left, right) => Math.abs(left.distance_percent) - Math.abs(right.distance_percent))
        .slice(0, 3);
      bands.forEach((band, index) => {
        const label = kind === "support" ? "支持帯" : "抵抗帯";
        const series = chart.addSeries(LineSeries, {
          color: kind === "support" ? "rgba(38, 117, 81, .72)" : "rgba(169, 87, 55, .72)",
          lineStyle: kind === "support" ? LineStyle.Dotted : LineStyle.Dashed,
          lineWidth: index === 0 ? 2 : 1,
          priceLineVisible: false,
          lastValueVisible: true,
          title: `${label} ${band.touches}回接触`,
        });
        series.setData([
          { time: payload.bars[0].trade_date as Time, value: band.center },
          { time: payload.bars.at(-1)!.trade_date as Time, value: band.center },
        ]);
      });
    }

    if (indicators.rsi) {
      const rsiWindow = horizon === 5 ? "14" : "28";
      const rsiSeries = chart.addSeries(LineSeries, {
        color: "#75549a",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: true,
        title: `RSI ${rsiWindow}日`,
      }, 1);
      const values = payload.indicators.rsi[rsiWindow] ?? [];
      rsiSeries.setData(values.flatMap((value, index) => (
        value == null
          ? []
          : [{ time: payload.bars[index].trade_date as Time, value }]
      )));
      for (const value of [30, 70]) {
        rsiSeries.createPriceLine({
          price: value,
          color: "rgba(104, 115, 111, .45)",
          lineStyle: LineStyle.Dotted,
          lineWidth: 1,
          axisLabelVisible: true,
          title: value === 70 ? "過熱目安" : "売られ過ぎ目安",
        });
      }
      chart.panes()[1]?.setHeight(130);
    }
    chart.timeScale().fitContent();

    const resizeObserver = new ResizeObserver(() => {
      chart.applyOptions({ width: container.clientWidth });
    });
    resizeObserver.observe(container);
    return () => {
      resizeObserver.disconnect();
      if (chartRef.current === chart) chartRef.current = null;
      chart.remove();
    };
  }, [payload, horizon, indicators, zone, forecastVisible, forecastPoint, forecast]);

  return (
    <div className="price-chart-shell">
      <div className="chart-zoom-controls" role="group" aria-label="チャートの拡大縮小">
        <span>表示 {zoomPercent}%</span>
        <button type="button" onClick={() => zoom(0.75)} aria-label="チャートを拡大" title="チャートを拡大">＋</button>
        <button type="button" onClick={() => zoom(1.35)} aria-label="チャートを縮小" title="チャートを縮小">−</button>
        <button type="button" onClick={resetZoom}>全体</button>
      </div>
      {!historyOnly && <div className="chart-forecast-summary">
        <label><input type="checkbox" checked={showForecast} onChange={(event) => setShowForecast(event.target.checked)} /> 価格予測を重ねる（{horizon}営業日後）</label>
        {forecastPoint ? (
          <p>
            予測基準日 {forecast?.as_of_date} → {forecastPoint.target_date}：
            予測終値 {forecastPoint.price.toLocaleString("ja-JP", { maximumFractionDigits: 2 })}円
            ／80%予測区間 {forecastPoint.lower.toLocaleString("ja-JP", { maximumFractionDigits: 2 })}〜{forecastPoint.upper.toLocaleString("ja-JP", { maximumFractionDigits: 2 })}円。
            破線は基準日と予測点の接続目安で、途中の日の予測ではありません。
            検証期間の区間包含率 {((forecastItem?.metrics?.interval_coverage ?? 0) * 100).toFixed(1)}%
            （{forecastItem?.metrics?.test_count}標本）。
            {!forecastVisible && showForecast && "予測基準日が表示範囲外のため線は表示していません。"}
          </p>
        ) : <p>{forecastMessages[forecastStatus] ?? "表示可能な価格予測がありません。"}</p>}
        <small>調整済み終値の分析情報です。予測区間の包含率は将来を保証せず、投資助言ではありません。</small>
      </div>}
      <div ref={containerRef} className="price-chart" aria-label="日足チャート" />
    </div>
  );
}
