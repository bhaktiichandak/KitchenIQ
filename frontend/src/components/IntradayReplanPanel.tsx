import { useCallback, useEffect, useState } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  type IntradayAnomalyLogRow,
  type IntradayDetectorEvalResponse,
  type IntradayNoonEvalResponse,
  type IntradayReplanResponse,
  type NoonScenarioCard,
  type UserRole,
  getIntradayAnomalies,
  getIntradayDetectorEval,
  getIntradayNoonEval,
  getIntradayReplan,
  postIntradayAnomalyReason,
  postIntradayDemoClear,
  postIntradayDemoSeed,
} from "../api";
import type { Screen } from "../App";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { useToast } from "./ui/Toast";

interface IntradayReplanPanelProps {
  outletId: string;
  mode: "synthetic" | "uploaded";
  userRole: UserRole;
  onNavigate: (s: Screen) => void;
}

const REASON_OPTIONS: ("event" | "weather" | "promo" | "other")[] = [
  "event",
  "weather",
  "promo",
  "other",
];

export function formatDayEstimateKpi(data: {
  is_outlier?: boolean;
  applied_multiplier?: number;
}): { title: string; subtitle: string; showHardMultiplier: boolean } {
  if (data.is_outlier) {
    return {
      title: "Morning → Hard-Alert Day",
      subtitle: `Hard mult.: ×${data.applied_multiplier ?? 1} (bounds 0.60–1.60)`,
      showHardMultiplier: true,
    };
  }
  return {
    title: "Day estimate so far",
    subtitle: "actual so far + morning forecast for the rest",
    showHardMultiplier: false,
  };
}

function ScenarioColumnCard({
  card,
  sameDayNote,
}: {
  card: NoonScenarioCard;
  sameDayNote: string;
}) {
  const isAssumption = card.is_assumption;
  return (
    <div
      data-testid={isAssumption ? "scenario-pace-continues" : "scenario-back-to-normal"}
      className="bg-white rounded-xl border border-slate-200 p-4 flex flex-col gap-3 min-w-0"
    >
      <div className="flex items-start justify-between gap-2 flex-wrap">
        <div className="min-w-0">
          <h3 className="text-sm font-bold text-slate-900">{card.label}</h3>
          {card.assumption_note && (
            <p className="text-[11px] text-amber-800 mt-0.5">{card.assumption_note}</p>
          )}
        </div>
        <Badge tone={isAssumption ? "warning" : "info"}>{card.badge}</Badge>
      </div>

      <div className="grid grid-cols-2 gap-2.5 tabular-nums">
        <div className="rounded-lg bg-slate-50 border border-slate-200 p-2.5">
          <div className="text-[11px] text-slate-500">Remaining units</div>
          <div className="text-base font-bold text-slate-900">{card.remaining_units}</div>
          <div className="text-[10px] text-slate-500">
            80% band: {card.remaining_band_low}–{card.remaining_band_high}
          </div>
        </div>
        <div className="rounded-lg bg-slate-50 border border-slate-200 p-2.5">
          <div className="text-[11px] text-slate-500">Projected day total</div>
          <div className="text-base font-bold text-slate-900">{card.day_total_p50}</div>
          <div className="text-[10px] text-slate-500">
            Pace mult.: <strong>×{card.multiplier.toFixed(2)}</strong>
          </div>
        </div>
      </div>

      <div className="space-y-1.5">
        <div className="text-[11px] font-semibold text-slate-700">Remaining prep (top dishes)</div>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-slate-600 border-b border-slate-200 text-left">
              <tr>
                <th className="px-2 py-1">Dish</th>
                <th className="px-2 py-1 text-right">Plates</th>
                {isAssumption && <th className="px-2 py-1 text-right">Δ</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 tabular-nums">
              {card.prep_rows.slice(0, 5).map((r) => (
                <tr key={r.menu_item_id}>
                  <td className="px-2 py-1 font-medium text-slate-900 truncate max-w-[160px]">{r.menu_item_name}</td>
                  <td className="px-2 py-1 text-right text-slate-800 font-semibold">{r.remaining_plates}</td>
                  {isAssumption && (
                    <td
                      className={`px-2 py-1 text-right font-semibold ${
                        (r.delta_vs_morning ?? 0) > 0
                          ? "text-emerald-700"
                          : (r.delta_vs_morning ?? 0) < 0
                            ? "text-amber-700"
                            : "text-slate-400"
                      }`}
                    >
                      {(r.delta_vs_morning ?? 0) > 0 ? "+" : ""}
                      {r.delta_vs_morning ?? 0}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="space-y-1.5 mt-auto">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] font-semibold text-slate-700">
            Projected run-outs ({card.shortages_count})
          </span>
        </div>
        {card.shortages.length === 0 ? (
          <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-2.5 py-2 text-[11px] text-emerald-900">
            No ingredient shortages projected under this scenario (if stock is loaded).
          </div>
        ) : (
          <div className="space-y-1.5">
            {card.shortages.slice(0, 4).map((s) => (
              <div
                key={s.ingredient_id}
                className="rounded-lg border border-red-200 bg-red-50/50 px-2.5 py-2 text-[11px] space-y-0.5"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="font-semibold text-red-900">
                    {s.ingredient_name} (−{s.shortfall_qty} {s.unit})
                  </span>
                  <span className="text-red-700 font-medium tabular-nums">
                    {s.estimated_runout_hour ? `Est. out ${s.estimated_runout_hour}` : "Short now"}
                  </span>
                </div>
                {!s.can_arrive_today && (
                  <div className="text-[10px] text-amber-900 leading-snug">
                    Supplier {s.primary_supplier_id} ({s.lead_time_days}d): {s.same_day_note ?? sameDayNote}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default function IntradayReplanPanel({
  outletId,
  mode,
  userRole,
  onNavigate,
}: IntradayReplanPanelProps) {
  const { showToast } = useToast();
  const canManage = userRole === "owner" || userRole === "manager";

  const [source, setSource] = useState<"real" | "demo">("real");
  const [data, setData] = useState<IntradayReplanResponse | null>(null);
  const [anomalies, setAnomalies] = useState<IntradayAnomalyLogRow[]>([]);
  const [detEval, setDetEval] = useState<IntradayDetectorEvalResponse | null>(null);
  const [noonEval, setNoonEval] = useState<IntradayNoonEvalResponse | null>(null);
  const [showCostlyOverride, setShowCostlyOverride] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const [reasonTag, setReasonTag] = useState<"event" | "weather" | "promo" | "other">("event");
  const [reasonNote, setReasonNote] = useState("");

  const load = useCallback(async (src: "real" | "demo") => {
    setLoading(true);
    try {
      const [rep, anom, ev, ne] = await Promise.all([
        getIntradayReplan(outletId, mode, src),
        getIntradayAnomalies(outletId),
        getIntradayDetectorEval().catch(() => ({ available: false })),
        getIntradayNoonEval().catch(() => ({ available: false })),
      ]);
      setData(rep);
      setAnomalies(anom.anomalies);
      setDetEval(ev);
      setNoonEval(ne);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Failed to load intraday replan.", "error");
    } finally {
      setLoading(false);
    }
  }, [outletId, mode, showToast]);

  useEffect(() => {
    void load(source);
  }, [load, source]);

  async function handleSeedDemo(scenario: "busy_day" | "slow_day", throughHour = 15) {
    setBusy(true);
    try {
      const res = await postIntradayDemoSeed({
        outlet_id: outletId,
        scenario,
        through_hour: throughHour,
        mode,
        confirm: true,
      });
      const label = throughHour === 13 ? `${scenario.replace("_", " ")} (noon 14:00)` : scenario.replace("_", " ");
      showToast(`Seeded DEMO ${label} (${res.total_units} plates across isolated demo table).`, "success");
      setSource("demo");
      await load("demo");
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not seed demo hourly orders.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function handleClearDemo() {
    setBusy(true);
    try {
      await postIntradayDemoClear(outletId);
      showToast("Cleared demo hourly orders for this outlet.", "success");
      setSource("real");
      await load("real");
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not clear demo orders.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveReason(logId: number) {
    setBusy(true);
    try {
      await postIntradayAnomalyReason(logId, reasonTag, reasonNote);
      showToast("Anomaly reason logged for future retraining.", "success");
      setReasonNote("");
      await load(source);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not save anomaly reason.", "error");
    } finally {
      setBusy(false);
    }
  }

  const mvr = data?.morning_vs_revised;
  const ns = data?.noon_scenarios;
  const costlyVisible = Boolean(ns?.costly_actions_unlocked_by_hard_alert || showCostlyOverride);
  const chartData = (data?.hourly ?? []).map((pt) => ({
    label: pt.label,
    Actual: pt.completed ? pt.cum_actual_units : null,
    Expected: pt.cum_expected_units,
    Band: [pt.cum_band_low_units, pt.cum_band_high_units],
    Low: pt.cum_band_low_units,
    High: pt.cum_band_high_units,
    offTrack: pt.off_track_direction,
  }));

  return (
    <div className="space-y-4 pb-16 lg:pb-6 overflow-x-hidden">
      {/* Honesty / Scope Banner */}
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-950 space-y-1">
        <div className="font-semibold">
          Phase 1b — Scenario-Based Noon View &amp; Hard Alert (Read-Only · Model Unchanged)
        </div>
        <p>
          <strong>Detection and correction are limited within one day.</strong>{" "}
          Results are on synthetic data and are best-case. No cause is claimed for demand changes.{" "}
          <strong>No real QR orders have been tested.</strong>{" "}
          Staffing and kitchen capacity are not modelled. Every order, offer, or transfer requires explicit manager approval.
        </p>
      </div>

      {/* Controls */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 bg-white border border-slate-200 rounded-xl p-3">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="inline-flex bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setSource("real")}
              className={`px-3 py-1 rounded-md font-medium cursor-pointer ${source === "real" ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"}`}
            >
              Real QR Orders
            </button>
            <button
              type="button"
              onClick={() => setSource("demo")}
              className={`px-3 py-1 rounded-md font-medium cursor-pointer ${source === "demo" ? "bg-white text-amber-900 shadow-2xs" : "text-slate-600"}`}
            >
              Demo Hourly Orders
            </button>
          </div>
          {data?.curve_source && (
            <Badge tone={data.curve_source === "assumed" ? "warning" : "success"}>
              {data.curve_source === "assumed"
                ? `Assumed curve (${data.service_hours?.label ?? "10:00–22:00"})`
                : `Learned (${data.curve_learned_days} real days)`}
            </Badge>
          )}
          {data?.is_demo && (
            <Badge tone="warning">
              DEMO / SYNTHETIC {data.demo_scenario ? `(${data.demo_scenario.replace("_", " ")})` : ""}
            </Badge>
          )}
        </div>

        {canManage && (
          <div className="flex flex-wrap gap-1.5">
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSeedDemo("busy_day", 13)}>
              Seed Noon Busy (14:00)
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSeedDemo("busy_day", 15)}>
              Seed Busy Day
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSeedDemo("slow_day", 15)}>
              Seed Slow Day
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void handleClearDemo()}>
              Clear Demo
            </Button>
          </div>
        )}
      </div>

      {loading && (
        <div className="bg-white rounded-xl border border-slate-200 p-6 text-sm text-slate-500">
          Loading intraday comparison…
        </div>
      )}

      {!loading && data && !data.available && (
        <div className="bg-white rounded-xl border border-slate-200 p-6 text-sm text-slate-600">
          {data.message}
        </div>
      )}

      {!loading && data && data.available && (
        <>
          {/* KPI Summary Strip */}
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <div className="bg-white rounded-xl border border-slate-200 p-3.5">
              <div className="text-[11px] font-medium text-slate-500">Hard Alert (6h Rule)</div>
              <div className="mt-1 flex items-center gap-1.5 flex-wrap">
                <span className={`text-sm font-bold ${data.is_outlier ? "text-red-700" : "text-emerald-700"}`}>
                  {data.is_outlier ? `Alert (${data.outlier_direction})` : "Not Triggered"}
                </span>
                <Badge tone={data.confidence === "high" ? "success" : data.confidence === "medium" ? "info" : "warning"}>
                  {data.confidence} conf.
                </Badge>
              </div>
              <div className="text-[11px] text-slate-500 mt-1">
                {data.completed_hours} completed hr(s) · {Math.round((data.elapsed_share ?? 0) * 100)}% of curve
              </div>
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-3.5">
              <div className="text-[11px] font-medium text-slate-500">Actual vs Expected</div>
              <div className="mt-1 text-lg font-bold text-slate-900 tabular-nums">
                {data.actual_so_far_service_hours} <span className="text-xs font-normal text-slate-500">vs {data.expected_so_far}</span>
              </div>
              <div className="text-[11px] text-slate-500 tabular-nums">
                Miss: {Number(data.miss_pct ?? 0) >= 0 ? "+" : ""}{data.miss_pct}%
                {Number(data.outside_service_hours_units ?? 0) > 0
                  ? ` · +${data.outside_service_hours_units} outside hrs`
                  : ""}
              </div>
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-3.5" data-testid="kpi-day-estimate">
              {(() => {
                const kpi = formatDayEstimateKpi(data);
                return (
                  <>
                    <div className="text-[11px] font-medium text-slate-500">{kpi.title}</div>
                    <div className="mt-1 text-lg font-bold text-slate-900 tabular-nums">
                      {data.morning_day_forecast_p50} → <span className="text-indigo-700">{data.revised_day_forecast_p50}</span>
                    </div>
                    <div className="text-[11px] text-slate-500">{kpi.subtitle}</div>
                  </>
                );
              })()}
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-3.5">
              <div className="text-[11px] font-medium text-slate-500">Default View Mode</div>
              <div className="mt-1 text-sm font-bold text-slate-900">
                {ns?.display_mode === "corrected_default" ? "Corrected default" : "Two scenarios (equal)"}
              </div>
              <div className="text-[11px] text-slate-500">
                {noonEval?.decision_outcome
                  ? `${noonEval.decision_outcome.qualifying_candidates_count}/16 passed Seed A`
                  : "Pre-registered default"}
              </div>
            </div>
          </div>

          {/* Phase 1b Equal-Prominence Noon Scenarios */}
          {ns && (
            <section className="space-y-3" data-testid="noon-scenarios-section">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1">
                <div>
                  <h2 className="text-sm font-bold text-slate-900">
                    Noon View — Two Scenarios (Equal Prominence · No Auto-Changes)
                  </h2>
                  <p className="text-[11px] text-slate-600">
                    Shown whenever ≥ 2 completed hours have orders logged. Neither scenario changes the plan, stock, or orders automatically.
                  </p>
                </div>
                <Badge tone="warning">
                  {ns.hard_alert_active ? "6h Hard Alert active" : "Soft view · 6h hard alert not fired"}
                </Badge>
              </div>

              {!ns.active ? (
                <div className="rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-600">
                  Two-scenario noon view is waiting: <strong>{ns.inactive_reason}</strong> Keeping the morning plan unchanged.
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-stretch">
                    <ScenarioColumnCard
                      card={ns.back_to_normal}
                      sameDayNote={ns.same_day_unmodelled_note}
                    />
                    <ScenarioColumnCard
                      card={ns.pace_continues}
                      sameDayNote={ns.same_day_unmodelled_note}
                    />
                  </div>

                  {/* Same-day supply caveat banner when any shortage cannot arrive today */}
                  {ns.same_day_supply_infeasible && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-950">
                      <strong>Same-day supply note:</strong> {ns.same_day_unmodelled_note}
                    </div>
                  )}

                  {/* Formula + Low-Regret Suggestions */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="rounded-xl bg-slate-50 border border-slate-200 px-3.5 py-3 text-[11px] text-slate-700 space-y-1">
                      <div className="font-semibold text-slate-900">Pace Continues Formula (Assumption Only)</div>
                      <code className="block break-words">{ns.formula}</code>
                      <div className="text-slate-500">
                        Opening stock levels in the pre-registered eval (1.05×, 1.15×, 1.30× mean day P50) are simulated assumptions.
                      </div>
                    </div>

                    <div className="rounded-xl bg-white border border-slate-200 px-3.5 py-3 text-xs space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-900">Low-Regret Steps (Allowed in Soft View)</span>
                        <Badge tone="success">Safe to check</Badge>
                      </div>
                      {ns.low_regret_suggestions.length === 0 ? (
                        <div className="text-[11px] text-slate-500">
                          No low-regret stock checks needed right now.
                        </div>
                      ) : (
                        <ul className="space-y-1.5 text-[11px] text-slate-700">
                          {ns.low_regret_suggestions.map((lr) => (
                            <li key={lr.action_type} className="rounded-lg bg-emerald-50/60 border border-emerald-200 px-2.5 py-1.5">
                              <strong>{lr.title}:</strong> {lr.detail}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                </>
              )}
            </section>
          )}

          {/* Cumulative Chart */}
          <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1">
              <h2 className="text-sm font-bold text-slate-900">
                Cumulative Completed Hours — Actual vs Expected &amp; Overdispersed-Poisson Band
              </h2>
              <span className="text-[11px] text-slate-500">
                Partial hours excluded · Hard alert needs {data.config?.consecutive_hours_required ?? 6} consecutive hrs
              </span>
            </div>

            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={chartData} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                  <YAxis tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Area
                    type="monotone"
                    dataKey="High"
                    stroke="none"
                    fill="#c7d2fe"
                    fillOpacity={0.45}
                    name="Band High (80%)"
                  />
                  <Area
                    type="monotone"
                    dataKey="Low"
                    stroke="none"
                    fill="#ffffff"
                    fillOpacity={1}
                    name="Band Low (80%)"
                  />
                  <Line type="monotone" dataKey="Expected" stroke="#475569" strokeDasharray="5 4" strokeWidth={2} dot={false} />
                  <Line type="monotone" dataKey="Actual" stroke="#4f46e5" strokeWidth={2.5} dot={{ r: 3 }} connectNulls={false} />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Gated Costly Actions (Offer / Emergency Transfer / Urgent Purchase) */}
          {mvr && (
            <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-3" data-testid="costly-actions-section">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                <div>
                  <h3 className="text-sm font-bold text-slate-900">
                    Costly Actions (Offers, Emergency Transfers, Urgent Purchases)
                  </h3>
                  <p className="text-[11px] text-slate-500">
                    Manager approval required in Orders, Stock, or Transfers. Never executed automatically.
                  </p>
                </div>
                {!ns?.costly_actions_unlocked_by_hard_alert && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => setShowCostlyOverride((prev) => !prev)}
                  >
                    {showCostlyOverride ? "Hide costly options" : `Show costly options (${ns?.costly_actions_count ?? 0}) — manager choice`}
                  </Button>
                )}
              </div>

              {!costlyVisible ? (
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-xs text-slate-600">
                  {ns?.costly_actions_gate_reason ??
                    "Costly actions are hidden until the 6-hour hard alert fires, unless a manager chooses to review them."}
                </div>
              ) : (
                <div className="space-y-3">
                  {!ns?.costly_actions_unlocked_by_hard_alert && (
                    <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-900">
                      <strong>Manager choice override:</strong> The 6-hour hard alert has NOT fired yet. Verify physical stock before taking any costly action.
                    </div>
                  )}

                  {mvr.urgent_order_drafts.length === 0 &&
                    mvr.expiry_offer_suggestions.length === 0 &&
                    mvr.emergency_transfer_suggestions.length === 0 && (
                      <div className="text-xs text-slate-500 py-1">
                        No costly intraday actions proposed for the remaining hours.
                      </div>
                    )}

                  {mvr.urgent_order_drafts.length > 0 && (
                    <div className="space-y-1.5">
                      <div className="text-[11px] font-semibold text-slate-700">Ingredients at Risk Today ({mvr.urgent_order_drafts.length})</div>
                      {mvr.urgent_order_drafts.slice(0, 4).map((s) => (
                        <div key={s.ingredient_id} className="rounded-lg border border-red-200 bg-red-50/50 px-3 py-2 text-xs">
                          <div className="flex items-center justify-between gap-2 flex-wrap">
                            <span className="font-semibold text-red-900">
                              {s.ingredient_name} — short {s.shortfall_qty} {s.unit}
                            </span>
                            <span className="text-[11px] text-red-700 font-medium">
                              {s.estimated_runout_hour ? `Est. out ${s.estimated_runout_hour}` : "Short now"}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-600 mt-0.5">{s.note}</div>
                        </div>
                      ))}
                      <div className="flex flex-wrap gap-2">
                        <Button size="sm" variant="secondary" onClick={() => onNavigate("orders")}>Review in Orders</Button>
                        <Button size="sm" variant="secondary" onClick={() => onNavigate("transfers")}>Review in Transfers</Button>
                      </div>
                    </div>
                  )}

                  {mvr.expiry_offer_suggestions.length > 0 && (
                    <div className="space-y-1.5">
                      <div className="text-[11px] font-semibold text-slate-700">Near-Expiry Offer Proposals (Sales Behind)</div>
                      {mvr.expiry_offer_suggestions.slice(0, 3).map((o) => (
                        <div key={o.offer_id} className="rounded-lg border border-amber-200 bg-amber-50/60 px-3 py-2 text-xs">
                          <strong>{o.ingredient_name}</strong> ({o.days_left}d left, {o.leftover_qty}) → {o.dish_name} {o.discount_pct}% off
                        </div>
                      ))}
                      <Button size="sm" variant="secondary" onClick={() => onNavigate("stock")}>Review in Stock</Button>
                    </div>
                  )}

                  {mvr.emergency_transfer_suggestions.length > 0 && (
                    <div className="space-y-1.5">
                      <div className="text-[11px] font-semibold text-slate-700">Emergency Transfer Candidates</div>
                      {mvr.emergency_transfer_suggestions.slice(0, 3).map((t) => (
                        <div key={t.suggestion_id} className="rounded-lg border border-sky-200 bg-sky-50/60 px-3 py-2 text-xs">
                          <strong>{t.from_outlet_id} → {t.to_outlet_id}</strong>: {t.suggested_qty} {t.unit} {t.ingredient_name} (ETA {t.expected_arrival_date})
                        </div>
                      ))}
                      <Button size="sm" variant="secondary" onClick={() => onNavigate("transfers")}>Open Transfers</Button>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Simulated Detector Evaluation (Untuned) */}
          {detEval?.available && detEval.normal_days_fpr && detEval.busy_day_detection && detEval.slow_day_detection && (
            <div className="bg-slate-50 rounded-xl border border-slate-200 p-4 space-y-2 text-xs">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <span className="font-bold text-slate-900">Simulated Hard-Detector Behaviour (Untuned Frozen Config)</span>
                <Badge tone="warning">Synthetic simulation</Badge>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 tabular-nums">
                <div className="bg-white rounded-lg border border-slate-200 p-2.5">
                  <div className="text-[11px] text-slate-500">False-alarm rate (normal days)</div>
                  <div className="text-base font-bold text-slate-900">{detEval.normal_days_fpr.alarms_per_100_days} / 100 days</div>
                  <div className="text-[11px] text-slate-500">{detEval.normal_days_fpr.alarms} of {detEval.normal_days_fpr.days} ({detEval.normal_days_fpr.alarms_above}↑ / {detEval.normal_days_fpr.alarms_below}↓)</div>
                </div>
                <div className="bg-white rounded-lg border border-slate-200 p-2.5">
                  <div className="text-[11px] text-slate-500">Busy day (+45%) detection</div>
                  <div className="text-base font-bold text-slate-900">{detEval.busy_day_detection.detection_rate_pct}%</div>
                  <div className="text-[11px] text-slate-500">Delay: {detEval.busy_day_detection.mean_delay_completed_hours}h mean (med {detEval.busy_day_detection.median_delay_completed_hours}h)</div>
                </div>
                <div className="bg-white rounded-lg border border-slate-200 p-2.5">
                  <div className="text-[11px] text-slate-500">Slow day (−40%) detection</div>
                  <div className="text-base font-bold text-slate-900">{detEval.slow_day_detection.detection_rate_pct}%</div>
                  <div className="text-[11px] text-slate-500">Delay: {detEval.slow_day_detection.mean_delay_completed_hours}h mean (med {detEval.slow_day_detection.median_delay_completed_hours}h)</div>
                </div>
              </div>
            </div>
          )}

          {/* Anomaly Days Log */}
          <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2.5">
            <div>
              <h3 className="text-sm font-bold text-slate-900">Flagged Anomaly Days Log ({anomalies.length})</h3>
              <p className="text-[11px] text-slate-500">
                Saved to isolated <code>data/simulated/intraday_replan_v1.sqlite</code> as labelled anomaly days for Phase 4 retraining.
              </p>
            </div>
            {anomalies.length === 0 ? (
              <div className="text-xs text-slate-500">No flagged anomaly days logged yet for {outletId}.</div>
            ) : (
              <div className="space-y-2">
                {anomalies.slice(0, 8).map((a) => (
                  <div key={a.id} className="rounded-lg border border-slate-200 p-3 text-xs space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 flex-wrap">
                        <Badge tone={a.direction === "above" ? "info" : "danger"}>{a.direction}</Badge>
                        <strong>{a.sale_date}</strong>
                        <span className="tabular-nums text-slate-600">
                          {a.actual_so_far} vs {a.expected_so_far} ({a.miss_pct >= 0 ? "+" : ""}{a.miss_pct}%) · {a.old_forecast_p50} → {a.new_forecast_p50}
                        </span>
                        {a.is_demo === 1 && <Badge tone="warning">DEMO</Badge>}
                      </div>
                      <span className="text-[11px] text-slate-500">
                        Reason: <strong>{a.reason_tag ?? "unlabelled"}</strong>{a.reason_note ? ` — ${a.reason_note}` : ""}
                      </span>
                    </div>
                    {canManage && (
                      <div className="flex flex-wrap items-center gap-2">
                        <select
                          aria-label="Anomaly reason tag"
                          value={reasonTag}
                          onChange={(e) => setReasonTag(e.target.value as "event" | "weather" | "promo" | "other")}
                          className="border border-slate-300 rounded-md px-2 py-1 text-xs bg-white"
                        >
                          {REASON_OPTIONS.map((opt) => (
                            <option key={opt} value={opt}>{opt}</option>
                          ))}
                        </select>
                        <input
                          type="text"
                          value={reasonNote}
                          onChange={(e) => setReasonNote(e.target.value)}
                          placeholder="Optional note (e.g. college fest, heavy rain)"
                          className="flex-1 min-w-[180px] border border-slate-300 rounded-md px-2 py-1 text-xs"
                        />
                        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSaveReason(a.id)}>
                          Save reason
                        </Button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
