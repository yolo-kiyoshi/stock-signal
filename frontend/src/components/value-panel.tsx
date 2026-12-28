export type Zone = { lower: number; upper: number; source: string };
export type ValueProfile = {
  state: string; financial: string;
  detail: null | { scores: Record<string,number>; change: Record<string,number>;
    previous_state: string|null; parts: (number|null)[]; reasons: string[]; cap: number;
    zone: Zone|null; rr: number|null; stop: number|null; target: number|null };
} & Partial<Record<`${"year"|"ytd"|"d20"|"d60"}_${"low"|"high"|"position"|"rise"|"draw"}`|"gap25"|"gap75"|"gap200"|"market"|"relative"|"rsi",number|null>>;

const num = (n?: number|null, unit="") => n == null ? "—" : n.toLocaleString("ja-JP",{maximumFractionDigits:2})+unit;
export function valueLabel(v: ValueProfile, style: string) {
  const s = v.detail?.scores[style], change = v.detail?.change[style];
  if (s == null) return v.state+" ／ 未採点";
  const level = s >= 85 ? "最注目" : s >= 70 ? "注目" : s >= 55 ? "監視" : s >= 40 ? "中立" : s >= 25 ? "慎重" : "警戒";
  const delta = change == null ? "" : "（前日比 "+(change>0?"+":"")+change+"）";
  return v.state+" ／ "+level+" "+s+"点"+delta+(change!=null && change>0 && s>=70 && s-change<70 ? " ↑ 70点到達" : "");
}

export function ValuePanel({value:v, style}:{value:ValueProfile; style:string}) {
  const d=v.detail, z=d?.zone;
  return <article className="forecast-decision-detail">
    <span className="eyebrow">投資妙味 · {style}重視 ／ 日足共通・試験評価</span>
    <h3>{valueLabel(v,style)}</h3>
    {d?.previous_state && d.previous_state!==v.state && <p>前営業日の分類　{d.previous_state}</p>}
    <p>{z ? <>押し目注目帯　<b>{num(z.lower)} 〜 {num(z.upper)}円</b>（{z.source}付近）</> : "押し目注目帯　条件未充足または資料不足"}</p>
    {d && <p>現在値の損益比 {num(d.rr)} ／ 無効化 {num(d.stop,"円")} ／ 上値目安 {num(d.target,"円")}</p>}
    {d?.reasons.length ? <p>上限 {d.cap}点　{d.reasons.join("・")}</p> : null}
    <div className="forecast-research-table"><table><thead><tr>{["期間","安値","高値","安値比","高値比","位置"].map(k=><th key={k}>{k}</th>)}</tr></thead>
    <tbody>{(["ytd","year","d20","d60"] as const).map((k,i)=><tr key={k}><th>{["年初来","52週","20日","60日"][i]}</th>
      {(["low","high","rise","draw","position"] as const).map((m,j)=><td key={m}>{num(v[`${k}_${m}`],j<2?"円":"%")}</td>)}
    </tr>)}</tbody></table></div>
    <small>位置は期間安値が0%、高値が100%。財務 {v.financial} ／ RSI {num(v.rsi)}</small>
    <details><summary>移動平均・市場比較・採点根拠</summary>
      <p>移動平均乖離　25日 {num(v.gap25,"%")} ／ 75日 {num(v.gap75,"%")} ／ 200日 {num(v.gap200,"%")}</p>
      <p>20日間のTOPIX {num(v.market,"%")} ／ 銘柄との差（銘柄 − TOPIX） {num(v.relative,"pt")}</p>
      {d && <p>押し目の基礎点　{d.parts.map((n,i)=>["位置","基調","反発","財務","損益比","市場"][i]+" "+num(n)+"/"+[20,20,20,20,15,5][i]).join(" ／ ")}</p>}
      <small>スタイルに応じて配点と位置評価を変更。未確認の財務は加点なし。点数は利益確率ではありません。注目帯は支持候補付近で損益比2以上になる範囲です。</small>
    </details>
  </article>;
}
