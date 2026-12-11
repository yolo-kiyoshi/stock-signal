"use client";

import { useEffect, useState } from "react";

type Metrics = {
  brier: number | null; hold_ece: number | null; risk_ece: number | null;
  coverage: number | null; actions: Record<string, number>; buy_hold_rate: number | null;
  common_count?: number; common_brier?: number | null; current_common_brier?: number | null;
  trade_count: number; mean_net_return_percent: number | null; worst_adverse_percent: number | null;
};
type Fold = {
  phase: string; train_count: number; calibration_count: number; test_count: number;
  evaluation_start: string; evaluation_end_exclusive: string; models: Record<string, Metrics>;
};
type Report = {
  symbol_count: number; sample_count: number; version: string; provider: string; cost_bps: number;
  note: string; input_hash: string;
  audit: Array<{ status: string; bars: number; usable_bars: number; start: string | null; end: string | null }>;
  data_quality?: { symbols_with_gaps: number; missing_observations: number; note: string };
  groups: Record<string, { status: string; reason?: string; selected_model?: string; review_ready?: boolean;
    checks?: Record<string, boolean>; folds: Fold[] }>;
};
const names: Record<string, string> = {
  prior: "全体頻度の基準", current: "現行・銘柄別頻度", logistic: "銘柄横断・ロジスティック回帰",
  gradient_boosting: "銘柄横断・勾配ブースティング",
};
const checks: Record<string, string> = {
  enough_final_examples: "最終評価200例以上", enough_candidates: "購入候補30件以上",
  beats_prior: "基準頻度より確率誤差が小さい", hold_calibrated: "維持確率の校正誤差10%以下",
  risk_calibrated: "失敗・無効化の校正誤差10%以下", beats_current_on_common: "共通100例以上で現行より誤差改善",
  positive_after_cost: "コスト控除後の平均リターンが正",
};
const pct = (value: number | null) => value == null ? "—" : `${(value * 100).toFixed(1)}%`;
const num = (value: number | null) => value == null ? "—" : value.toFixed(3);

export function ForecastResearch({ revision }: { revision: number }) {
  const [data, setData] = useState<{ report: Report | null; created_at?: string } | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/backend/forecast-research", { signal: controller.signal, cache: "no-store" })
      .then(async response => { if (!response.ok) throw new Error(); return response.json(); })
      .then(value => { setData(value); setError(false); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [revision]);
  const report = data?.report;
  return <details className="forecast-research">
    <summary>過去データによるモデル改善・比較結果</summary>
    {error ? <p role="alert">比較結果を取得できませんでした。保存結果を再読み込みしてください。</p>
      : !data ? <p>比較結果を読み込み中です。</p>
      : !report ? <p>比較検証は未実行です。<code>make forecast-research</code>で学習・比較結果を保存できます。</p>
      : <>
        <p>{report.symbol_count.toLocaleString()}銘柄・{report.sample_count.toLocaleString()}学習例（期間別の合計）。
          データ品質を通過した銘柄：{report.audit.filter(row => row.status === "ready").length.toLocaleString()}。
          保存日時：{data.created_at ? new Date(data.created_at).toLocaleString("ja-JP") : "—"}。</p>
        {report.data_quality && <p>日足の欠落がある銘柄：{report.data_quality.symbols_with_gaps.toLocaleString()}、
          欠落観測数：{report.data_quality.missing_observations.toLocaleString()}。{report.data_quality.note}</p>}
        <p>{report.note} この結果は保存時のデータによるもので、日次更新では再学習しません。</p>
        <p>共通の日付で学習・確率校正・評価を分離。開発2期間でモデルを選択し、最終期間では選択済みモデルだけを評価します。
          分類閾値は既存と同じです。往復コスト：{report.cost_bps} bp。</p>
        {Object.entries(report.groups).map(([horizon, group]) => <section key={horizon}>
          <h3>{horizon}営業日先：{group.selected_model ? names[group.selected_model] : "比較に必要な標本が不足"}</h3>
          <p>{group.reason ?? (group.review_ready ? "一次確認基準を満たしました。採用前の追加検証が必要です。" : "採用確認基準に未達です。現行モデルを継続します。")}</p>
          {group.folds.map((fold, index) => <details key={index} open={fold.phase === "final"}>
            <summary>{fold.phase === "final" ? "未使用の最終評価" : `開発比較 ${index + 1}`}：{fold.evaluation_start}〜{fold.evaluation_end_exclusive}未満</summary>
            <p>学習 {fold.train_count.toLocaleString()}例／校正 {fold.calibration_count.toLocaleString()}例／評価 {fold.test_count.toLocaleString()}例</p>
            <div className="forecast-research-table"><table><thead><tr>
              <th>モデル</th><th>確率誤差↓</th><th>維持校正誤差↓</th><th>失敗校正誤差↓</th><th>判定可能率</th>
              <th>購入候補数</th><th>候補の維持率</th><th>取引数</th><th>平均リターン</th><th>最大逆行</th>
            </tr></thead><tbody>{Object.entries(fold.models).map(([key, value]) => <tr key={key}>
              <th>{names[key]}</th><td>{num(value.brier)}</td><td>{pct(value.hold_ece)}</td><td>{pct(value.risk_ece)}</td>
              <td>{pct(value.coverage)}</td><td>{value.actions.buy_candidate}</td><td>{pct(value.buy_hold_rate)}</td>
              <td>{value.trade_count}</td><td>{value.mean_net_return_percent == null ? "—" : `${value.mean_net_return_percent.toFixed(2)}%`}</td>
              <td>{value.worst_adverse_percent == null ? "—" : `${value.worst_adverse_percent.toFixed(2)}%`}</td>
            </tr>)}</tbody></table></div>
            {Object.entries(fold.models).filter(([, value]) => value.common_count !== undefined).map(([key, value]) => <p key={key}>
              共通標本での比較（{names[key]}）：{value.common_count}例、確率誤差 {num(value.common_brier ?? null)}
              ／ 現行 {num(value.current_common_brier ?? null)}。
            </p>)}
          </details>)}
          {group.checks && <ul>{Object.entries(group.checks).map(([key, passed]) => <li key={key}>{passed ? "適合" : "未達"}：{checks[key]}</li>)}</ul>}
        </section>)}
        <p>確率誤差は4分類Brierスコア（小さいほど良い）。現行モデルは確率を出せた標本だけの値のため、全体の値との単純比較はできません。
          採用確認には両モデル共通の評価標本での比較も使用します。候補数は銘柄・日付単位で、同じ銘柄の再登場を含みます。</p>
      </>}
  </details>;
}
