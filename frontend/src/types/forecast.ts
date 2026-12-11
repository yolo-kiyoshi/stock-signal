import type { AnalysisResponse, InstrumentListItem } from "./api";

export type ForecastAction = "buy_candidate" | "watch" | "avoid_new_buy";
export type ForecastHorizon = "3" | "5";
export type ForecastDecision = {
  action: ForecastAction;
  evaluated: boolean;
  horizon_days: number;
  policy_version: string;
  pattern_name: string | null;
  hold_probability: number | null;
  risk_probability: number | null;
  evidence_count: number;
  sort_score: number | null;
  status: string;
  reason: string;
};

export type ForecastRow = InstrumentListItem & {
  decisions: Record<ForecastHorizon, ForecastDecision>;
  latest_date: string;
  generated_at: string | null;
  stale: boolean;
  status: string;
  forecast: AnalysisResponse["pattern_forecast"];
};

export type ForecastDashboardResponse = {
  decision_counts: Record<ForecastHorizon, Record<ForecastAction, number>>;
  pending_counts: Record<ForecastHorizon, number>;
  decision_policy: { version: string; buy_hold_min: number; buy_risk_max: number; avoid_risk_min: number };
  items: ForecastRow[];
  counts: Record<string, number>;
  total: number;
};

export type ForecastStudyResponse = {
  stale: boolean;
  report: null | {
    signal_target?: string;
    decision_policy_version?: string;
    symbol: string;
    provider: string;
    as_of_date: string;
    cost_bps: number;
    note: string;
    groups: Array<{
      pattern: string;
      horizon_days: number;
      setup_count: number;
      forecast_count: number;
      alert_count: number;
      false_positive_rate: number | null;
      mean_lead_days: number | null;
      breakout_brier: number | null;
      strategies: Record<string, {
        trade_count: number;
        mean_net_return_percent: number | null;
        worst_adverse_percent: number | null;
      }>;
    }>;
  };
};
