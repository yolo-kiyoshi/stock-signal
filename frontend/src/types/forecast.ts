import type { AnalysisResponse, InstrumentListItem } from "./api";

export type ForecastAction = "buy_candidate" | "watch" | "avoid_new_buy";
export type ForecastHorizon = "3" | "5";
export type Grade = "S" | "A" | "B" | "C" | "D" | "E" | "F" | "N";
export type Opportunity = {
  grade: Grade; strategy: string; rating: string; reason: string; next_step: string;
  price: number | null; trigger: number | null; stop: number | null; target: number | null;
  rr: number | null; loss: number | null; growth: boolean;
  history: { date: string; grade: Grade | null }[];
};
export type GradeStats = { n: number; wins: number; net: number; worst: number; tracked: number; promoted: number };
export type ForecastDecision = {
  view?: Opportunity;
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
  value?: import("@/components/value-panel").ValueProfile|null;
  decisions: Record<ForecastHorizon, ForecastDecision>;
  latest_date: string;
  generated_at: string | null;
  stale: boolean;
  status: string;
  forecast: AnalysisResponse["pattern_forecast"];
};

export type ForecastDashboardResponse = {
  value_forward?: import("@/components/value-study").ForwardReport;
  value_study?: import("@/components/value-study").ValueReport|null;
  performance?: Record<string, Record<ForecastHorizon, Partial<Record<Grade, GradeStats>>>>;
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
      grades?: Record<string, { count: number; win_rate: number; mean: number; worst: number }>;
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
