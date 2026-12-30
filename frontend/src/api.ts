export type DatasetName = "warmup" | "stress";

export interface PolicyMetrics {
  policy: string;
  stockout_freq_pct: number;
  unmet_demand_qty: number;
  service_level_pct: number;
  holding_cost_inr: number;
  procurement_cost_inr: number;
  transfer_cost_inr: number;
  expiry_waste_qty: number;
  expiry_waste_cost_inr: number;
  ending_unexpired_qty: number;
  salvage_credit_inr: number;
  in_transit_qty: number;
  in_transit_credit_inr: number;
  stockout_penalty_cost_inr: number;
  total_cost_no_salvage_inr: number;
  total_cost_with_salvage_inr: number;
  total_cost_with_salvage_and_intransit_inr: number;
}

export interface SensitivityRow {
  penalty_mult: number;
  policy: string;
  total_cost_no_salvage_inr: number;
  salvage_credit_inr: number;
  total_cost_with_salvage_inr: number;
  in_transit_credit_inr: number;
  total_cost_with_salvage_and_intransit_inr: number;
}

export interface OverdueSensitivityEntry {
  range_days: [number, number];
  mean_stockout_prob: number;
  mean_expected_shortage: number;
  risk_class_counts: Record<string, number>;
}

export interface LimitationItem {
  title: string;
  detail: string;
}

export interface OverviewResponse {
  dataset: DatasetName;
  dataset_label: string;
  default_policy: string;
  banner: {
    is_synthetic: boolean;
    is_historical_backtest: boolean;
    backtest_window: string;
    realized_weather_note: string;
    recipe_note: string;
    execution_note: string;
  };
  optimization: {
    dataset: string;
    fix_note: string;
    primary_realized: PolicyMetrics[];
    secondary_mc: PolicyMetrics[];
    sensitivity: SensitivityRow[];
    rankings_with_salvage_and_intransit: Record<string, string[]>;
    ranking_changed_with_both: boolean;
  };
  unmitigated_risk: {
    meta: {
      stage: string;
      n_sims: number;
      seed: number;
      risk_class_counts: Record<string, number>;
      mean_stockout_prob: number;
      mean_expected_shortage: number;
    };
    eval: {
      observed_stockout_rate: number;
      mean_mc_predicted_prob: number;
      bias_pred_minus_obs: number;
      brier_all: number;
      easy_count: number;
      brier_easy: number | null;
      uncertain_count: number;
      brier_uncertain: number | null;
    };
    overdue_sensitivity: Record<string, OverdueSensitivityEntry>;
  };
  triage_warmup_summary: TriageSummary;
  limitations: LimitationItem[];
}

export interface RiskRow {
  origin: string;
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  opening_usable_qty: number;
  expected_7d_demand: number;
  stockout_prob_horizon: number;
  earliest_likely_stockout_date: string | null;
  expected_shortage_qty: number;
  shortage_p90_qty: number;
  expected_expiry_wastage: number;
  expected_days_of_cover: number;
  risk_class: string;
}

export interface RiskResponse {
  dataset: DatasetName;
  source_file: string;
  risk_type: string;
  total: number;
  limit: number;
  offset: number;
  class_counts_all: Record<string, number>;
  overdue_sensitivity: Record<string, OverdueSensitivityEntry>;
  facets: { origins: string[]; outlets: string[]; risk_classes: string[] };
  rows: RiskRow[];
}

export interface TriageSummary {
  dataset: string;
  total_critical_high_items: number;
  covered_by_baseline_day0: number;
  unrecommended_critical_high: number;
  totals: Record<string, number>;
  by_origin: Record<string, Record<string, number>>;
  raw_flag_overlaps: Record<string, number>;
}

export interface EscalationRow {
  origin: string;
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  risk_class: string;
  stockout_prob_horizon: number;
  expected_shortage_qty: number;
  expected_shortage_before_arrival: number;
  earliest_likely_stockout_date: string | null;
  min_supplier_lead_days: number;
  overdue_po_count: number;
  later_order_triggered: number;
  later_order_trigger_date: string | null;
  later_order_arrival_date: string | null;
  triage_category: string;
  escalate: number;
  escalation_rank: number | null;
  review_reason: string;
  human_review_required: number;
  recommended_qty_invented: string;
}

export interface EscalationsResponse {
  dataset_scope: string;
  note: string;
  summary: TriageSummary;
  facets: { origins: string[]; outlets: string[] };
  category: string;
  total: number;
  rows: EscalationRow[];
}

export interface RecommendationRow {
  id: string;
  origin: string;
  variant: string;
  type: string;
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  quantity: number;
  unit: string;
  counterparty_id: string;
  arrival_date: string | null;
  cost_inr: number;
  expected_benefit_inr: number;
  expected_stockout_prob_before: number;
  expected_stockout_prob_after: number;
  constraints_applied: string;
  numeric_justification: string;
  status: string;
  conflict_approved_by: string | null;
}

export interface RecommendationsResponse {
  dataset_scope: string;
  policy: string;
  policy_label: string;
  dataset_version: string;
  scope_note: string;
  auth_warning: string;
  disclaimer: string;
  status_counts_all: Record<string, number>;
  facets: { origins: string[]; outlets: string[]; types: string[]; statuses: string[] };
  total: number;
  limit: number;
  offset: number;
  rows: RecommendationRow[];
}

export interface AuditEntry {
  audit_id: number;
  rec_id: string;
  policy_source: string;
  action: string;
  actor: string;
  actor_type: string;
  timestamp_utc: string;
  previous_status: string;
  new_status: string;
  reason: string;
}

export interface AssistantResponse {
  answer: string;
  citations: string[];
  tool_calls: string[];
  refused: boolean;
  injection_blocked: boolean;
  escalation_required: boolean;
  mode: string;
  dataset_version: string;
}

export type UserRole = "owner" | "network_manager" | "manager" | "staff";

export interface AuthUser {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  outlets: string[];
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let unauthorizedHandler: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null) {
  unauthorizedHandler = fn;
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { credentials: "include", ...init });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      if (errBody?.detail) detail = String(errBody.detail);
    } catch {
      // keep status text
    }
    if (res.status === 401 && unauthorizedHandler && !url.startsWith("/api/auth/")) {
      unauthorizedHandler();
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export function getAuthMe(): Promise<{ user: AuthUser }> {
  return fetchJson("/api/auth/me");
}

export function loginUser(username: string, password: string): Promise<{ user: AuthUser; expires_at_utc: string }> {
  return fetchJson("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
}

export function logoutUser(): Promise<{ status: string }> {
  return fetchJson("/api/auth/logout", { method: "POST" });
}

export function getOverview(dataset: DatasetName): Promise<OverviewResponse> {
  return fetchJson(`/api/overview?dataset=${encodeURIComponent(dataset)}`);
}

export function getRisk(params: Record<string, string | number>): Promise<RiskResponse> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== "" && v !== undefined && v !== null) qs.set(k, String(v));
  }
  return fetchJson(`/api/risk?${qs.toString()}`);
}

export function getEscalations(params: Record<string, string>): Promise<EscalationsResponse> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== "") qs.set(k, v);
  }
  return fetchJson(`/api/escalations?${qs.toString()}`);
}

export function getRecommendations(params: Record<string, string | number>): Promise<RecommendationsResponse> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== "" && v !== undefined && v !== null) qs.set(k, String(v));
  }
  return fetchJson(`/api/recommendations?${qs.toString()}`);
}

export function submitDecision(
  recId: string,
  action: "approve" | "reject",
  reason: string
): Promise<AuditEntry> {
  return fetchJson(`/api/recommendations/${encodeURIComponent(recId)}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
  });
}

export function getAuditLog(): Promise<{ auth_warning: string; count: number; rows: AuditEntry[] }> {
  return fetchJson("/api/audit-log");
}

export interface LiveDishRow {
  menu_item_id: string;
  menu_item_name: string;
  category: string;
  regular_price: number;
  p10: number;
  p50: number;
  p90: number;
  revenue_p10_inr: number;
  revenue_p50_inr: number;
  revenue_p90_inr: number;
}

export interface LiveDayPoint {
  date: string;
  horizon_from_today: number;
  weather_condition: string;
  temperature_c: number;
  rainfall_mm: number;
  units_p10: number;
  units_p50: number;
  units_p90: number;
  revenue_p10_inr: number;
  revenue_p50_inr: number;
  revenue_p90_inr: number;
}

export interface StaleDataInfo {
  is_stale: boolean;
  max_sales_date: string;
  forecast_date: string;
  system_today: string;
  expected_yesterday: string;
  stale_message: string;
}

export interface CafeLiveResponse {
  outlet_id: string;
  mode: "synthetic" | "uploaded";
  uploaded_forecast_available: boolean;
  outlets: { outlet_id: string; outlet_name: string }[];
  meta: {
    today: string;
    yesterday: string;
    max_sales_date: string;
    is_stale: boolean;
    stale_message: string;
    system_today?: string;
    expected_yesterday?: string;
    source: { mode: string; data_source: string; is_synthetic: boolean; extra_rows: number };
    weather: { weather_source: string; is_live_weather: boolean; location: string; api_provider?: string; note?: string };
    optional_calendar_loaded: boolean;
    notes: string[];
  };
  today_totals: {
    units_p10: number;
    units_p50: number;
    units_p90: number;
    revenue_p10_inr: number;
    revenue_p50_inr: number;
    revenue_p90_inr: number;
    range_note: string;
  };
  today_dishes: LiveDishRow[];
  seven_day_series: LiveDayPoint[];
  prep_list: {
    note: string;
    top_dishes: LiveDishRow[];
    ingredients: { ingredient_id: string; ingredient_name: string; unit: string; need_p50: number; need_p90: number }[];
  };
  ingredient_shortages: {
    stock_available: boolean;
    message?: string;
    source_file?: string;
    short_count: number;
    rows: { ingredient_id: string; ingredient_name: string; unit: string; need_p50: number; stock_qty: number; gap_qty: number; earliest_expiry: string | null; is_short: boolean }[];
  };
  backtest_2026: {
    disclaimer: string;
    n_origins: number;
    first_origin: string;
    last_origin: string;
    mean_actual_units: number;
    lightgbm_p50: { MAE: number; WAPE_pct: number; bias_pred_minus_act: number; p10_p90_coverage_pct: number };
    same_weekday_last_week_lag7: { MAE: number; WAPE_pct: number; bias_pred_minus_act: number };
    winner_by_wape: string;
    calibrated_on_model?: string;
    active_model_version?: string | null;
    calibration_note?: string;
  } | null;
}

export function getCafeLive(outletId: string, mode: "synthetic" | "uploaded" = "synthetic"): Promise<CafeLiveResponse> {
  return fetchJson(`/api/cafe/live?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`);
}

export interface ExpiryOfferRow {
  offer_id: string;
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  expiry_date: string;
  days_left: number;
  batch_id?: number | null;
  batch_label?: string;
  batch_qty?: number;
  leftover_qty: number;
  action_type: "offer" | "use_first" | "review";
  dish_id: string;
  dish_name: string;
  discount_pct: number;
  normal_plates_before_expiry: number;
  extra_plates_needed: number;
  remaining_leftover_qty: number;
  leftover_cleared_pct: number;
  breakeven_uplift_pct: number | null;
  low_clearance_warning: boolean;
  estimated_rupees_saved_inr: number;
  other_ing_cost_per_plate_inr: number;
  discounted_price_inr: number;
  arithmetic_breakdown: string;
  uplift_assumption_note: string;
  reason: string;
  status: "proposed" | "approved" | "rejected";
  decided_by: string | null;
  decided_reason: string | null;
  decided_at_utc: string | null;
}

export interface ExpiryOffersResponse {
  stock_available: boolean;
  message?: string;
  today?: string;
  discount_policy_pct: number;
  uplift_assumption_pct: number;
  setup_cost_inr: number;
  expired_excluded_count: number;
  expired_excluded: { ingredient_id: string; ingredient_name: string; available_qty: number; unit: string; expiry_date: string; days_overdue: number }[];
  offer_count?: number;
  offers: ExpiryOfferRow[];
  auth_warning?: string;
}

export interface StockBatchRow {
  batch_id: number;
  batch_label: string;
  batch_code: string | null;
  outlet_id: string;
  ingredient_id: string;
  unit: string;
  opening_qty: number;
  remaining_qty: number;
  received_date: string;
  expiry_date: string;
  days_left: number;
  status: "ok" | "use_first" | "expired";
  note: string;
}

export interface LedgerBalanceRow {
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  estimated_stock_qty: number;
  expired_qty_excluded: number;
  earliest_expiry_date: string | null;
  on_order_qty: number;
  inventory_position_qty: number;
  last_physical_count_date: string | null;
  last_physical_variance_qty: number | null;
  batch_count?: number;
  active_batch_count?: number;
  status?: "ok" | "use_first" | "expired" | "empty";
  batches?: StockBatchRow[];
  label: string;
}

export interface LedgerReconciliation {
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  as_of_date: string;
  opening_qty: number;
  opening_expired_qty: number;
  delivery_qty: number;
  sales_depletion_qty: number;
  sales_depletion_by_date: { date: string; qty: number; note: string }[];
  waste_qty: number;
  physical_adjustment_qty: number;
  expired_qty_excluded: number;
  estimated_stock_qty: number;
  identity_check_diff: number;
  formula_text: string;
}

export interface SmtpStatus {
  smtp_configured: boolean;
  mode: "smtp_test_mode" | "dry_run_preview";
  missing_env_vars: string[];
  test_recipient: string | null;
  notice: string;
}

export interface AgentTraceStep {
  step: number;
  tool: string;
  status: "ok" | "fallback";
  summary: string;
  writer_mode?: string;
  grounding_passed?: boolean;
}

export interface SupplierEmailDraft {
  draft_id: string;
  po_id: string;
  outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  supplier_id: string;
  supplier_name: string;
  quantity: number;
  unit: string;
  unit_price: number;
  total_cost: number;
  expected_arrival_date: string;
  to_email: string;
  subject: string;
  body: string;
  status: "draft" | "approved" | "rejected" | "sent" | "received";
  send_mode: string;
  send_count: number;
  decided_by: string | null;
  decided_reason: string | null;
  sent_at_utc: string | null;
  agent_trace?: AgentTraceStep[] | null;
  last_preview: { from: string; to: string; subject: string; body: string; real_supplier_emailed: boolean; supplier_replies_notice: string } | null;
}

export interface EmailAuditRow {
  audit_id: number;
  draft_id: string;
  po_id: string;
  action: string;
  actor: string;
  actor_type: string;
  reason: string;
  timestamp_utc: string;
}

export interface LedgerResponse {
  outlet_id: string;
  stock_label: string;
  has_stock_data: boolean;
  balances: LedgerBalanceRow[];
  batches: { batch_id: number; ingredient_id: string; unit: string; opening_qty: number; available_qty: number; received_date: string; expiry_date: string; is_demo: number; note: string }[];
  events: { event_id: number; event_type: string; event_date: string; ingredient_id: string; qty_delta: number; unit: string; variance_qty: number | null; actor: string; note: string; timestamp_utc: string }[];
  applied_sales_depletions: { sale_date: string; outlet_id: string; sales_rows: number; total_depleted_qty: number; applied_at_utc: string }[];
  po_pipeline: { po_id: string; ingredient_id: string; supplier_id: string; quantity: number; unit: string; total_cost: number; expected_arrival_date: string; status: string }[];
  worked_example_reconciliation: LedgerReconciliation | null;
  smtp_status: SmtpStatus;
  supplier_replies_notice: string;
  email_drafts: SupplierEmailDraft[];
  email_audit_log: EmailAuditRow[];
}

export interface ShortageActionRow {
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  estimated_stock_qty: number;
  on_order_qty: number;
  inventory_position_qty: number;
  days_of_cover: number;
  lead_time_days_mean: number;
  reorder_point_s: number;
  order_up_to_S: number;
  shortage_before_arrival: number;
  risk_class: string;
  suggested_order_qty: number;
  supplier_id: string;
  supplier_name: string;
  unit_price_inr: number;
  estimated_po_cost_inr: number;
  expected_arrival_date: string;
}

export interface CafeActionsResponse {
  ledger_initialized: boolean;
  message?: string;
  today?: string;
  stock_label?: string;
  ordering_rule?: string;
  actions_to_order: ShortageActionRow[];
  items: ShortageActionRow[];
  stale_data?: StaleDataInfo;
}

export function getLedger(outletId: string, reconcileIngredientId = "ING017"): Promise<LedgerResponse> {
  return fetchJson(`/api/ledger?outlet_id=${encodeURIComponent(outletId)}&reconcile_ingredient_id=${encodeURIComponent(reconcileIngredientId)}`);
}

export function createEmailDraft(payload: Record<string, unknown>): Promise<SupplierEmailDraft> {
  return fetchJson("/api/emails/draft", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function createEmailDraftAgent(payload: Record<string, unknown>): Promise<SupplierEmailDraft> {
  return fetchJson("/api/emails/draft-agent", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function checkSmtpConfig(): Promise<{ ok: boolean; message: string; smtp_status: SmtpStatus }> {
  return fetchJson("/api/emails/test-smtp-check", {
    method: "POST",
  });
}

export function editEmailDraft(draftId: string, payload: { subject: string; body: string; reason?: string }): Promise<SupplierEmailDraft> {
  return fetchJson(`/api/emails/${encodeURIComponent(draftId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function updateEmailDraftQuantity(
  draftId: string,
  payload: { quantity: number; reason?: string }
): Promise<SupplierEmailDraft> {
  return fetchJson(`/api/emails/${encodeURIComponent(draftId)}/quantity`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function decideEmailDraft(draftId: string, action: "approve" | "reject", reason: string): Promise<SupplierEmailDraft> {
  return fetchJson(`/api/emails/${encodeURIComponent(draftId)}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
  });
}

export function sendEmailDraft(
  draftId: string,
  reason = "Manager preview / test send",
  toEmail?: string
): Promise<Record<string, unknown>> {
  const payload: Record<string, unknown> = { reason };
  if (toEmail && toEmail.trim()) {
    payload.to_email = toEmail.trim();
  }
  return fetchJson(`/api/emails/${encodeURIComponent(draftId)}/send`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function receiveEmailPo(
  draftId: string,
  payload: { delivery_date: string; expiry_date: string; received_qty?: number; reason?: string }
): Promise<Record<string, unknown>> {
  return fetchJson(`/api/emails/${encodeURIComponent(draftId)}/receive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface ManagerQaComparison {
  label: string;
  ref_plates: number | null;
  delta_plates: number | null;
  delta_pct: number | null;
}

export interface ManagerQaExplanation {
  outlet_id: string;
  menu_item_id: string | null;
  scope_label: string;
  today: string;
  mode: string;
  weather_day: { weather_condition: string; temperature_c: number; rainfall_mm: number };
  no_customer_data_note: string;
  expected_plates: { p10: number; p50: number; p90: number; raw_model_p50_sum: number; model_baseline_sum: number };
  comparisons: { yesterday_lag1: ManagerQaComparison; last_week_lag7: ManagerQaComparison; avg_28d: ManagerQaComparison };
  direction_vs_usual: string;
  headline: string;
  top_model_contributions: { feature: string; label: string; raw_value: string | number | null; contribution_plates: number; direction: "up" | "down" }[];
  max_additivity_error: number;
  causal_disclaimer: string;
}

export interface ManagerQaResponse {
  question: string;
  mode: string;
  asked_customers: boolean;
  answer: string;
  explanation: ManagerQaExplanation;
  citations: string[];
}

export function askManagerQa(question: string, outletId = "OUT01", mode: "synthetic" | "uploaded" = "synthetic"): Promise<ManagerQaResponse> {
  return fetchJson("/api/cafe/qa", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, outlet_id: outletId, mode }),
  });
}

export function seedDemoLedger(outletId = "OUT01"): Promise<Record<string, unknown>> {
  return fetchJson(`/api/ledger/seed-demo?outlet_id=${encodeURIComponent(outletId)}`, { method: "POST" });
}

export function postLedgerEvent(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  return fetchJson("/api/ledger/event", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function addLedgerBatch(payload: {
  outlet_id: string;
  ingredient_id: string;
  qty: number;
  expiry_date: string;
  batch_id?: string;
  note?: string;
}): Promise<Record<string, unknown>> {
  return fetchJson("/api/ledger/batches", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function updateLedgerBatchQty(
  batchId: number,
  payload: { new_qty: number; reason?: string }
): Promise<Record<string, unknown>> {
  return fetchJson(`/api/ledger/batches/${encodeURIComponent(batchId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function wasteLedgerBatch(
  batchId: number,
  payload: { qty: number; note?: string }
): Promise<Record<string, unknown>> {
  return fetchJson(`/api/ledger/batches/${encodeURIComponent(batchId)}/waste`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface MenuAvailability {
  status: "available" | "limited" | "unavailable" | "unknown";
  max_servings: number | null;
  limiting_ingredient: string | null;
  ingredient_count: number;
}

export type CustomerOfferLabel = "Today's Special" | "Limited Time" | "Reduce Food Waste";

export const CUSTOMER_OFFER_LABELS: CustomerOfferLabel[] = [
  "Today's Special",
  "Limited Time",
  "Reduce Food Waste",
];

export interface MenuActiveOffer {
  offer_id: string;
  customer_label: CustomerOfferLabel;
  limited_tag: boolean;
  discount_pct: number;
  original_price_inr: number;
  new_price_inr: number;
  valid_until: string;
  customer_message: string;
  reason_ingredient: string;
  days_left: number;
  leftover_qty: number;
  unit: string;
  leftover_cleared_pct: number;
  assumed_uplift_pct: number;
  estimated_net_benefit_inr: number;
  today_extra_plates_assumed: number;
  batch_label?: string;
  batch_qty?: number;
}

export interface MenuActiveOfferSummary {
  offer_id: string;
  dish_id: string;
  dish_name: string;
  customer_label: CustomerOfferLabel;
  discount_pct: number;
  original_price_inr: number;
  new_price_inr: number;
  valid_until: string;
  customer_message: string;
  availability_status: MenuAvailability["status"];
  reason_ingredient: string;
  batch_label?: string;
  batch_qty?: number;
  days_left: number;
  assumed_uplift_pct: number;
}

export interface MenuPendingOffer {
  offer_id: string;
  ingredient_name: string;
  days_left: number;
  discount_pct: number;
}

export interface MenuDish {
  menu_item_id: string;
  menu_item_name: string;
  category: string;
  dietary_type: string;
  meal_type: string;
  is_seasonal: boolean;
  regular_price_inr: number;
  availability: MenuAvailability;
  active_offer: MenuActiveOffer | null;
  pending_offer: MenuPendingOffer | null;
  forecast_today_p50: number;
  forecast_today_revenue_inr: number;
}

export interface MenuOfferComparison {
  has_approved_offers: boolean;
  approved_offer_count: number;
  uplift_assumption_pct: number;
  assumption_label: string;
  normal_units_p50: number;
  normal_revenue_p50_inr: number;
  with_offer_units_p50: number;
  with_offer_revenue_p50_inr: number;
  delta_units: number;
  delta_revenue_inr: number;
}

export interface CafeMenuResponse {
  outlet_id: string;
  outlet_name: string;
  today: string;
  forecast_date: string;
  stock_loaded: boolean;
  dish_count: number;
  category_count: number;
  availability_counts: { available: number; limited: number; unavailable: number; unknown: number };
  approved_offer_count: number;
  active_offers: MenuActiveOfferSummary[];
  categories: { category: string; dishes: MenuDish[] }[];
  offer_comparison: MenuOfferComparison;
  data_gaps: string[];
}

export interface CustomerMenuSpecial {
  menu_item_name: string;
  dietary_type: string;
  category: string;
  label: CustomerOfferLabel;
  discount_pct: number;
  original_price_inr: number;
  new_price_inr: number;
  valid_until: string;
  limited_tag: boolean;
  availability_status: MenuAvailability["status"];
}

export interface CustomerMenuDish {
  menu_item_name: string;
  dietary_type: string;
  is_seasonal: boolean;
  regular_price_inr: number;
  availability_status: MenuAvailability["status"];
  offer: {
    label: CustomerOfferLabel;
    discount_pct: number;
    original_price_inr: number;
    new_price_inr: number;
    valid_until: string;
    limited_tag: boolean;
  } | null;
}

export interface CustomerMenuResponse {
  outlet_name: string;
  today: string;
  specials: CustomerMenuSpecial[];
  categories: { category: string; dishes: CustomerMenuDish[] }[];
}

export function getCafeMenu(outletId: string, mode: "synthetic" | "uploaded" = "synthetic"): Promise<CafeMenuResponse> {
  return fetchJson(`/api/cafe/menu?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`);
}

export function getCustomerMenu(outletId: string, mode: "synthetic" | "uploaded" = "synthetic"): Promise<CustomerMenuResponse> {
  return fetchJson(`/api/customer/menu?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`);
}

export function updateOfferCustomerLabel(offerId: string, label: CustomerOfferLabel): Promise<Record<string, unknown>> {
  return fetchJson(`/api/cafe/expiry-offers/${encodeURIComponent(offerId)}/label`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label }),
  });
}

export function getCafeActions(outletId: string, mode: "synthetic" | "uploaded" = "synthetic"): Promise<CafeActionsResponse> {
  return fetchJson(`/api/cafe/actions?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`);
}

export function getExpiryOffers(outletId: string, mode: "synthetic" | "uploaded" = "synthetic"): Promise<ExpiryOffersResponse> {
  return fetchJson(`/api/cafe/expiry-offers?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`);
}

export function decideExpiryOffer(
  offerId: string,
  action: "approve" | "reject",
  reason: string
): Promise<Record<string, unknown>> {
  return fetchJson(`/api/cafe/expiry-offers/${encodeURIComponent(offerId)}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
  });
}

export function uploadCafeCsv(
  kind: "sales" | "stock" | "calendar",
  filename: string,
  csvText: string
): Promise<Record<string, unknown>> {
  return fetchJson(`/api/cafe/upload-${kind}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename, csv_text: csvText }),
  });
}

export function importStockCsvToLedger(filename: string, csvText: string): Promise<Record<string, unknown>> {
  return fetchJson("/api/ledger/import-csv", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename, csv_text: csvText }),
  });
}

export interface InsightsResponse {
  outlet_id: string;
  today: string;
  waste_summary: {
    total_waste_cost_inr: number;
    waste_event_count: number;
    expired_value_inr: number;
    expired_items: { ingredient_id: string; ingredient_name: string; expired_qty: number; unit: string; value_inr: number }[];
    top_wasted_ingredients: { ingredient_id: string; ingredient_name: string; unit: string; qty_wasted: number; unit_cost_inr: number; waste_cost_inr: number; event_count: number }[];
  };
  margin_summary: {
    dish_count: number;
    avg_food_cost_pct: number;
    high_food_cost_count: number;
    dishes: { menu_item_id: string; menu_item_name: string; category: string; regular_price_inr: number; recipe_cost_inr: number; gross_margin_inr: number; food_cost_pct: number; is_high_food_cost: boolean }[];
  };
  disclaimer: string;
}

export function getCafeInsights(outletId: string, mode: "synthetic" | "uploaded" = "synthetic"): Promise<InsightsResponse> {
  return fetchJson(`/api/cafe/insights?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`);
}

// ---------------------------------------------------------------------------
// Customer Menu Ordering, Live Manager Notifications & GST Billing (Phase 5)
// ---------------------------------------------------------------------------

export type CustomerOrderStatus =
  | "placed"
  | "preparing"
  | "ready"
  | "served"
  | "billed"
  | "cancelled";

export type PaymentMethod = "cash" | "upi" | "card";

export interface CustomerOrderPublicItem {
  menu_item_name: string;
  qty: number;
  unit_regular_price_inr: number;
  unit_final_price_inr: number;
  offer_label: string | null;
  line_total_inr: number;
}

export interface CustomerOrderBilling {
  subtotal_inr: number;
  discount_inr: number;
  tax_rate_pct: number;
  cgst_inr: number;
  sgst_inr: number;
  grand_total_inr: number;
  invoice_number: string | null;
  payment_method: PaymentMethod | null;
  payment_status: "unpaid" | "paid";
  paid_at_utc: string | null;
  payment_note: string;
}

export interface CustomerOrderPublicView {
  order_id: string;
  order_number: string;
  order_token?: string;
  outlet_name: string;
  table_label: string;
  customer_name: string;
  status: CustomerOrderStatus;
  created_at_utc: string;
  updated_at_utc: string;
  items: CustomerOrderPublicItem[];
  billing: CustomerOrderBilling;
}

export interface ManagerNotification {
  notif_id: number;
  outlet_id: string;
  kind: "item_selected" | "order_placed" | "order_cancelled" | "bill_paid";
  title: string;
  message: string;
  order_id: string | null;
  menu_item_name: string | null;
  is_read: boolean;
  read_by: string;
  created_at_utc: string;
}

export interface ManagerNotificationsResponse {
  outlet_id: string;
  unread_count: number;
  active_orders_count: number;
  notifications: ManagerNotification[];
}

export interface ManagerCustomerOrderItem {
  menu_item_id: string;
  menu_item_name: string;
  qty: number;
  unit_regular_price_inr: number;
  unit_final_price_inr: number;
  offer_id: string | null;
  offer_label: string | null;
  line_total_inr: number;
}

export interface ManagerCustomerOrderBill {
  invoice_number: string;
  payment_method: PaymentMethod;
  payment_status: "paid";
  amount_paid_inr: number;
  billed_by: string;
  paid_at_utc: string;
}

export interface ManagerCustomerOrder {
  order_id: string;
  order_number: string;
  outlet_id: string;
  outlet_name: string;
  table_label: string;
  customer_name: string;
  status: CustomerOrderStatus;
  subtotal_inr: number;
  discount_inr: number;
  tax_rate_pct: number;
  cgst_inr: number;
  sgst_inr: number;
  grand_total_inr: number;
  stock_depleted: number;
  stock_depleted_qty: number;
  handled_by: string;
  created_at_utc: string;
  updated_at_utc: string;
  items: ManagerCustomerOrderItem[];
  bill: ManagerCustomerOrderBill | null;
}

export interface ManagerCustomerOrdersResponse {
  outlet_id: string;
  orders: ManagerCustomerOrder[];
  counts: Record<"all" | CustomerOrderStatus, number>;
}

export function customerSelectItem(payload: {
  outlet_id: string;
  mode?: "synthetic" | "uploaded";
  session_id: string;
  table_label: string;
  menu_item_name: string;
  action: "selected" | "removed";
  qty: number;
}): Promise<{ ok: boolean; notified: boolean }> {
  return fetchJson("/api/customer/select-item", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function customerPlaceOrder(payload: {
  outlet_id: string;
  mode?: "synthetic" | "uploaded";
  table_label: string;
  customer_name?: string;
  idempotency_key?: string;
  items: { menu_item_name: string; qty: number }[];
}): Promise<CustomerOrderPublicView> {
  return fetchJson("/api/customer/orders", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function customerGetOrder(orderId: string, token: string): Promise<CustomerOrderPublicView> {
  return fetchJson(
    `/api/customer/orders/${encodeURIComponent(orderId)}?token=${encodeURIComponent(token)}`
  );
}

export function getCafeNotifications(
  outletId: string,
  unreadOnly = false
): Promise<ManagerNotificationsResponse> {
  return fetchJson(
    `/api/cafe/notifications?outlet_id=${encodeURIComponent(outletId)}&unread_only=${unreadOnly ? "true" : "false"}`
  );
}

export function markCafeNotificationsRead(
  outletId: string,
  notifId?: number
): Promise<{ ok: boolean; marked_read: number; unread_count: number }> {
  return fetchJson("/api/cafe/notifications/mark-read", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(notifId !== undefined ? { outlet_id: outletId, notif_id: notifId } : { outlet_id: outletId }),
  });
}

export function getCafeCustomerOrders(
  outletId: string,
  status: "all" | CustomerOrderStatus = "all"
): Promise<ManagerCustomerOrdersResponse> {
  return fetchJson(
    `/api/cafe/customer-orders?outlet_id=${encodeURIComponent(outletId)}&status=${encodeURIComponent(status)}`
  );
}

export function updateCafeCustomerOrderStatus(
  orderId: string,
  status: "preparing" | "ready" | "served" | "cancelled"
): Promise<ManagerCustomerOrder> {
  return fetchJson(`/api/cafe/customer-orders/${encodeURIComponent(orderId)}/status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
}

export function billCafeCustomerOrder(
  orderId: string,
  paymentMethod: PaymentMethod
): Promise<ManagerCustomerOrder> {
  return fetchJson(`/api/cafe/customer-orders/${encodeURIComponent(orderId)}/bill`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ payment_method: paymentMethod }),
  });
}

export interface QrTableCard {
  table_label: string;
  table_slug: string;
  url: string;
  svg: string;
}

export interface QrTablesResponse {
  outlet_id: string;
  outlet_name: string;
  base_url: string;
  is_localhost: boolean;
  base_url_source: string;
  localhost_warning: string | null;
  tables: QrTableCard[];
}

export interface RealDailySalesRow {
  sale_date: string;
  outlet_id: string;
  menu_item_id: string;
  menu_item_name: string;
  qty_sold: number;
  gross_revenue_inr: number;
  discount_inr: number;
  net_revenue_inr: number;
  order_count: number;
  data_source: string;
  is_synthetic: boolean;
}

export interface RealDailySalesResponse {
  outlet_id: string;
  data_source: string;
  is_synthetic: boolean;
  distinct_days_count: number;
  rows: RealDailySalesRow[];
  sparse_day_lag_warning: string;
}

export interface SalesProgressResponse {
  outlet_id: string;
  sale_date: string;
  timezone: string;
  data_source: string;
  is_synthetic: boolean;
  sold_units_so_far: number;
  sold_gross_revenue_inr: number;
  sold_discount_inr: number;
  sold_net_revenue_inr: number;
  real_order_count_today: number;
  open_orders_count: number;
  open_orders_units: number;
  forecast_units_p50: number;
  forecast_units_p10: number;
  forecast_units_p90: number;
  forecast_revenue_p50_inr: number;
  pct_of_full_day_units: number | null;
  pct_of_full_day_revenue: number | null;
  show_pace: boolean;
  assumed_pace_pct_by_now: number | null;
  expected_units_by_now_assumed: number | null;
  pace_note: string | null;
  curve_is_assumed: boolean;
  curve_hours: string;
  note: string;
}

export function getCafeQrTables(outletId: string): Promise<QrTablesResponse> {
  return fetchJson(`/api/cafe/qr-tables?outlet_id=${encodeURIComponent(outletId)}`);
}

export function getCafeRealSales(outletId: string, saleDate?: string): Promise<RealDailySalesResponse> {
  const qs = new URLSearchParams({ outlet_id: outletId });
  if (saleDate) qs.set("sale_date", saleDate);
  return fetchJson(`/api/cafe/real-sales?${qs.toString()}`);
}

export function syncCafeRealSales(): Promise<Record<string, unknown>> {
  return fetchJson("/api/cafe/real-sales/sync", { method: "POST" });
}

export function getCafeSalesProgress(
  outletId: string,
  mode: "synthetic" | "uploaded" = "synthetic"
): Promise<SalesProgressResponse> {
  return fetchJson(
    `/api/cafe/sales-progress?outlet_id=${encodeURIComponent(outletId)}&mode=${encodeURIComponent(mode)}`
  );
}

export interface ManagerAssistantStatus {
  provider: string;
  configured: boolean;
  model: string;
  model_source: string;
  mode_label: string;
  model_exists: boolean | null;
  model_status_message: string;
}

export interface ManagerAssistantChatResponse {
  answer: string;
  mode: string;
  provider: string;
  model: string;
  verifier_passed: boolean;
  fallback_used: boolean;
  fallback_reason: string | null;
  refused: boolean;
  truncated: boolean;
  tools_used: { tool: string; args: Record<string, unknown> }[];
  sources: string[];
  assumptions: string[];
  next_steps: { label: string; screen: string }[];
  disclaimer: string;
}

export function getManagerAssistantStatus(): Promise<ManagerAssistantStatus> {
  return fetchJson("/api/cafe/assistant/status");
}

export function postManagerAssistantChat(payload: {
  message: string;
  outlet_id: string;
  mode?: "synthetic" | "uploaded";
  history?: { role: "user" | "assistant"; content: string }[];
}): Promise<ManagerAssistantChatResponse> {
  return fetchJson("/api/cafe/assistant/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface TownKpiCard {
  key: string;
  label: string;
  value_inr?: number;
  value_count?: number;
  value_of?: number;
  sub_text: string;
  data_source: string;
  as_of_date: string;
  is_demo_or_synthetic: boolean;
  badge: string;
}

export interface TownOutletRow {
  outlet_id: string;
  outlet_name: string;
  has_stock_data: boolean;
  is_demo_stock: boolean;
  overall_status: "green" | "amber" | "red";
  expected_sales_today_inr: number;
  expected_plates_today: number;
  sold_so_far_today_inr: number;
  sold_units_today: number;
  real_order_count_today: number;
  pct_of_forecast_today: number;
  sales_status: "green" | "amber" | "red" | "neutral";
  sales_note: string;
  stock_value_inr: number;
  stock_status: "green" | "red";
  waste_7d_inr: number;
  waste_status: "green" | "amber" | "red" | "neutral";
  shortage_count: number;
  critical_shortage_count: number;
  shortage_status: "green" | "amber" | "red" | "neutral";
  near_expiry_value_inr: number;
  near_expiry_batch_count: number;
  expired_value_inr: number;
  expiry_status: "green" | "amber" | "red" | "neutral";
  sales_7d_series: { date: string; revenue_inr: number; plates: number }[];
  waste_7d_series: { date: string; waste_cost_inr: number }[];
}

export interface TownAlertRow {
  id: string;
  outlet_id: string;
  outlet_name: string;
  type: "shortage" | "near_expiry" | "expired" | "missing_data";
  severity: "red" | "amber";
  title: string;
  detail: string;
  impact_inr: number;
  target_screen: "orders" | "stock" | "today";
}

export interface TownIngredientCell {
  status: "shortage" | "near_expiry" | "surplus" | "ok" | "no_data";
  qty: number;
  days_of_cover: number | null;
  near_expiry_qty: number;
}

export interface TownIngredientRow {
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  has_shortage: boolean;
  has_surplus: boolean;
  has_near_expiry: boolean;
  is_imbalanced: boolean;
  outlets: Record<string, TownIngredientCell>;
}

export interface TownOverviewResponse {
  as_of_date: string;
  forecast_date: string;
  sales_history_window: string;
  mode: "synthetic" | "uploaded";
  read_only: boolean;
  any_demo_stock: boolean;
  disclaimer: string;
  status_rules: {
    sales_vs_forecast: string;
    stock_value: string;
    waste_7d: string;
    shortage_count: string;
    expiry_risk: string;
    overall: string;
  };
  kpis: TownKpiCard[];
  outlets: TownOutletRow[];
  priority_alerts: TownAlertRow[];
  ingredient_matrix: TownIngredientRow[];
  sources: Record<string, string>;
  stale_data?: StaleDataInfo;
  emergency_worth_it_overrides_count?: number;
  open_urgent_transfers_count?: number;
  open_transfer_requests_count?: number;
  in_transit_transfers_count?: number;
  open_transfers?: {
    transfer_id: string;
    from_outlet_id: string;
    to_outlet_id: string;
    ingredient_name: string;
    qty: number;
    unit: string;
    status: string;
    expected_arrival_date: string;
  }[];
}

export function getTownOverview(mode: "synthetic" | "uploaded" = "synthetic"): Promise<TownOverviewResponse> {
  return fetchJson(`/api/town/overview?mode=${encodeURIComponent(mode)}`);
}

export function postTownSeedDemo(): Promise<{ status: string; backup_path: string | null; opening_date: string; disclaimer: string }> {
  return fetchJson("/api/town/seed-demo", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirm: true }),
  });
}

export interface TransferBatchRow {
  source_batch_id: number;
  batch_code: string;
  expiry_date: string;
  days_left?: number;
  qty?: number;
  allocated_qty?: number;
  shipped_qty?: number;
  received_qty?: number;
  loss_qty?: number;
  expired_on_arrival_qty?: number;
  receiver_need_before_expiry?: number;
}

export interface TransferSuggestionRow {
  suggestion_id: string;
  trigger_type: "shortage" | "near_expiry";
  from_outlet_id: string;
  to_outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  storage_category: string;
  requires_cold_chain: boolean;
  suggested_qty: number;
  batches: TransferBatchRow[];
  donor_usable_qty: number;
  donor_daily_need: number;
  donor_min_keep_qty: number;
  donor_surplus_qty: number;
  donor_max_transferable_qty: number;
  est_stock_value_inr: number;
  est_transport_cost_inr: number;
  lead_time_days: number;
  expected_arrival_date: string;
  arithmetic: string;
  is_synthetic_assumption: boolean;
}

export interface TransferSuggestionsResponse {
  as_of_date: string;
  policy: Record<string, number>;
  assumptions_note: string;
  suggestions: TransferSuggestionRow[];
  rejected_candidates: { from_outlet_id: string; to_outlet_id: string; ingredient_name: string; batch_code?: string; expiry_date?: string; reason: string }[];
  skipped_open_transfers: { to_outlet_id: string; ingredient_id: string; ingredient_name: string; reason: string }[];
}

export interface TransferRecord {
  transfer_id: string;
  from_outlet_id: string;
  to_outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  requires_cold_chain: boolean;
  source_type: "suggestion" | "manual";
  requested_qty: number;
  approved_qty: number | null;
  shipped_qty: number;
  received_qty: number;
  loss_qty: number;
  expired_on_arrival_qty: number;
  status: "requested" | "approved" | "in_transit" | "received" | "rejected" | "cancelled";
  est_transport_cost_inr: number;
  lead_time_days: number;
  expected_arrival_date: string;
  requested_by: string;
  approved_by: string | null;
  dispatched_by: string | null;
  received_by: string | null;
  reason: string;
  batches: TransferBatchRow[];
  audit_log: { audit_id: number; from_status: string | null; to_status: string; actor: string; actor_role: string; qty: number | null; note: string; timestamp_utc: string }[];
  is_urgent?: boolean;
  urgency?: string;
  eta_label?: string;
  eta_note?: string;
  seconds_remaining?: number | null;
  is_overdue?: boolean;
  response_timeout_minutes?: number | null;
  response_deadline_utc?: string | null;
  escalation_count?: number;
  escalations?: {
    id: number;
    step_num: number;
    from_donor_id: string;
    next_donor_id: string | null;
    notified_owner: number;
    timeout_minutes: number;
    reason: string;
    created_at_utc: string;
  }[];
  worth_it_passed?: number | boolean | null;
  worth_it_override_reason?: string;
  worth_it_override_by?: string | null;
  real_shortage_qty?: number | null;
  margin_saved_inr?: number | null;
  net_benefit_inr?: number | null;
}

export interface RouteTravelTimeRow {
  from_outlet_id: string;
  to_outlet_id: string;
  distance_km: number;
  lead_time_days: number;
  cold_chain_allowed: boolean;
  fixed_cost_inr: number;
  cost_per_unit_inr: number;
  travel_minutes: number | null;
  eta_label: string;
  eta_note: string;
  updated_by: string;
  updated_at_utc: string;
}

export interface EmergencyWorthItDetail {
  requested_qty: number;
  gross_shortage_qty: number;
  on_order_po_qty: number;
  inbound_transfer_qty: number;
  real_shortage_qty: number;
  covered_shortage_qty: number;
  unit_gross_margin_inr: number;
  margin_saved_inr: number;
  transport_cost_inr: number;
  net_benefit_inr: number;
  worth_it_passed: boolean;
  is_synthetic_assumption: boolean;
  arithmetic: string;
}

export interface EmergencyDonorRow {
  rank: number;
  from_outlet_id: string;
  to_outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  requires_cold_chain: boolean;
  available_qty: number;
  donor_keep_qty: number;
  max_transferable_qty: number;
  suggested_qty: number;
  lead_time_days: number;
  distance_km: number;
  transport_cost_inr: number;
  eta_label: string;
  eta_is_minutes: boolean;
  travel_minutes: number | null;
  eta_note: string;
  worth_it: EmergencyWorthItDetail;
}

export interface EmergencyRankResponse {
  to_outlet_id: string;
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  requested_qty: number;
  gross_shortage_qty: number;
  on_order_po_qty: number;
  inbound_transfer_qty: number;
  real_shortage_qty: number;
  can_donate: boolean;
  message: string;
  ranked_donors: EmergencyDonorRow[];
  rejected_donors: { from_outlet_id: string; reason: string }[];
  assumptions_note: string;
}

export function getTransferTravelTimes(): Promise<{ routes: RouteTravelTimeRow[]; note: string }> {
  return fetchJson("/api/transfers/travel-times");
}

export function putTransferTravelTime(payload: {
  from_outlet_id: string;
  to_outlet_id: string;
  travel_minutes: number | null;
}): Promise<RouteTravelTimeRow> {
  return fetchJson("/api/transfers/travel-times", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function getEmergencyRank(params: {
  to_outlet_id: string;
  ingredient_id: string;
  requested_qty: number;
  gross_shortage_qty?: number;
  mode?: "synthetic" | "uploaded";
}): Promise<EmergencyRankResponse> {
  const q = new URLSearchParams({
    to_outlet_id: params.to_outlet_id,
    ingredient_id: params.ingredient_id,
    requested_qty: String(params.requested_qty),
    mode: params.mode ?? "synthetic",
  });
  if (params.gross_shortage_qty !== undefined) {
    q.set("gross_shortage_qty", String(params.gross_shortage_qty));
  }
  return fetchJson(`/api/transfers/emergency/rank?${q.toString()}`);
}

export function postEmergencyRequest(payload: {
  to_outlet_id: string;
  ingredient_id: string;
  requested_qty: number;
  from_outlet_id?: string;
  gross_shortage_qty?: number;
  timeout_minutes?: number;
  override_reason?: string;
  reason?: string;
  mode?: "synthetic" | "uploaded";
}): Promise<TransferRecord> {
  return fetchJson("/api/transfers/emergency/request", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface TransferBenefitLayout {
  layout_key: string;
  layout_label: string;
  transfers_planned: number;
  transport_cost_inr: number;
  without_transfers: { waste_qty: number; waste_inr: number; stockout_qty: number; stockout_inr: number; stockout_events: number };
  with_transfers: { waste_qty: number; waste_inr: number; stockout_qty: number; stockout_inr: number; stockout_events: number };
  waste_saved_inr: number;
  stockout_saved_inr: number;
  gross_savings_inr: number;
  net_benefit_inr: number;
  transport_cost_outweighs_savings: boolean;
  verdict: string;
  per_outlet: {
    outlet_id: string;
    no_transfer_waste_inr: number;
    with_transfer_waste_inr: number;
    no_transfer_stockout_inr: number;
    with_transfer_stockout_inr: number;
    no_transfer_stockout_events: number;
    with_transfer_stockout_events: number;
  }[];
}

export interface TransferBenefitResponse {
  as_of_date: string;
  horizon_days: number;
  is_synthetic: boolean;
  disclaimer: string;
  layouts: TransferBenefitLayout[];
}

export interface TransfersMetaResponse {
  routes: { from_outlet_id: string; to_outlet_id: string; distance_km: number; cost_per_unit: number; fixed_cost: number; lead_time_days: number; cold_chain_allowed: boolean; is_synthetic: boolean }[];
  ingredients: { ingredient_id: string; ingredient_name: string; unit: string; storage_category: string; requires_cold_chain: boolean; unit_cost_inr: number }[];
  assumptions_note: string;
}

export function getTransfersMeta(): Promise<TransfersMetaResponse> {
  return fetchJson("/api/transfers/meta");
}
export function getTransferSuggestions(
  mode: "synthetic" | "uploaded" = "synthetic",
  outletId?: string
): Promise<TransferSuggestionsResponse> {
  const q = new URLSearchParams({ mode });
  if (outletId) q.set("outlet_id", outletId);
  return fetchJson(`/api/transfers/suggestions?${q.toString()}`);
}
export function getTransfersList(status = "all", outletId?: string): Promise<{ transfers: TransferRecord[] }> {
  const q = new URLSearchParams({ status });
  if (outletId) q.set("outlet_id", outletId);
  return fetchJson(`/api/transfers?${q.toString()}`);
}
export interface MonteCarloSummary {
  mean: number;
  median: number;
  p10: number;
  p90: number;
}

export interface TransferMonteCarloResponse {
  is_synthetic: boolean;
  seed: number;
  n_draws: number;
  horizon_days: number;
  as_of_date: string;
  residual_source: string;
  residual_vector_count: number;
  residual_mean_bias_plates: number;
  opening_stock_policy: string;
  avg_transfers_per_draw: number;
  share_of_draws_helped: number;
  share_of_draws_helped_pct: number;
  valuation_note: string;
  waste_explanation: string;
  metrics: {
    stockouts_avoided_units: MonteCarloSummary;
    stockouts_avoided_gross_margin_inr: MonteCarloSummary;
    stockouts_avoided_revenue_inr: MonteCarloSummary;
    waste_saved_inr: MonteCarloSummary;
    transport_cost_inr: MonteCarloSummary;
    net_benefit_inr: MonteCarloSummary;
  };
  disclaimer: string;
}

export function getTransferMonteCarlo(nDraws = 200, seed = 42): Promise<TransferMonteCarloResponse> {
  return fetchJson(`/api/transfers/monte-carlo?n_draws=${encodeURIComponent(nDraws)}&seed=${encodeURIComponent(seed)}`);
}

export function getTransferBenefitSim(): Promise<TransferBenefitResponse> {
  return fetchJson("/api/transfers/benefit-simulation");
}
export function postTransferRequest(payload: {
  from_outlet_id: string;
  to_outlet_id: string;
  ingredient_id: string;
  requested_qty: number;
  source_type?: "suggestion" | "manual";
  reason?: string;
  preferred_batches?: { source_batch_id: number; qty: number }[];
}): Promise<TransferRecord> {
  return fetchJson("/api/transfers/request", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
}
export function postTransferApprove(id: string, approved_qty?: number, reason = ""): Promise<TransferRecord> {
  return fetchJson(`/api/transfers/${encodeURIComponent(id)}/approve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approved_qty: approved_qty ?? null, reason }) });
}
export function postTransferReject(id: string, reason = ""): Promise<TransferRecord> {
  return fetchJson(`/api/transfers/${encodeURIComponent(id)}/reject`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason }) });
}
export function postTransferCancel(id: string, reason = ""): Promise<TransferRecord> {
  return fetchJson(`/api/transfers/${encodeURIComponent(id)}/cancel`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason }) });
}
export function postTransferDispatch(id: string, reason = ""): Promise<TransferRecord> {
  return fetchJson(`/api/transfers/${encodeURIComponent(id)}/dispatch`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason }) });
}
export function postTransferReceive(id: string, receipts: { source_batch_id: number; received_qty: number }[], note = ""): Promise<TransferRecord> {
  return fetchJson(`/api/transfers/${encodeURIComponent(id)}/receive`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ receipts, note }) });
}

export interface LifecycleStatusResponse {
  active_pointer: { active_version: string | null; previous_version: string | null; reason?: string; updated_at_utc?: string | null };
  active_manifest: { version_id: string; window_type: string; train_start: string; train_end: string; val_end: string; val_metrics?: { wape_pct: number; coverage_pct: number; bias_plates: number } } | null;
  versions_count: number;
  time_index_winner: string | null;
  rolling_origin_summary: { frozen: number; expanding: number; rolling365: number } | null;
  drift: {
    as_of_date: string;
    window_days: number;
    data_source?: string;
    model_evaluated?: string;
    thresholds: { alert_wape_pct: number; alert_abs_bias_plates: number; alert_min_coverage_pct: number; fallback_consecutive_days: number };
    latest: { rolling_wape_pct: number; rolling_lag7_wape_pct: number; rolling_bias_plates: number; rolling_coverage_pct: number; consecutive_days_worse_than_lag7: number };
    alert_active: boolean;
    alert_reasons: string[];
    fallback_to_baseline: boolean;
    recommended_model: string;
  } | null;
  auto_promote_enabled?: boolean;
  last_monthly_run?: {
    run_id: string;
    timestamp_utc: string;
    as_of_date?: string;
    status: string;
    skip_reason?: string;
    evidence_label?: string;
    is_demo_synthetic?: boolean;
    champion_version?: string;
    challenger_version?: string;
    winner_candidate?: string;
    champion_scores?: { wape_pct: number; coverage_pct?: number };
    challenger_scores?: Record<string, { wape_pct: number; coverage_pct?: number }>;
    pending_owner_approval?: boolean;
    next_run_date?: string;
    gate_decision?: { promote: boolean; wape_improvement_pp: number; reasons: string[] };
  } | null;
  pending_proposal?: {
    version_id: string;
    winner_candidate: string;
    evidence_label: string;
    is_demo_synthetic: boolean;
    champion_scores?: { wape_pct: number; coverage_pct?: number };
    challenger_scores?: Record<string, { wape_pct: number; coverage_pct?: number }>;
    gate_decision?: { promote: boolean; wape_improvement_pp: number; reasons: string[] };
  } | null;
  next_run_date?: string;
  rollback_command?: string;
  note: string;
}

export function getLifecycleStatus(): Promise<LifecycleStatusResponse> {
  return fetchJson("/api/lifecycle/status");
}

export function postMonthlyRetrainRun(payload: {
  confirm: boolean;
  demo_synthetic?: boolean;
  include_xgboost?: boolean;
  force?: boolean;
}): Promise<Record<string, unknown>> {
  return fetchJson("/api/lifecycle/monthly-retrain/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function postLifecyclePromote(payload: {
  version_id: string;
  confirm: boolean;
  reason?: string;
}): Promise<Record<string, unknown>> {
  return fetchJson("/api/lifecycle/promote", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface IntradayHourlyPoint {
  hour: number;
  label: string;
  share: number;
  completed: boolean;
  actual_units: number | null;
  expected_units: number;
  band_low_units: number;
  band_high_units: number;
  cum_actual_units: number | null;
  cum_expected_units: number;
  cum_band_low_units: number;
  cum_band_high_units: number;
  cum_miss_pct: number | null;
  off_track_direction: "above" | "below" | null;
  outlier_triggered_here: boolean;
}

export interface IntradayPrepRow {
  menu_item_id: string;
  menu_item_name: string;
  morning_remaining_plates: number;
  revised_remaining_plates: number;
  delta_plates: number;
  dish_multiplier: number;
}

export interface IntradayShortageRow {
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  usable_stock_qty: number;
  morning_remaining_need: number;
  revised_remaining_need: number;
  shortfall_qty: number;
  estimated_runout_hour: string | null;
  primary_supplier_id: string;
  lead_time_days: number;
  cannot_arrive_before_runout: boolean;
  status?: string;
  action?: string;
  note?: string;
}

export interface IntradayAnomalyLogRow {
  id: number;
  outlet_id: string;
  sale_date: string;
  direction: "above" | "below";
  evaluated_through_hour: number;
  completed_hours: number;
  actual_so_far: number;
  expected_so_far: number;
  miss_pct: number;
  old_forecast_p50: number;
  new_forecast_p50: number;
  multiplier: number;
  data_source: string;
  is_demo: number;
  reason_tag: "event" | "weather" | "promo" | "other" | null;
  reason_note: string;
  logged_by: string;
}

export interface NoonScenarioShortage {
  ingredient_id: string;
  ingredient_name: string;
  unit: string;
  usable_stock_qty: number;
  remaining_need: number;
  shortfall_qty: number;
  estimated_runout_hour: string | null;
  primary_supplier_id: string;
  lead_time_days: number;
  can_arrive_today: boolean;
  same_day_note: string | null;
}

export interface NoonScenarioPrepRow {
  menu_item_id: string;
  menu_item_name: string;
  remaining_plates: number;
  delta_vs_morning?: number;
  dish_multiplier?: number;
}

export interface NoonScenarioCard {
  label: string;
  badge: string;
  is_assumption: boolean;
  assumption_note?: string;
  multiplier: number;
  remaining_units: number;
  remaining_band_low: number;
  remaining_band_high: number;
  day_total_p50: number;
  prep_rows: NoonScenarioPrepRow[];
  shortages_count: number;
  shortages: NoonScenarioShortage[];
}

export interface NoonScenariosPayload {
  active: boolean;
  inactive_reason: string | null;
  display_mode: string;
  selected_candidate_id: string | null;
  hard_alert_active: boolean;
  hard_alert_rule: string;
  shrinkage_k: number;
  formula: string;
  back_to_normal: NoonScenarioCard;
  pace_continues: NoonScenarioCard;
  low_regret_suggestions: {
    action_type: string;
    title: string;
    detail: string;
    risk_level: string;
  }[];
  costly_actions_unlocked_by_hard_alert: boolean;
  costly_actions_count: number;
  costly_actions_gate_reason: string | null;
  same_day_supply_infeasible: boolean;
  same_day_unmodelled_note: string;
  honesty_note: string;
}

export interface IntradayReplanResponse {
  available: boolean;
  outlet_id: string;
  sale_date: string;
  forecast_date_used?: string;
  timezone: string;
  message?: string;
  data_source?: string;
  is_demo?: boolean;
  demo_scenario?: string | null;
  curve_source?: string;
  curve_learned_days?: number;
  service_hours?: { open_hour: number; close_hour: number; label: string };
  config?: Record<string, number>;
  order_count_used?: number;
  stock_loaded?: boolean;
  model_unchanged?: boolean;
  completed_hours?: number;
  last_completed_hour?: number | null;
  elapsed_share?: number;
  actual_so_far_service_hours?: number;
  outside_service_hours_units?: number;
  outside_service_hours?: number[];
  total_actual_so_far?: number;
  expected_so_far?: number;
  miss_pct?: number;
  is_outlier?: boolean;
  outlier_direction?: "above" | "below" | null;
  flagged_at_hour?: number | null;
  consecutive_off_track_hours?: number;
  raw_ratio?: number;
  applied_multiplier?: number;
  morning_day_forecast_p50?: number;
  morning_day_forecast_p10?: number;
  morning_day_forecast_p90?: number;
  morning_remaining_units?: number;
  revised_remaining_units?: number;
  revised_day_forecast_p50?: number;
  confidence?: "low" | "medium" | "high";
  confidence_reason?: string;
  formula?: string;
  hourly?: IntradayHourlyPoint[];
  morning_vs_revised?: {
    morning_day_p50: number;
    revised_day_p50: number;
    morning_remaining_units: number;
    revised_remaining_units: number;
    remaining_hours_count: number;
    prep_rows: IntradayPrepRow[];
    shortages_count: number;
    shortages: IntradayShortageRow[];
    urgent_order_drafts: IntradayShortageRow[];
    expiry_offer_suggestions: {
      offer_id: string;
      ingredient_name: string;
      dish_name: string;
      days_left: number;
      discount_pct: number;
      leftover_qty: number;
      status: string;
      action_type: string;
    }[];
    emergency_transfer_suggestions: TransferSuggestionRow[];
  };
  noon_scenarios?: NoonScenariosPayload;
  anomaly_log?: IntradayAnomalyLogRow | null;
  honesty_note: string;
}

export interface IntradayNoonEvalResponse {
  available: boolean;
  decision_outcome?: {
    selected_on_seed_a: string | null;
    qualifying_candidates_count: number;
    default_display_mode: string;
    rule_summary: string;
  };
  simulation_params?: {
    mean_outlet_day_p50: number;
    opening_stock_multipliers_simulated_assumption: number[];
    shock_mixes: string[];
  };
  real_qr_orders_separate?: {
    total_orders: number;
    served_or_billed: number;
    note: string;
  };
  same_day_unmodelled_note?: string;
  honesty_note?: string;
}

export interface IntradayDetectorEvalResponse {
  available: boolean;
  normal_days_fpr?: { days: number; alarms: number; alarms_per_100_days: number; alarms_above: number; alarms_below: number };
  busy_day_detection?: { days: number; detection_rate_pct: number; mean_delay_completed_hours: number | null; median_delay_completed_hours: number | null };
  slow_day_detection?: { days: number; detection_rate_pct: number; mean_delay_completed_hours: number | null; median_delay_completed_hours: number | null };
  honesty_note?: string;
}

export function getIntradayReplan(
  outletId: string,
  mode: "synthetic" | "uploaded" = "synthetic",
  source: "real" | "demo" = "real"
): Promise<IntradayReplanResponse> {
  const q = new URLSearchParams({ outlet_id: outletId, mode, source });
  return fetchJson(`/api/intraday/replan?${q.toString()}`);
}

export function getIntradayAnomalies(outletId?: string): Promise<{ anomalies: IntradayAnomalyLogRow[] }> {
  const q = outletId ? `?outlet_id=${encodeURIComponent(outletId)}` : "";
  return fetchJson(`/api/intraday/anomalies${q}`);
}

export function getIntradayDetectorEval(): Promise<IntradayDetectorEvalResponse> {
  return fetchJson("/api/intraday/detector-eval");
}

export function getIntradayNoonEval(): Promise<IntradayNoonEvalResponse> {
  return fetchJson("/api/intraday/noon-eval");
}

export function postIntradayAnomalyReason(
  logId: number,
  reason_tag: "event" | "weather" | "promo" | "other",
  reason_note: string
): Promise<IntradayAnomalyLogRow> {
  return fetchJson(`/api/intraday/anomalies/${logId}/reason`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason_tag, reason_note }),
  });
}

export function postIntradayDemoSeed(payload: {
  outlet_id: string;
  scenario: "busy_day" | "slow_day";
  through_hour?: number;
  mode?: "synthetic" | "uploaded";
  confirm: boolean;
}): Promise<{ outlet_id: string; scenario: string; total_units: number; rows_inserted: number; note: string }> {
  return fetchJson("/api/intraday/demo/seed", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function postIntradayDemoClear(outlet_id: string): Promise<{ outlet_id: string; deleted_rows: number }> {
  return fetchJson("/api/intraday/demo/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ outlet_id }),
  });
}

export interface UncertaintyDishConfidence {
  menu_item_id: string;
  menu_item_name: string;
  confidence: "high" | "medium" | "low";
  uncertainty_score: number;
  rel_width: number;
  recent_wape_pct: number;
  rule_explanation: string;
  drift_overlay_evaluated: boolean;
}

export interface CriticalRatioRow {
  status: "proposed" | "not_computable";
  menu_item_id: string;
  menu_item_name: string;
  regular_price_inr: number;
  recipe_cost_inr: number;
  unit_gross_margin_inr: number;
  cost_of_unsold_inr: number;
  raw_critical_ratio: number | null;
  effective_quantile: number | null;
  clipped: boolean;
  clip_reason: string | null;
  p10?: number;
  p50?: number;
  p90?: number;
  limiting_shelf_life_days?: number;
  suggested_qty_uncapped: number | null;
  shelf_life_cap_qty: number | null;
  shelf_life_capped: boolean;
  suggested_qty: number | null;
  arithmetic: string;
  confidence?: "high" | "medium" | "low";
  rule_explanation?: string;
}

export interface UncertaintyPlanResponse {
  available: boolean;
  outlet_id: string;
  forecast_date?: string;
  wording: string;
  calibrated_on_model?: string;
  active_model_version?: string | null;
  calibration_note?: string;
  outlet_label: "high" | "medium" | "low";
  outlet_score?: number;
  outlet_rule_explanation: string;
  summary_counts: { high: number; medium: number; low: number };
  by_dish: Record<string, UncertaintyDishConfidence>;
  live_drift_overlay: {
    evaluated: boolean;
    fallback_to_baseline: boolean;
    alert_active: boolean;
    as_of_date?: string;
    note: string;
  } | null;
  critical_ratio_plan: CriticalRatioRow[];
  baseline_sS_unchanged?: boolean;
}

export function getUncertaintyPlan(
  outletId: string,
  mode: "synthetic" | "uploaded" = "synthetic",
  salvage = 0.0
): Promise<UncertaintyPlanResponse> {
  const q = new URLSearchParams({ outlet_id: outletId, mode, salvage: String(salvage) });
  return fetchJson(`/api/uncertainty/plan?${q.toString()}`);
}

export function getUncertaintyEval(): Promise<Record<string, unknown>> {
  return fetchJson("/api/uncertainty/eval");
}

export function askAssistant(question: string): Promise<AssistantResponse> {
  return fetchJson("/api/assistant/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
}

export function formatInr(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  return `₹${val.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatNum(val: number | null | undefined, digits = 2): string {
  if (val === null || val === undefined) return "—";
  return val.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

// ── Phase 5: Promotions Calendar & Automatic Marketing Posters ──────
export type PosterTemplateStyle = "cafe_warm" | "bold_special" | "fresh_mint";

export interface PromoCalendarItem {
  promo_id: number;
  outlet_id: string;
  event_date: string;
  title: string;
  event_type: "promotion" | "festival" | "campaign" | "local_event";
  expected_uplift_pct: number;
  status: "planned" | "approved" | "cancelled";
  notes: string;
  created_by: string;
  updated_at_utc: string;
}

export interface PromoCalendarResponse {
  outlet_id: string;
  items: PromoCalendarItem[];
  audit_log: { audit_id: number; action: string; entity_id: string; actor: string; detail: string; created_at_utc: string }[];
}

export interface PromoUpliftResponse {
  outlet_id: string;
  assumed_uplift_pct: number;
  measured: boolean;
  promo_days_with_real_orders: number;
  baseline_days_with_real_orders: number;
  measured_uplift_pct: number | null;
  message: string;
}

export interface MarketingPoster {
  poster_id: number;
  outlet_id: string;
  offer_id: string;
  dish_name: string;
  customer_label: string;
  regular_price_inr: number;
  discounted_price_inr: number;
  discount_pct: number;
  valid_until: string;
  template_style: PosterTemplateStyle;
  tagline: string;
  tagline_source: string;
  qr_url: string;
  status: "draft" | "approved";
  created_by: string;
  approved_by: string | null;
  approved_at_utc: string | null;
  updated_at_utc: string;
}

export interface PostersListResponse {
  outlet_id: string;
  approved_only: boolean;
  templates: PosterTemplateStyle[];
  posters: MarketingPoster[];
}

export function getPromoCalendar(outletId: string): Promise<PromoCalendarResponse> {
  return fetchJson(`/api/promotions/calendar?outlet_id=${encodeURIComponent(outletId)}`);
}

export function createPromoCalendar(payload: {
  outlet_id: string;
  event_date: string;
  title: string;
  event_type: "promotion" | "festival" | "campaign" | "local_event";
  expected_uplift_pct: number;
  status: "planned" | "approved" | "cancelled";
  notes?: string;
}): Promise<PromoCalendarItem> {
  return fetchJson("/api/promotions/calendar", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function updatePromoCalendar(
  promoId: number,
  payload: Partial<{
    event_date: string;
    title: string;
    event_type: "promotion" | "festival" | "campaign" | "local_event";
    expected_uplift_pct: number;
    status: "planned" | "approved" | "cancelled";
    notes: string;
  }>
): Promise<PromoCalendarItem> {
  return fetchJson(`/api/promotions/calendar/${promoId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function deletePromoCalendar(promoId: number): Promise<{ deleted: boolean; promo_id: number }> {
  return fetchJson(`/api/promotions/calendar/${promoId}`, { method: "DELETE" });
}

export function getPromoUplift(outletId: string): Promise<PromoUpliftResponse> {
  return fetchJson(`/api/promotions/uplift?outlet_id=${encodeURIComponent(outletId)}`);
}

export function getMarketingPosters(outletId: string): Promise<PostersListResponse> {
  return fetchJson(`/api/promotions/posters?outlet_id=${encodeURIComponent(outletId)}`);
}

export function generateMarketingPoster(payload: {
  outlet_id: string;
  offer_id: string;
  template_style: PosterTemplateStyle;
  mode?: "synthetic" | "uploaded";
  use_llm?: boolean;
}): Promise<MarketingPoster> {
  return fetchJson("/api/promotions/posters/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function updateMarketingPoster(
  posterId: number,
  payload: { template_style?: PosterTemplateStyle; tagline?: string }
): Promise<MarketingPoster> {
  return fetchJson(`/api/promotions/posters/${posterId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function approveMarketingPoster(
  posterId: number,
  mode: "synthetic" | "uploaded" = "synthetic"
): Promise<MarketingPoster> {
  return fetchJson(`/api/promotions/posters/${posterId}/approve?mode=${encodeURIComponent(mode)}`, {
    method: "POST",
  });
}

export async function fetchMarketingPosterSvg(
  posterId: number,
  templateStyle?: PosterTemplateStyle
): Promise<string> {
  const qs = templateStyle ? `?template_style=${encodeURIComponent(templateStyle)}` : "";
  const resp = await fetch(`/api/promotions/posters/${posterId}/svg${qs}`, {
    credentials: "include",
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (data?.detail) detail = String(data.detail);
    } catch {
      // ignore non-json
    }
    throw new Error(detail);
  }
  return resp.text();
}
