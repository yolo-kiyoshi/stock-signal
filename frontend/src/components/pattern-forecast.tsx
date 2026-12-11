import type { AnalysisResponse } from "@/types/api";

export function PatternForecastView({ forecast }: { forecast: AnalysisResponse["pattern_forecast"] }) {
  if (!forecast) return null;
  const percent = (value: number) => `${(value * 100).toFixed(1)}%`;
  const outcomes = [
    ["held_breakout", "成立・維持", "var(--green)"],
    ["failed_breakout", "成立後に失敗", "var(--accent)"],
    ["invalidated_first", "成立前に無効化", "var(--red)"],
    ["no_event", "どちらもなし", "var(--muted)"],
  ] as const;
  return <section className="entry-stage-card forecast-scenarios">
    <span className="eyebrow">形成中パターンの先行分析・研究用</span>
    <p>{forecast.message}</p>
    <small>実績基準日：{forecast.as_of_date ?? "未取得"}。期間は営業日単位です。</small>
    {forecast.status === "no_setup" && <p>対象の形成中パターンは検出されていません。</p>}
    {forecast.items.map((item) => <article className="candidate-refresh-note" key={`${item.kind}-${item.horizon_days}`}>
      <strong>{item.name}・{item.horizon_days}営業日以内</strong>
      <p>形成中／終値突破の確認水準：{item.trigger.toFixed(2)}、安値での無効化水準：{item.invalidation.toFixed(2)}</p>
      {item.status === "validated" && item.probabilities ? <>
        <div className="forecast-probability-bar" aria-hidden="true">{outcomes.map(([key, , color]) => <span key={key} style={{ width: `${item.probabilities![key] * 100}%`, background: color }} />)}</div>
        <ul className="forecast-probability-legend">{outcomes.map(([key, label, color]) => <li key={key}><i style={{ background: color }} aria-hidden="true" />{label}<b>{percent(item.probabilities![key])}</b></li>)}</ul>
        <p>予測上の成立確率：{percent(item.probabilities.held_breakout + item.probabilities.failed_breakout)}</p>
        <small>内訳：期間末まで維持 {percent(item.probabilities.held_breakout)} ／ 突破後に失敗 {percent(item.probabilities.failed_breakout)}</small>
        <p>成立前に無効化：{percent(item.probabilities.invalidated_first)} ／ 期間内にどちらも発生せず：{percent(item.probabilities.no_event)}</p>
        <small>実績での成立確認ではありません。価格の上昇率・利益が出る確率を表すものではありません。</small>
      </> : <p>{item.status === "insufficient_data" ? "学習・校正・検証の標本不足のため確率は未生成です。" : "未使用期間での検証基準に届かないため、確率を表示していません。"}</p>}
      <small>学習 {item.metrics.train_count}件 ／ 校正 {item.metrics.calibration_count}件 ／ 検証 {item.metrics.test_count}件</small>
      {item.status === "insufficient_data" && <div className="forecast-sample-counts">{([
        ["学習", item.metrics.train_count, 30], ["校正", item.metrics.calibration_count, 15], ["検証", item.metrics.test_count, 15],
      ] as const).map(([label, count, minimum]) => <label key={label}>{label} {count} / 最低{minimum}件<progress value={Math.min(count, minimum)} max={minimum} /></label>)}</div>}
      {item.tested_through && <p>学習ラベル期限：{item.trained_through} ／ 検証期限：{item.tested_through}。収益改善は未確認です。</p>}
    </article>)}
  </section>;
}
