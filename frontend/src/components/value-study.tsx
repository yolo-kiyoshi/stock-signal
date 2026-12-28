"use client";

import { useState } from "react";

export type ValueReport = {
  symbols: number; start: string; boundary: string; end: string; cost_bps: number;
  results: { period: string; horizon: number; condition: string; count: number; win_rate: number; mean: number; worst: number }[];
};

export function ValueStudy({ report }: { report: ValueReport }) {
  const [period, setPeriod] = useState("後半");
  const [horizon, setHorizon] = useState(20);
  const results = report.results.filter(r => r.period === period && r.horizon === horizon);
  const base = results.find(r => r.condition === "全標本");
  const percent = (n: number) => `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  return <details className="forecast-research">
    <summary>価格位置と押し目の全市場検証</summary>
    <p>対象 {report.symbols.toLocaleString()}銘柄 ／ 保存期間 {report.start} 〜 {report.end}。
      前半と後半の境界は {report.boundary}。境界をまたぐ観測と欠損を除外します。</p>
    <div className="chart-controls">
      <div className="range-switch" role="group" aria-label="検証期間">
        {["前半", "後半"].map(k => <button key={k} aria-pressed={period === k}
          className={period === k ? "active" : ""} onClick={() => setPeriod(k)}>{k}</button>)}
      </div>
      <div className="range-switch" role="group" aria-label="保有日数">
        {[5,10,20,60].map(h => <button key={h} aria-pressed={horizon === h}
          className={horizon === h ? "active" : ""} onClick={() => setHorizon(h)}>{h}営業日</button>)}
      </div>
    </div>
    <p>翌営業日始値から満期終値まで、往復{report.cost_bps / 100}%控除。全標本との差はパーセントポイントです。</p>
    <div className="forecast-research-table"><table>
      <thead><tr><th>観測条件</th><th>件数</th><th>勝率</th><th>平均純損益率</th><th>全標本との差</th><th>最大逆行</th></tr></thead>
      <tbody>{results.map(v => <tr key={v.condition}>
        <th>{v.condition}</th><td>{v.count.toLocaleString()}</td><td>{(v.win_rate*100).toFixed(1)}%</td>
        <td>{percent(v.mean)}</td><td>{base ? (v.mean-base.mean).toFixed(2) : "—"}</td><td>{percent(v.worst)}</td>
      </tr>)}</tbody>
    </table></div>
    <p>同じ銘柄・保有期間の重複があります。安値圏は52週位置25%以下、市場調整はTOPIXの20日騰落率−3%以下です。
      財務は開示と初回取得の翌日以降に確認できた範囲のみ。該当例のない条件は表示しません。スコアそのものの検証成績ではありません。</p>
  </details>;
}

type Stats = {n:number; wins:number; net:number; worst:number};
export type ForwardReport = Record<string,{days:number; groups:Record<string,Record<string,Stats>>}>;

export function ValueForward({report,style}:{report:ForwardReport;style:string}) {
  const [h,setH]=useState("5");
  const groups=report[h]?.groups[style];
  return <details className="forecast-research">
    <summary>投資妙味の点数別成績（日次記録後・{style}）</summary>
    <div className="range-switch" role="group" aria-label="点数別成績の期間">
      {["5","10","20","60"].map(n=><button key={n} aria-pressed={h===n} className={h===n?"active":""}
        onClick={()=>setH(n)}>{n}営業日</button>)}
    </div>
    <p>初回の点数を固定し、翌営業日始値から満期終値までの仮想成績を比較します。往復0.2%控除。評価軸は一覧の「妙味の評価軸」で切り替えます。</p>
    {!groups ? <p>この期間を満了した有効な記録はありません。</p> : <>
      <p>対象の判定日数 {report[h].days}日。同一銘柄や保有期間の重複があります。</p>
      <div className="forecast-research-table"><table><thead><tr><th>点数</th><th>件数</th><th>勝率</th><th>平均純損益率</th><th>最大逆行</th></tr></thead>
      <tbody>{[["all","全採点銘柄"],["85","85〜100"],["70","70〜84"],["55","55〜69"],["40","40〜54"],["25","25〜39"],["0","0〜24"]].map(([k,label])=>{
        const g=groups[k];
        return <tr key={k}><th>{label}</th><td>{g?.n??0}</td><td>{g?(100*g.wins/g.n).toFixed(1)+"%":"—"}</td>
          <td>{g?(g.net/g.n).toFixed(2)+"%":"—"}</td><td>{g?g.worst.toFixed(2)+"%":"—"}</td></tr>;
      })}</tbody></table></div>
    </>}
  </details>;
}
