"use client";

import { useEffect, useState } from "react";
import { ForecastResearch } from "@/components/forecast-research";
import { PatternForecastView } from "@/components/pattern-forecast";
import { ForecastStudyView } from "@/components/forecast-study";
import { forecastActionLabels, visibleForecastRows } from "@/lib/forecast-summary";
import type { ForecastAction, ForecastDashboardResponse, ForecastHorizon, ForecastRow } from "@/types/forecast";

const labels: Record<string, string> = {
  validated: "確率生成済み", insufficient_data: "標本不足", validation_failed: "検証未達",
  no_setup: "形成なし", unadjusted_data: "調整済み日足待ち", not_generated: "未生成",
  stale: "再生成待ち", invalid_prediction: "予測値の確認待ち",
};
const descriptions: Record<ForecastAction, string> = {
  buy_candidate: "成立・維持の可能性が高く、失敗・無効化が低い",
  watch: "確認待ち、または予測不足による判定保留",
  avoid_new_buy: "失敗・無効化の可能性が高い",
};
const percent = (value: number | null) => value == null ? "—" : `${(value * 100).toFixed(1)}%`;

export function ForecastDashboard({ onSelect }: { onSelect: (item: ForecastRow) => void }) {
  const [data, setData] = useState<ForecastDashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [horizon, setHorizon] = useState<ForecastHorizon>("5");
  const [action, setAction] = useState<ForecastAction | "all">("buy_candidate");
  const [status, setStatus] = useState("all");
  const [assessment, setAssessment] = useState("all");
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/backend/pattern-forecasts", { signal: controller.signal, cache: "no-store" })
      .then(async (response) => {
        if (!response.ok) throw new Error("予測一覧を取得できませんでした");
        const payload = await response.json() as ForecastDashboardResponse;
        if (!payload.decision_counts) throw new Error("分類情報を取得できませんでした。API更新後に再読み込みしてください");
        return payload;
      }).then(setData).catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "取得に失敗しました");
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [revision]);
  const items = visibleForecastRows(data?.items ?? [], horizon, action, status, query, assessment);
  const pageCount = Math.max(1, Math.ceil(items.length / 30));
  const currentPage = Math.min(page, pageCount - 1);
  const pageItems = items.slice(currentPage * 30, (currentPage + 1) * 30);
  const selected = pageItems.find(item => `${item.provider}:${item.symbol}` === selectedKey) ?? pageItems[0];
  const decision = selected?.decisions[horizon];
  const actionLabel = action === "all" ? "すべての区分" : forecastActionLabels[action];
  function chooseAction(value: ForecastAction | "all") {
    setAction(value); setStatus("all"); setAssessment("all"); setQuery(""); setPage(0); setSelectedKey(null);
  }

  return <section className="forecast-dashboard">
    <header className="forecast-heading">
      <div><span className="eyebrow">予測から銘柄を絞り込む</span><h2>予測分析</h2>
        <p>予測ベースの検討区分です。財務・市場環境などを含む既存の購入判定とは別に、先行する形状の見込みを分類します。</p></div>
      <button className="quiet-button" disabled={loading} onClick={() => {
        setLoading(true); setError(null); setRevision(value => value + 1);
      }}>{loading ? "読込中…" : "保存結果を再読み込み"}</button>
    </header>
    <div className="forecast-heading">
      <div className="forecast-horizons" aria-label="予測分類の期間">{(["3", "5"] as const).map(day => <button key={day} aria-pressed={horizon === day} onClick={() => {
        setHorizon(day); setPage(0); setSelectedKey(null);
      }}>{day}営業日先</button>)}</div>
      <span className="forecast-muted">日々の予測更新：<code>make update</code></span>
    </div>
    {error && <p role="alert" className="decision-warning">{error}。{data ? "表示中の結果は前回の読込結果です。" : "再読み込みをお試しください。"}</p>}
    {data && <>
      <div className="forecast-decision-cards" aria-label={`${horizon}営業日先の予測区分・全銘柄`}>
        {(Object.keys(forecastActionLabels) as ForecastAction[]).map(key => <button key={key}
          className={`forecast-action-${key}`} aria-pressed={action === key} onClick={() => chooseAction(key)}>
          <span>{forecastActionLabels[key]}</span><strong>{data.decision_counts[horizon][key]}<small>銘柄</small></strong>
          <p>{descriptions[key]}</p>
          {key === "watch" && <small>うち判定保留 {data.pending_counts[horizon]}銘柄</small>}
        </button>)}
      </div>
      <div className="forecast-classification-note">
        <button className="quiet-button" aria-pressed={action === "all"} onClick={() => chooseAction("all")}>全{data.total}銘柄を見る</button>
        <details><summary>分類の根拠</summary>
          <p>購入候補：成立・維持が{percent(data.decision_policy.buy_hold_min)}以上、失敗・無効化が{percent(data.decision_policy.buy_risk_max)}以下。新規購入回避：失敗・無効化が{percent(data.decision_policy.avoid_risk_min)}以上。それ以外は様子見です。</p>
          <p>同じ期間の複数形状が食い違う場合は回避側を優先します。検証済みの予測のみ使用し、未生成・標本不足・検証未達・日足更新後の未照合は様子見（判定保留）です。</p>
          <p>研究用の分類基準であり、利益確率や収益改善を実証した基準ではありません。</p>
        </details>
      </div>
    </>}
    <ForecastResearch revision={revision} />
    <div className="forecast-layout">
      <section className="forecast-list-panel" aria-label="予測区分別の銘柄一覧">
        <h3 className="forecast-list-title">{horizon}営業日先 · {actionLabel}</h3>
        <label>銘柄名・コードで絞り込み<input value={query} onChange={e => { setQuery(e.target.value); setPage(0); }} placeholder="例：7203" /></label>
        <div className="forecast-secondary-filters">
          <label>予測による評価<select value={assessment} onChange={e => { setAssessment(e.target.value); setPage(0); }}>
            <option value="all">すべて</option><option value="evaluated">評価済み</option><option value="pending">判定保留</option>
          </select></label>
          <label>予測の状態<select value={status} onChange={e => { setStatus(e.target.value); setPage(0); }}>
            <option value="all">すべて</option>{Object.entries(labels).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
          </select></label>
        </div>
        <p className="forecast-muted">{loading ? "読込中…" : `表示 ${items.length}銘柄`} ／ 予測の根拠が強い順</p>
        {pageItems.map(item => {
          const current = item.decisions[horizon];
          return <button className="forecast-instrument" key={`${item.provider}:${item.symbol}`}
            aria-pressed={selected?.symbol === item.symbol && selected?.provider === item.provider}
            onClick={() => setSelectedKey(`${item.provider}:${item.symbol}`)}>
            <span><b>{item.symbol}</b> {item.display_name}</span>
            <span className={`forecast-badge forecast-action-${current.action}`}>{forecastActionLabels[current.action]}{current.evaluated ? "" : " · 判定保留"}</span>
            <span className="forecast-row-reason">{current.reason}</span>
            {current.evaluated && <span className="forecast-row-probabilities">維持 {percent(current.hold_probability)} ／ 失敗・無効化 {percent(current.risk_probability)}</span>}
            <small>{labels[current.status] ?? current.status} ／ 予測 {item.forecast?.as_of_date ?? "未生成"}</small>
          </button>;
        })}
        {!loading && !items.length && !error && <div className="forecast-empty">
          <p>{data?.total ? `${horizon}営業日先の「${actionLabel}」に該当する銘柄はありません。` : "保存日足がありません。make updateでデータを更新してください。"}</p>
          {action === "buy_candidate" && !!data?.pending_counts[horizon] && <p>予測を評価できない{data.pending_counts[horizon]}銘柄は、様子見の判定保留に分類しています。</p>}
          {action !== "watch" && !!data?.total && <button className="quiet-button" onClick={() => chooseAction("watch")}>様子見を確認する</button>}
        </div>}
        {pageCount > 1 && <nav className="forecast-pagination" aria-label="予測一覧ページ">
          <button disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>前へ</button>
          <span>{currentPage + 1} / {pageCount}</span>
          <button disabled={currentPage + 1 === pageCount} onClick={() => setPage(currentPage + 1)}>次へ</button>
        </nav>}
      </section>
      <section className="forecast-detail" aria-live="polite">
        {selected && decision ? <>
          <header className="forecast-heading"><div><span className="eyebrow">{selected.symbol} · {selected.provider}</span><h3>{selected.display_name}</h3></div>
            <button className="quiet-button" onClick={() => onSelect(selected)}>実績チャートを見る</button></header>
          <article className={`forecast-decision-detail forecast-action-${decision.action}`}>
            <span className="eyebrow">{horizon}営業日先 · 予測ベースの検討区分</span>
            <h3>{forecastActionLabels[decision.action]}{decision.evaluated ? "" : "（判定保留）"}</h3>
            <p>{decision.reason}</p>
            {decision.evaluated && <div className="forecast-study-metrics"><span>成立・維持 <b>{percent(decision.hold_probability)}</b></span><span>失敗・無効化 <b>{percent(decision.risk_probability)}</b></span></div>}
            <small>日足 {selected.latest_date} ／ 予測 {selected.forecast?.as_of_date ?? "未生成"}。注文指示ではなく分析情報です。</small>
          </article>
          <details className="forecast-evidence" open><summary>分類に使った{horizon}営業日先の予測</summary>
            {selected.stale ? <p className="forecast-empty">日足が更新されています。make updateで再生成すると最新の予測を表示できます。</p>
              : selected.forecast ? <PatternForecastView forecast={{ ...selected.forecast, items: selected.forecast.items.filter(item => item.horizon_days === Number(horizon)) }} />
                : <p className="forecast-empty">予測は未生成です。make updateの対象は保有・ウォッチ・市場分析対象の銘柄です。</p>}
          </details>
          <details className="forecast-evidence"><summary>過去の比較検証を見る・実行する</summary>
            <ForecastStudyView key={`${selected.provider}:${selected.symbol}:${revision}:${horizon}`} symbol={selected.symbol} provider={selected.provider} initialHorizon={Number(horizon)} />
          </details>
        </> : <div className="forecast-empty"><h3>{actionLabel}の詳細</h3><p>上の分類から銘柄を絞り込むと、区分の理由と予測の内訳をここに表示します。</p></div>}
      </section>
    </div>
  </section>;
}
