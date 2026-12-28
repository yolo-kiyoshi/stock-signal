"use client";

import { useEffect, useState } from "react";
import type { ForecastStudyResponse } from "@/types/forecast";

const strategies = { current_rules: "現行方式", forming_only: "形成条件のみ", forming_with_forecast: "予測併用" };
const percent = (value: number | null) => value == null ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;

export function ForecastStudyView({ symbol, provider, initialHorizon = 3 }: { symbol: string; provider: string; initialHorizon?: number }) {
  const [data, setData] = useState<ForecastStudyResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [horizon, setHorizon] = useState(initialHorizon);
  const path = `/api/backend/instruments/${encodeURIComponent(symbol)}/pattern-forecast-study?provider=${encodeURIComponent(provider)}`;
  useEffect(() => {
    const controller = new AbortController();
    fetch(path, { signal: controller.signal, cache: "no-store" }).then(async response => {
      if (!response.ok) throw new Error("比較結果を取得できませんでした");
      return response.json() as Promise<ForecastStudyResponse>;
    }).then(setData).catch((reason: unknown) => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "比較結果の取得失敗");
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [path]);
  async function run() {
    setRunning(true); setError(null);
    try {
      const response = await fetch(path, { method: "POST" });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail ?? "比較検証に失敗しました");
      setData(payload);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "比較検証に失敗しました"); }
    finally { setRunning(false); }
  }
  return <section className="forecast-study" aria-busy={running || loading}>
    <header className="forecast-heading"><div><span className="eyebrow">保存日足による比較</span><h3>先行予測で結果は変わるか</h3></div>
      <button className="quiet-button" disabled={running || loading} onClick={run}>{running ? "比較検証中…" : "比較検証を実行"}</button></header>
    <p className="forecast-muted">未来情報を使わず日付順に再学習します。往復コスト0.2%。処理には時間がかかる場合があります。</p>
    {error && <p role="alert" className="decision-warning">{error}</p>}
    {loading && <p>保存結果を読込中…</p>}
    {!loading && !data?.report && !error && <p className="forecast-empty">比較検証はまだ実行されていません。実行すると結果を保存し、次回も確認できます。</p>}
    {data?.report && <>
      {data.stale && <p className="decision-warning">日足または分析方式が変わっています。以下は過去の保存結果です。再検証してください。</p>}
      <p>データ基準日：{data.report.as_of_date} ／ 往復コスト：{(data.report.cost_bps / 100).toFixed(2)}%</p>
      <div className="forecast-horizons" aria-label="比較期間">{[3, 5].map(day => <button key={day} aria-pressed={horizon === day} onClick={() => setHorizon(day)}>{day}営業日先</button>)}</div>
      {data.report.groups.filter(group => group.horizon_days === horizon).map(group => {
        const scale = Math.max(1, ...Object.values(group.strategies).map(value => Math.abs(value.mean_net_return_percent ?? 0)));
        return <article className="forecast-study-group" key={group.pattern}>
          <h4>{group.pattern === "rectangle" ? "レンジ上抜け" : "ダブルボトム"}</h4>
          <p>形成条件 {group.setup_count}件 ／ 確率生成 {group.forecast_count}件 ／ 先行シグナル {group.alert_count}件</p>
          {group.forecast_count === 0 && <p className="forecast-muted">確率を生成できる条件を満たす例がなく、予測併用の改善は評価できません。</p>}
          <div className="forecast-table-scroll"><table className="forecast-study-table"><caption>コスト控除後の平均リターン比較</caption>
            <thead><tr><th>方式</th><th>取引件数</th><th>平均リターン</th><th>最悪の逆行率</th></tr></thead>
            <tbody>{Object.entries(strategies).map(([key, name]) => {
              const value = group.strategies[key];
              const rate = value.mean_net_return_percent;
              const width = rate == null ? 0 : Math.abs(rate) / scale * 50;
              return <tr key={key}><th>{name}</th><td>{value.trade_count}</td><td>
                <b>{percent(rate)}</b>{rate != null && <div className="forecast-return-axis" aria-hidden="true"><span style={{ left: `${rate < 0 ? 50 - width : 50}%`, width: `${width}%`, background: rate < 0 ? "var(--red)" : "var(--green)" }} /></div>}
              </td><td>{percent(value.worst_adverse_percent)}</td></tr>;
            })}</tbody></table></div>
          {group.grades && <details><summary>形成時の区分別バックテスト</summary>
            <p>同じ形状の検証済み予測を使い、翌日始値から無効化または満期までを集計。過去の財務・資金条件がないため、テクニカル購入候補は除きます。複数形状は別集計です。</p>
            {Object.keys(group.grades).length === 0 && <p>集計できる実績がありません。</p>}
            {Object.entries(group.grades).map(([key, v]) => <p key={key}>{key} ／ {v.count}件 ／ 勝率 {(v.win_rate*100).toFixed(1)}% ／ 平均純損益率 {percent(v.mean)} ／ 最大逆行 {percent(v.worst)}</p>)}
          </details>}
          <div className="forecast-study-metrics">
            <span>突破までの先行日数 <b>{group.mean_lead_days == null ? "—" : `${group.mean_lead_days.toFixed(1)}日`}</b></span>
            <span>{data.report?.signal_target === "held_breakout" ? "維持に至らなかった割合" : "シグナル中の未成立率"} <b>{group.false_positive_rate == null ? "—" : `${(group.false_positive_rate * 100).toFixed(1)}%`}</b></span>
          </div>
        </article>;
      })}
      <small>「—」は対象がなく評価できない項目です。0%の成績を意味しません。</small>
      <details><summary>比較の条件と限界</summary><p>{data.report.note}</p></details>
    </>}
  </section>;
}
