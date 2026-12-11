import assert from "node:assert/strict";
import test from "node:test";
import { visibleForecastRows } from "./forecast-summary.ts";
import type { ForecastAction, ForecastDecision, ForecastRow } from "../types/forecast.ts";

function decision(action: ForecastAction, evaluated = true, score: number | null = 0.6): ForecastDecision {
  return { action, evaluated, horizon_days: 5, policy_version: "test", pattern_name: null,
    hold_probability: null, risk_probability: null, evidence_count: evaluated ? 1 : 0,
    sort_score: score, status: evaluated ? "validated" : "insufficient_data", reason: "検証用" };
}
function row(symbol: string, five: ForecastDecision, three = decision("watch")): ForecastRow {
  return { symbol, display_name: `銘柄${symbol}`, provider: "test", latest_date: "2026-12-03",
    generated_at: null, stale: false, status: "validated", forecast: null, decisions: { "3": three, "5": five } };
}
const rows = [
  row("1111", decision("buy_candidate", true, 0.65), decision("avoid_new_buy")),
  row("2222", decision("watch", false, null)),
  row("3333", decision("buy_candidate", true, 0.8)),
  row("4444", decision("watch", true, 0.5)),
];

test("期間別の区分を使って購入候補を絞り、根拠順に表示する", () => {
  assert.deepEqual(visibleForecastRows(rows, "5", "buy_candidate", "all", "", "all").map(x => x.symbol), ["3333", "1111"]);
  assert.deepEqual(visibleForecastRows(rows, "3", "buy_candidate", "all", "", "all"), []);
  assert.deepEqual(visibleForecastRows(rows, "3", "avoid_new_buy", "all", "", "all").map(x => x.symbol), ["1111"]);
});
test("様子見の評価済みを先に表示し、判定保留を別に絞り込める", () => {
  assert.deepEqual(visibleForecastRows(rows, "5", "watch", "all", "", "all").map(x => x.symbol), ["4444", "2222"]);
  assert.deepEqual(visibleForecastRows(rows, "5", "watch", "all", "", "pending").map(x => x.symbol), ["2222"]);
  assert.deepEqual(visibleForecastRows(rows, "5", "watch", "validated", "", "all").map(x => x.symbol), ["4444"]);
});
test("区分・状態・銘柄検索を同時に適用し、元の一覧は変更しない", () => {
  const original = structuredClone(rows);
  assert.deepEqual(visibleForecastRows(rows, "5", "buy_candidate", "all", "　１１１１　", "all").map(x => x.symbol), ["1111"]);
  assert.deepEqual(visibleForecastRows(rows, "5", "buy_candidate", "all", "2222", "all"), []);
  assert.deepEqual(rows, original);
});
