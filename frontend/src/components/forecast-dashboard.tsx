"use client";

import { useEffect, useRef, useState } from "react";
import { ValuePanel, valueLabel } from "@/components/value-panel";
import { ValueStudy, ValueForward } from "@/components/value-study";
import { ForecastPriceChart } from "@/components/forecast-price-chart";
import { ForecastResearch } from "@/components/forecast-research";
import { PatternForecastView } from "@/components/pattern-forecast";
import { ForecastStudyView } from "@/components/forecast-study";
import { visibleForecastRows } from "@/lib/forecast-summary";
import type { Grade, ForecastDashboardResponse, ForecastHorizon, ForecastRow } from "@/types/forecast";

const labels: Record<string, string> = {
  validated: "確率生成済み", insufficient_data: "標本不足", validation_failed: "検証未達",
  no_setup: "形成なし", unadjusted_data: "調整済み日足待ち", not_generated: "未生成",
  stale: "再生成待ち", invalid_prediction: "予測値の確認待ち",
};
const names: Record<Grade, string> = {
  S: "S 最優先検討", A: "A 購入検討", B: "B 上抜け待ち", C: "C 押し目待ち",
  D: "D 反転監視", E: "E 中立", F: "F 新規購入警戒", N: "判定不能",
};
const grades = Object.keys(names) as Grade[];
const number = (v: number | null) => v == null ? "未算出" : v.toLocaleString("ja-JP", {maximumFractionDigits: 2});
const tone = (key: Grade) => key === "F" ? "avoid_new_buy" : ["S", "A"].includes(key) ? "buy_candidate" : "watch";
const percent = (value: number | null) => value == null ? "—" : `${(value * 100).toFixed(1)}%`;

export function ForecastDashboard() {
  const [chartOpen, setChartOpen] = useState(false);
  const detail = useRef<HTMLElement>(null);
  const [data, setData] = useState<ForecastDashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [horizon, setHorizon] = useState<ForecastHorizon>("5");
  const [grade, setGrade] = useState<Grade | "all">("all");
  const [strategy, setStrategy] = useState("all");
  const [rating, setRating] = useState("all");
  const [style,setStyle] = useState("押し目");
  const [phase,setPhase] = useState("all");
  const [sort, setSort] = useState("grade");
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
  const rows = data?.items ?? [];
  const viewOf = (r: ForecastRow) => r.decisions[horizon].view;
  const counts = grades.map(g => rows.filter(r => viewOf(r)?.grade === g).length);
  const performance = data?.performance?.jquants?.[horizon];
  const expected = (r: ForecastRow) => {
    const v = viewOf(r);
    const stats = v && data?.performance?.[r.provider]?.[horizon]?.[v.grade];
    return stats && stats.n >= 30 ? stats.net / stats.n : null;
  };
  const items = visibleForecastRows(rows, horizon, "all", status, query, assessment).filter(row => {
    const v = viewOf(row);
    return (phase==="all" || row.value?.state===phase)
      && (sort!=="change" || (row.value?.detail?.change[style] ?? 0)>0)
      && v && (grade === "all" || v.grade === grade)
      && (strategy === "all" || v.strategy === strategy || (strategy === "業績成長" && v.growth))
      && (rating === "all" || v.rating === rating);
  }).sort((a,b) => {
    const x = viewOf(a)!, y = viewOf(b)!;
    const rank = (r: ForecastRow) => sort==="change" ? r.value?.detail?.change[style]
      : sort==="value" ? r.value?.detail?.scores[style] : sort === "net" ? expected(r) : sort === "rr" ? viewOf(r)?.rr : null;
    return ((rank(b) ?? -Infinity) - (rank(a) ?? -Infinity))
      || grades.indexOf(x.grade) - grades.indexOf(y.grade)
      || (b.decisions[horizon].hold_probability ?? -1) - (a.decisions[horizon].hold_probability ?? -1);
  });
  const pageCount = Math.max(1, Math.ceil(items.length / 30));
  const currentPage = Math.min(page, pageCount - 1);
  const pageItems = items.slice(currentPage * 30, (currentPage + 1) * 30);
  const selected = pageItems.find(item => `${item.provider}:${item.symbol}` === selectedKey) ?? pageItems[0];
  useEffect(() => {
    if (detail.current) detail.current.scrollTop = 0;
  }, [selected?.symbol, selected?.provider, chartOpen]);

  const decision = selected?.decisions[horizon];
  const view = decision?.view;
  const actionLabel = grade === "all" ? "すべての区分" : names[grade];
  function chooseGrade(value: Grade | "all") {
    setGrade(value); setStatus("all"); setAssessment("all"); setQuery(""); setPage(0); setSelectedKey(null);
    setPhase("all"); setSort("grade"); setStrategy("all"); setRating("all");
  }

  return <section className="forecast-dashboard">
    <header className="forecast-heading">
      <div><span className="eyebrow">予測から銘柄を絞り込む</span><h2>予測分析</h2>
        <p>同日の5日スイング分析に、選択した期間の形成予測を合わせます。B・C・Dはそれぞれ確認を待つ条件が違います。</p></div>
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
      <div className="forecast-counts" aria-label="検討区分別の銘柄数">
        {grades.map((key, index) => <button key={key} aria-pressed={grade === key} onClick={() => chooseGrade(key)}>
          <span>{names[key]}</span><strong>{counts[index].toLocaleString()} 銘柄</strong>
        </button>)}
      </div>
      <div className="forecast-classification-note">
        <button className="quiet-button" aria-pressed={grade === "all"} onClick={() => chooseGrade("all")}>全{data.total}銘柄を見る</button>
        <details><summary>分類の根拠</summary>
          <p>S・Aはスイングの最終候補。Sは財務確認済み、実行準備完了、損益比2以上で、予測の購入条件も満たした場合です。警戒を優先します。</p>
          <p>Bは上抜け、Cは支持線での反発、Dは安値切り上げを監視します。形成なしでも同日の分析から判断できる場合があります。</p>
          <p>予測評価の暫定基準（維持下限／失敗・無効化上限）は強い上昇期待60%／15%、上昇期待50%／20%、上昇兆候40%／20%、形成監視30%／25%。失敗・無効化40%以上は警戒、60%以上は強い警戒です。利益確率ではありません。</p>
        </details>
      </div>
      <details className="forecast-evidence"><summary>区分別の実績・購入検討への移行率（全市場）</summary>
        <p>日次記録後の翌日始値から{horizon}日目終値まで。往復0.2%控除、途中決済なし。移行率は期間中にS・Aになった割合です。</p>
        {!performance || !Object.keys(performance).length ? <p>期間を満了した記録がありません。</p> :
          <div className="forecast-research-table"><table><thead><tr><th>区分</th><th>件数</th><th>勝率</th><th>平均純損益率</th><th>最大逆行</th><th>移行率</th></tr></thead>
          <tbody>{grades.map(g => { const v = performance[g]; return v && <tr key={g}><th>{names[g]}</th><td>{v.n}</td>
            <td>{percent(v.n ? v.wins/v.n : null)}</td><td>{v.n ? number(v.net/v.n)+"%" : "—"}</td>
            <td>{v.n ? number(v.worst)+"%" : "—"}</td><td>{percent(v.tracked ? v.promoted/v.tracked : null)}</td></tr>; })}</tbody></table></div>}
      </details>
    </>}
    {data?.value_forward && <ValueForward report={data.value_forward} style={style} />}
    {data?.value_study && <ValueStudy report={data.value_study} />}
    <ForecastResearch revision={revision} />
    <div className="forecast-layout">
      <section className="forecast-list-panel" aria-label="予測区分別の銘柄一覧">
        <h3 className="forecast-list-title">{horizon}営業日先 · {actionLabel}</h3>
        <label>銘柄名・コードで絞り込み<input value={query} onChange={e => { setQuery(e.target.value); setPage(0); }} placeholder="例：7203" /></label>
        <div className="forecast-secondary-filters">
          <label>妙味の評価軸<select value={style} onChange={e=>{setStyle(e.target.value);setPage(0);}}>
            {["押し目","安値圏","ブレイクアウト","成長株","バランス"].map(k=><option key={k}>{k}</option>)}
          </select></label>
          <label>押し目分類<select value={phase} onChange={e=>{setPhase(e.target.value);setPage(0);}}>
            <option value="all">すべて</option>{Array.from(new Set(rows.flatMap(r=>r.value?[r.value.state]:[]))).sort().map(k=><option key={k}>{k}</option>)}
          </select></label>
          <label>投資戦略<select value={strategy} onChange={e => {setStrategy(e.target.value); setPage(0);}}>
            <option value="all">すべて</option>{["ブレイクアウト","上昇トレンド継続","押し目反発","底打ち反転","先行反転","レンジ反発","業績成長","未特定"].map(k => <option key={k}>{k}</option>)}
          </select></label>
          <label>予測評価<select value={rating} onChange={e => {setRating(e.target.value); setPage(0);}}>
            <option value="all">すべて</option>{["強い上昇期待","上昇期待","上昇兆候","形成監視","方向感なし","下落警戒","強い下落警戒","判定不能"].map(k => <option key={k}>{k}</option>)}
          </select></label>
          <label>予測による評価<select value={assessment} onChange={e => { setAssessment(e.target.value); setPage(0); }}>
            <option value="all">すべて</option><option value="evaluated">評価済み</option><option value="pending">判定保留</option>
          </select></label>
          <label>予測の状態<select value={status} onChange={e => { setStatus(e.target.value); setPage(0); }}>
            <option value="all">すべて</option>{Object.entries(labels).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
          </select></label>
        </div>
        <label>並び順<select value={sort} onChange={e => {setSort(e.target.value); setPage(0);}}>
          <option value="value">妙味スコア順</option><option value="change">前日比改善順（上昇のみ）</option><option value="grade">区分・維持確率順</option><option value="rr">損益比順</option>
          <option value="net">区分別の平均純損益率順（30件以上）</option></select></label>
        <p className="forecast-muted">表示 {items.length}銘柄</p>
        {pageItems.map(item => {
          const current = item.decisions[horizon];
          const info = current.view!;
          return <button className="forecast-instrument" key={`${item.provider}:${item.symbol}`}
            aria-pressed={selected?.symbol === item.symbol && selected?.provider === item.provider}
            onClick={() => setSelectedKey(`${item.provider}:${item.symbol}`)}>
            <span><b>{item.symbol}</b> {item.display_name}</span>
            <span className={`forecast-badge forecast-action-${tone(info.grade)}`}>{names[info.grade]}</span>
            <span className="forecast-row-reason">{info.strategy} ／ 予測 {info.rating} ／ R/R {number(info.rr)}</span>
            <span className="forecast-row-reason">{info.reason}</span>
            {item.value && <strong className="forecast-row-reason">{valueLabel(item.value,style)}</strong>}
            {sort === "net" && <small>区分平均 {expected(item) == null ? "未算出" : number(expected(item))+"%"}</small>}
            {current.evaluated && <span className="forecast-row-probabilities">維持 {percent(current.hold_probability)} ／ 失敗・無効化 {percent(current.risk_probability)}</span>}
            <small>{labels[current.status] ?? current.status} ／ 予測 {item.forecast?.as_of_date ?? "未生成"}</small>
          </button>;
        })}
        {!loading && !items.length && !error && <div className="forecast-empty">
          <p>{data?.total ? `${horizon}営業日先の「${actionLabel}」に該当する銘柄はありません。` : "保存日足がありません。make updateでデータを更新してください。"}</p>
          <button className="quiet-button" onClick={() => chooseGrade("all")}>絞り込みを解除</button>
        </div>}
        {pageCount > 1 && <nav className="forecast-pagination" aria-label="予測一覧ページ">
          <button disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>前へ</button>
          <span>{currentPage + 1} / {pageCount}</span>
          <button disabled={currentPage + 1 === pageCount} onClick={() => setPage(currentPage + 1)}>次へ</button>
        </nav>}
      </section>
      <section className="forecast-detail" ref={detail} aria-live="polite">
        {selected && decision && view ? <>
          <header className="forecast-heading"><div><span className="eyebrow">{selected.symbol} · {selected.provider}</span><h3>{selected.display_name}</h3></div>
            <button className="quiet-button" aria-expanded={chartOpen} aria-controls="forecast-history"
              onClick={() => setChartOpen(open => !open)}>{chartOpen ? "実績チャートを閉じる" : "実績チャートを見る"}</button>
          </header>
          <div id="forecast-history" hidden={!chartOpen}>
            {chartOpen && <ForecastPriceChart zone={selected.value?.detail?.zone} day={selected.latest_date} symbol={selected.symbol} provider={selected.provider} revision={revision} />}
          </div>
          <article className={`forecast-decision-detail forecast-action-${tone(view.grade)}`}>
            <span className="eyebrow">{selected.latest_date} · {view.strategy}{view.growth && view.strategy !== "業績成長" && " ／ 業績成長"}</span>
            <h3>{names[view.grade]}</h3>
            <p>{view.reason}</p><p><b>次の確認条件</b>　{view.next_step}</p>
            <div className="forecast-study-metrics">{([["基準価格",view.price],["注目水準",view.trigger],["無効化",view.stop],["目標",view.target],["損益比",view.rr],["無効化までの下落幅（%）",view.loss]] as const).map(([k,v]) => <span key={k}>{k} <b>{number(v)}</b></span>)}</div>
            <p>直近の区分　{view.history.map(d => <small key={d.date} title={d.date}>{d.date.slice(5)} {d.grade ? names[d.grade] : "記録なし"}　</small>)}</p>
            <h4>{horizon}営業日先の予測評価　{view.rating}</h4>
            <p>{decision.reason}</p>
            {decision.evaluated && <div className="forecast-study-metrics"><span>成立・維持 <b>{percent(decision.hold_probability)}</b></span><span>失敗・無効化 <b>{percent(decision.risk_probability)}</b></span></div>}
            <small>日足 {selected.latest_date} ／ 予測 {selected.forecast?.as_of_date ?? "未生成"}。注文指示ではなく分析情報です。</small>
          </article>
          {selected.value ? <ValuePanel value={selected.value} style={style} /> : <p className="forecast-muted">最新日と一致する押し目判定がありません。</p>}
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
