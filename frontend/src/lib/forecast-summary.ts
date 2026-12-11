import type { ForecastAction, ForecastHorizon, ForecastRow } from "../types/forecast";

export const forecastActionLabels: Record<ForecastAction, string> = {
  buy_candidate: "購入候補", watch: "様子見", avoid_new_buy: "新規購入回避",
};

export function visibleForecastRows(
  rows: ForecastRow[], horizon: ForecastHorizon, action: ForecastAction | "all",
  status: string, query: string, assessment: string,
): ForecastRow[] {
  const normalized = query.normalize("NFKC").trim().toLowerCase();
  const ranks = { buy_candidate: 0, watch: 1, avoid_new_buy: 2 };
  return rows.filter(item => {
    const decision = item.decisions[horizon];
    return (action === "all" || decision.action === action)
      && (status === "all" || decision.status === status)
      && (assessment === "all" || decision.evaluated === (assessment === "evaluated"))
      && `${item.symbol} ${item.display_name}`.normalize("NFKC").toLowerCase().includes(normalized);
  }).sort((a, b) => {
    const left = a.decisions[horizon], right = b.decisions[horizon];
    return ranks[left.action] - ranks[right.action]
      || Number(right.evaluated) - Number(left.evaluated)
      || (right.sort_score ?? -1) - (left.sort_score ?? -1)
      || a.symbol.localeCompare(b.symbol) || a.provider.localeCompare(b.provider);
  });
}
