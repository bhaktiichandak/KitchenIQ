import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  type LifecycleStatusResponse,
  type TownOverviewResponse,
  type UserRole,
  formatInr,
  getLifecycleStatus,
  getTownOverview,
  postLifecyclePromote,
  postMonthlyRetrainRun,
  postTownSeedDemo,
} from "../api";
import { Button } from "../components/ui/Button";
import { useToast } from "../components/ui/Toast";
import type { Screen } from "../App";

interface TownDashboardPageProps {
  mode: "synthetic" | "uploaded";
  userRole: UserRole;
  refreshTick: number;
  onOpenOutletScreen: (outletId: string, screen: Screen) => void;
  onDataChanged: () => void;
}

const DOT_STYLES: Record<string, string> = {
  green: "bg-emerald-100 text-emerald-800 border-emerald-200",
  amber: "bg-amber-100 text-amber-800 border-amber-200",
  red: "bg-red-100 text-red-800 border-red-200",
  neutral: "bg-slate-100 text-slate-600 border-slate-200",
};

const CELL_STYLES: Record<string, { label: string; cls: string }> = {
  shortage: { label: "Shortage", cls: "bg-red-100 text-red-800 border-red-200" },
  near_expiry: { label: "Expiring", cls: "bg-amber-100 text-amber-800 border-amber-200" },
  surplus: { label: "Surplus", cls: "bg-sky-100 text-sky-800 border-sky-200" },
  ok: { label: "OK", cls: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  no_data: { label: "No data", cls: "bg-slate-100 text-slate-500 border-slate-200" },
};

function shortDate(d: string): string {
  const parts = d.split("-");
  if (parts.length !== 3) return d;
  return `${parts[2]}/${parts[1]}`;
}

function StatusPill({
  status,
  label,
  rule,
}: {
  status: "green" | "amber" | "red" | "neutral";
  label: string;
  rule: string;
}) {
  return (
    <span
      title={rule}
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-semibold whitespace-nowrap cursor-help ${
        DOT_STYLES[status] ?? DOT_STYLES.neutral
      }`}
    >
      <span
        className={`w-1.5 h-1.5 rounded-full ${
          status === "green"
            ? "bg-emerald-600"
            : status === "amber"
              ? "bg-amber-600"
              : status === "red"
                ? "bg-red-600"
                : "bg-slate-400"
        }`}
      />
      {label}
    </span>
  );
}

export default function TownDashboardPage({
  mode,
  userRole,
  refreshTick,
  onOpenOutletScreen,
  onDataChanged,
}: TownDashboardPageProps) {
  const { showToast } = useToast();
  const [data, setData] = useState<TownOverviewResponse | null>(null);
  const [lifecycle, setLifecycle] = useState<LifecycleStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [onlyImbalanced, setOnlyImbalanced] = useState(true);
  const [chartOutletId, setChartOutletId] = useState<string>("OUT01");
  const [showRetrainModal, setShowRetrainModal] = useState(false);
  const [retrainDemoMode, setRetrainDemoMode] = useState(false);
  const [retrainBusy, setRetrainBusy] = useState(false);
  const [retrainMsg, setRetrainMsg] = useState<string | null>(null);
  const [showPromoteModal, setShowPromoteModal] = useState(false);
  const [promoteReason, setPromoteReason] = useState("Owner reviewed held-out gate metrics");
  const [seedModalOpen, setSeedModalOpen] = useState(false);
  const [seedConfirmed, setSeedConfirmed] = useState(false);
  const [seeding, setSeeding] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [res, lcRes] = await Promise.all([
        getTownOverview(mode),
        getLifecycleStatus().catch(() => null),
      ]);
      setData(res);
      setLifecycle(lcRes);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load Town Dashboard.");
    } finally {
      setLoading(false);
    }
  }, [mode]);

  useEffect(() => {
    void load();
  }, [load, refreshTick]);

  const filteredIngredients = useMemo(() => {
    if (!data) return [];
    if (!onlyImbalanced) return data.ingredient_matrix;
    return data.ingredient_matrix.filter(
      (r) => r.is_imbalanced || r.has_shortage || r.has_near_expiry
    );
  }, [data, onlyImbalanced]);

  const activeChartOutlet = useMemo(() => {
    if (!data || data.outlets.length === 0) return null;
    return data.outlets.find((o) => o.outlet_id === chartOutletId) ?? data.outlets[0];
  }, [data, chartOutletId]);

  async function handleSeedDemo() {
    if (!seedConfirmed) return;
    setSeeding(true);
    try {
      const res = await postTownSeedDemo();
      showToast(
        `DEMO stock seeded across 5 outlets. Backup: ${res.backup_path ? "saved" : "none (new DB)"}.`,
        "success"
      );
      setSeedModalOpen(false);
      setSeedConfirmed(false);
      onDataChanged();
      await load();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "DEMO seed failed.", "error");
    } finally {
      setSeeding(false);
    }
  }

  if (loading && !data) {
    return <div className="p-6 text-sm text-slate-500">Loading Town Dashboard…</div>;
  }
  if (error || !data) {
    return (
      <div className="p-6 rounded-xl border border-red-200 bg-red-50 text-sm text-red-800 space-y-2">
        <div className="font-semibold">Could not load Town Dashboard</div>
        <div>{error ?? "Unknown error"}</div>
        <Button size="sm" variant="secondary" onClick={() => void load()}>
          Retry
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-6 pb-20 lg:pb-8">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h1 className="text-xl sm:text-2xl font-bold text-slate-900">Town Dashboard</h1>
            <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-200 text-slate-700">
              Read-only · 5 outlets
            </span>
          </div>
          <p className="text-xs sm:text-sm text-slate-600 mt-0.5">
            Whole-town snapshot as of <strong>{data.as_of_date}</strong>. Click any outlet or alert to open its screen.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {userRole === "owner" && (
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setSeedConfirmed(false);
                setSeedModalOpen(true);
              }}
            >
              Load DEMO Town Stock
            </Button>
          )}
          <Button size="sm" variant="secondary" onClick={() => void load()}>
            Refresh
          </Button>
        </div>
      </div>

      {/* Stale-data banner */}
      {data.stale_data?.is_stale && (
        <div
          data-testid="stale-data-banner"
          className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-950"
        >
          <strong>Stale data:</strong> {data.stale_data.stale_message}
        </div>
      )}

      {/* Explicit Display-Only Disclaimer Banner */}
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-950">
        <strong>Synthetic / Demo Data Notice:</strong> {data.disclaimer}
      </div>

      {/* 1. Top KPI Strip (every card displays source, date, and demo/synthetic badge) */}
      <section aria-label="Town summary KPIs" className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-3">
        {data.kpis.map((k) => (
          <div
            key={k.key}
            className="bg-white rounded-xl border border-slate-200 p-4 flex flex-col justify-between gap-2 shadow-2xs"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="text-xs font-semibold text-slate-600">{k.label}</div>
              <span
                className={`px-1.5 py-0.5 rounded text-[10px] font-semibold shrink-0 ${
                  k.is_demo_or_synthetic
                    ? "bg-amber-100 text-amber-800"
                    : "bg-emerald-100 text-emerald-800"
                }`}
              >
                {k.badge}
              </span>
            </div>

            <div>
              <div className="text-2xl font-bold text-slate-900 tabular-nums">
                {k.value_inr !== undefined
                  ? formatInr(k.value_inr)
                  : `${k.value_count ?? 0} / ${k.value_of ?? 5}`}
              </div>
              <div className="text-[11px] text-slate-500 mt-0.5">{k.sub_text}</div>
            </div>

            <div className="pt-2 border-t border-slate-100 text-[10px] text-slate-500 space-y-0.5">
              <div className="truncate" title={k.data_source}>
                Source: <span className="text-slate-700 font-medium">{k.data_source}</span>
              </div>
              <div>
                Date: <span className="text-slate-700 font-medium">{k.as_of_date}</span>
              </div>
            </div>
          </div>
        ))}
      </section>

      {/* 2. Outlet Comparison (Desktop Table + Mobile Stacked Cards) */}
      <section className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-2xs">
        <div className="px-4 py-3 border-b border-slate-100 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1">
          <div>
            <h2 className="text-sm font-bold text-slate-900">Outlet Comparison</h2>
            <p className="text-[11px] text-slate-500">
              Hover any coloured status pill to see the exact rule behind it.
            </p>
          </div>
        </div>

        {/* Desktop table */}
        <div className="hidden md:block overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-slate-600 text-left border-b border-slate-200">
              <tr>
                <th className="px-4 py-2.5 font-semibold">Outlet</th>
                <th className="px-3 py-2.5 font-semibold">Overall</th>
                <th className="px-3 py-2.5 font-semibold">Sales vs Forecast</th>
                <th className="px-3 py-2.5 font-semibold">Stock Value</th>
                <th className="px-3 py-2.5 font-semibold">Waste (7d)</th>
                <th className="px-3 py-2.5 font-semibold">Shortages</th>
                <th className="px-3 py-2.5 font-semibold">Expiry Risk</th>
                <th className="px-4 py-2.5 font-semibold text-right">Open</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.outlets.map((o) => (
                <tr key={o.outlet_id} className="hover:bg-slate-50/80 transition-colors">
                  <td className="px-4 py-3">
                    <button
                      type="button"
                      onClick={() => onOpenOutletScreen(o.outlet_id, "today")}
                      className="text-left group cursor-pointer"
                    >
                      <div className="font-semibold text-slate-900 group-hover:text-indigo-700">
                        {o.outlet_id} · {o.outlet_name.replace("Zaika Junction - ", "")}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        {o.has_stock_data
                          ? o.is_demo_stock
                            ? "Demo stock loaded"
                            : "Stock loaded"
                          : "No stock data yet"}
                      </div>
                    </button>
                  </td>
                  <td className="px-3 py-3">
                    <StatusPill
                      status={o.overall_status}
                      label={
                        o.overall_status === "red"
                          ? "Needs action"
                          : o.overall_status === "amber"
                            ? "Watch"
                            : "Healthy"
                      }
                      rule={data.status_rules.overall}
                    />
                  </td>
                  <td className="px-3 py-3">
                    <div className="font-medium text-slate-800 tabular-nums">
                      {formatInr(o.sold_so_far_today_inr)} / {formatInr(o.expected_sales_today_inr)}
                    </div>
                    <div className="mt-1">
                      <StatusPill
                        status={o.sales_status}
                        label={o.sales_note}
                        rule={data.status_rules.sales_vs_forecast}
                      />
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <div className="font-medium text-slate-800 tabular-nums">
                      {o.has_stock_data ? formatInr(o.stock_value_inr) : "—"}
                    </div>
                    <div className="mt-1">
                      <StatusPill
                        status={o.stock_status}
                        label={o.has_stock_data ? "Loaded" : "Missing"}
                        rule={data.status_rules.stock_value}
                      />
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <div className="font-medium text-slate-800 tabular-nums">
                      {o.has_stock_data ? formatInr(o.waste_7d_inr) : "—"}
                    </div>
                    <div className="mt-1">
                      <StatusPill
                        status={o.waste_status}
                        label={
                          !o.has_stock_data
                            ? "No data"
                            : o.waste_status === "red"
                              ? "High"
                              : o.waste_status === "amber"
                                ? "Moderate"
                                : "Low"
                        }
                        rule={data.status_rules.waste_7d}
                      />
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <div className="font-medium text-slate-800 tabular-nums">
                      {o.has_stock_data ? `${o.shortage_count} item(s)` : "—"}
                    </div>
                    <div className="mt-1">
                      <StatusPill
                        status={o.shortage_status}
                        label={
                          !o.has_stock_data
                            ? "No data"
                            : o.critical_shortage_count > 0
                              ? `${o.critical_shortage_count} critical`
                              : o.shortage_count > 0
                                ? "Reorder"
                                : "OK"
                        }
                        rule={data.status_rules.shortage_count}
                      />
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <div className="font-medium text-slate-800 tabular-nums">
                      {o.has_stock_data ? formatInr(o.near_expiry_value_inr) : "—"}
                    </div>
                    <div className="mt-1">
                      <StatusPill
                        status={o.expiry_status}
                        label={
                          !o.has_stock_data
                            ? "No data"
                            : o.expired_value_inr > 0
                              ? "Expired present"
                              : o.near_expiry_value_inr > 0
                                ? `${o.near_expiry_batch_count} batch(es)`
                                : "None"
                        }
                        rule={data.status_rules.expiry_risk}
                      />
                    </div>
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => onOpenOutletScreen(o.outlet_id, "today")}
                        className="px-2 py-1 rounded-md border border-slate-200 hover:bg-indigo-50 hover:text-indigo-700 font-medium cursor-pointer"
                      >
                        Today
                      </button>
                      <button
                        type="button"
                        onClick={() => onOpenOutletScreen(o.outlet_id, "stock")}
                        className="px-2 py-1 rounded-md border border-slate-200 hover:bg-indigo-50 hover:text-indigo-700 font-medium cursor-pointer"
                      >
                        Stock
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Mobile stacked cards */}
        <div className="md:hidden divide-y divide-slate-100">
          {data.outlets.map((o) => (
            <div key={o.outlet_id} className="p-4 space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-semibold text-sm text-slate-900">
                    {o.outlet_id} · {o.outlet_name.replace("Zaika Junction - ", "")}
                  </div>
                  <div className="text-[11px] text-slate-500">
                    {o.has_stock_data ? (o.is_demo_stock ? "Demo stock loaded" : "Stock loaded") : "No stock data"}
                  </div>
                </div>
                <StatusPill
                  status={o.overall_status}
                  label={o.overall_status === "red" ? "Needs action" : o.overall_status === "amber" ? "Watch" : "Healthy"}
                  rule={data.status_rules.overall}
                />
              </div>

              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="rounded-lg bg-slate-50 p-2">
                  <div className="text-[10px] text-slate-500">Sales / Forecast</div>
                  <div className="font-semibold tabular-nums">{formatInr(o.sold_so_far_today_inr)}</div>
                  <div className="text-[10px] text-slate-500">of {formatInr(o.expected_sales_today_inr)}</div>
                </div>
                <div className="rounded-lg bg-slate-50 p-2">
                  <div className="text-[10px] text-slate-500">Stock Value</div>
                  <div className="font-semibold tabular-nums">{o.has_stock_data ? formatInr(o.stock_value_inr) : "—"}</div>
                  <div className="text-[10px] text-slate-500">Waste 7d: {o.has_stock_data ? formatInr(o.waste_7d_inr) : "—"}</div>
                </div>
                <div className="rounded-lg bg-slate-50 p-2">
                  <div className="text-[10px] text-slate-500">Shortages</div>
                  <div className="font-semibold">{o.has_stock_data ? `${o.shortage_count} item(s)` : "No data"}</div>
                </div>
                <div className="rounded-lg bg-slate-50 p-2">
                  <div className="text-[10px] text-slate-500">Near-expiry</div>
                  <div className="font-semibold tabular-nums">{o.has_stock_data ? formatInr(o.near_expiry_value_inr) : "—"}</div>
                </div>
              </div>

              <div className="flex gap-2">
                <Button size="sm" variant="secondary" onClick={() => onOpenOutletScreen(o.outlet_id, "today")}>
                  Open Today →
                </Button>
                <Button size="sm" variant="secondary" onClick={() => onOpenOutletScreen(o.outlet_id, "stock")}>
                  Open Stock →
                </Button>
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* 3. Priority Alerts Across All Outlets */}
      {lifecycle?.drift && (
        <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-2.5 shadow-2xs">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold text-slate-900">Model Health &amp; Drift (2024–2025 Held-Out)</h2>
              <p className="text-[11px] text-slate-500">
                Active version: <strong>{lifecycle.active_pointer.active_version ?? "—"}</strong>
                {lifecycle.active_manifest ? ` (${lifecycle.active_manifest.window_type ?? "baseline"}, ${lifecycle.active_manifest.train_start} → ${lifecycle.active_manifest.train_end})` : ""}
                {" · "}Source: {lifecycle.drift.data_source}
              </p>
            </div>
            <span
              className={`px-2.5 py-1 rounded-full text-[11px] font-semibold shrink-0 ${
                lifecycle.drift.fallback_to_baseline
                  ? "bg-red-100 text-red-800"
                  : lifecycle.drift.alert_active
                    ? "bg-amber-100 text-amber-800"
                    : "bg-emerald-100 text-emerald-800"
              }`}
            >
              {lifecycle.drift.fallback_to_baseline
                ? "Fallback: same-weekday baseline"
                : lifecycle.drift.alert_active
                  ? "Drift alert"
                  : "Healthy"}
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs tabular-nums">
            <div className="rounded-lg bg-slate-50 p-2.5 border border-slate-100">
              <div className="text-[10px] text-slate-500">Rolling {lifecycle.drift.window_days}d WAPE</div>
              <div className="font-bold text-slate-900">{lifecycle.drift.latest.rolling_wape_pct}%</div>
              <div className="text-[10px] text-slate-500">Alert &gt; {lifecycle.drift.thresholds.alert_wape_pct}%</div>
            </div>
            <div className="rounded-lg bg-slate-50 p-2.5 border border-slate-100">
              <div className="text-[10px] text-slate-500">Baseline (lag_7) WAPE</div>
              <div className="font-bold text-slate-900">{lifecycle.drift.latest.rolling_lag7_wape_pct}%</div>
              <div className="text-[10px] text-slate-500">
                Worse streak: {lifecycle.drift.latest.consecutive_days_worse_than_lag7}/{lifecycle.drift.thresholds.fallback_consecutive_days}d
              </div>
            </div>
            <div className="rounded-lg bg-slate-50 p-2.5 border border-slate-100">
              <div className="text-[10px] text-slate-500">Rolling Bias</div>
              <div className="font-bold text-slate-900">{lifecycle.drift.latest.rolling_bias_plates} plates</div>
              <div className="text-[10px] text-slate-500">Alert |bias| &gt; {lifecycle.drift.thresholds.alert_abs_bias_plates}</div>
            </div>
            <div className="rounded-lg bg-slate-50 p-2.5 border border-slate-100">
              <div className="text-[10px] text-slate-500">P10–P90 Coverage</div>
              <div className="font-bold text-slate-900">{lifecycle.drift.latest.rolling_coverage_pct}%</div>
              <div className="text-[10px] text-slate-500">Alert &lt; {lifecycle.drift.thresholds.alert_min_coverage_pct}%</div>
            </div>
          </div>

          {lifecycle.drift.alert_reasons.length > 0 && (
            <div className="text-xs text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-3 py-1.5">
              {lifecycle.drift.alert_reasons.join(" · ")}
            </div>
          )}

          {/* Phase 4: Monthly Retraining, Proposal Gate & Rollback */}
          <div className="pt-2.5 border-t border-slate-100 space-y-2 text-xs">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div className="space-y-0.5 text-slate-700">
                <div>
                  <strong>Monthly retrain:</strong> Next scheduled <strong>{lifecycle.next_run_date ?? "—"}</strong> ·{" "}
                  Auto-promote: <strong>{lifecycle.auto_promote_enabled ? "ON" : "OFF (owner approval required)"}</strong>
                </div>
                {lifecycle.last_monthly_run ? (
                  <div className="text-[11px] text-slate-600">
                    Last run: <strong>{lifecycle.last_monthly_run.status}</strong> ({lifecycle.last_monthly_run.as_of_date ?? lifecycle.last_monthly_run.timestamp_utc.slice(0, 10)})
                    {lifecycle.last_monthly_run.evidence_label ? ` · ${lifecycle.last_monthly_run.evidence_label}` : ""}
                    {lifecycle.last_monthly_run.skip_reason ? ` — ${lifecycle.last_monthly_run.skip_reason}` : ""}
                    {lifecycle.last_monthly_run.winner_candidate && lifecycle.last_monthly_run.gate_decision
                      ? ` — Winner: ${lifecycle.last_monthly_run.winner_candidate} (${lifecycle.last_monthly_run.gate_decision.wape_improvement_pp >= 0 ? "+" : ""}${lifecycle.last_monthly_run.gate_decision.wape_improvement_pp} pp WAPE)`
                      : ""}
                  </div>
                ) : (
                  <div className="text-[11px] text-slate-500">Last run: none yet.</div>
                )}
                <div className="text-[10px] text-slate-500 font-mono">
                  Rollback: {lifecycle.rollback_command ?? ".\\venv\\Scripts\\python.exe -m src.lifecycle.registry rollback"}
                </div>
              </div>

              {userRole === "owner" && (
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  {lifecycle.pending_proposal && (
                    <Button size="sm" onClick={() => setShowPromoteModal(true)}>
                      Promote {lifecycle.pending_proposal.winner_candidate}
                    </Button>
                  )}
                  <Button size="sm" variant="secondary" disabled={retrainBusy} onClick={() => setShowRetrainModal(true)}>
                    {retrainBusy ? "Running…" : "Run now"}
                  </Button>
                </div>
              )}
            </div>

            {retrainMsg && (
              <div className="rounded-lg bg-slate-50 border border-slate-200 px-3 py-1.5 text-[11px] text-slate-800">
                {retrainMsg}
              </div>
            )}

            <p className="text-[10px] text-slate-400">{lifecycle.note}</p>
            <p className="text-[10px] text-amber-800 bg-amber-50 border border-amber-200 rounded-md px-2.5 py-1">
              <strong>Demo circularity note:</strong> The <code>--demo-synthetic</code> comparison trains and validates on a synthetic
              continuation produced by an approximation fitted from the same 2024–2025 data, so a challenger winning there is expected
              and is <strong>not</strong> evidence of real improvement.
            </p>

            {showRetrainModal && (
              <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 space-y-2 text-xs text-amber-950">
                <div className="font-semibold">Confirm Monthly Retrain Run</div>
                <p className="text-[11px]">
                  This trains candidate challengers (LightGBM full, warm-start, optional XGBoost) only if complete days exist strictly
                  after the live champion&apos;s cutoff. <strong>Proposal-only:</strong> it never replaces the active model automatically.
                </p>
                <label className="flex items-center gap-2 text-[11px]">
                  <input
                    type="checkbox"
                    checked={retrainDemoMode}
                    onChange={(e) => setRetrainDemoMode(e.target.checked)}
                  />
                  <span>
                    Include synthetic continuation (<strong>demonstration only, not evidence</strong> — trained/validated on an
                    approximation fitted from the same 2024–2025 data)
                  </span>
                </label>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    disabled={retrainBusy}
                    onClick={async () => {
                      setRetrainBusy(true);
                      setRetrainMsg(null);
                      try {
                        const res = await postMonthlyRetrainRun({
                          confirm: true,
                          demo_synthetic: retrainDemoMode,
                          include_xgboost: true,
                          force: true,
                        });
                        setRetrainMsg(
                          `Run ${String(res.status ?? "done")}: ${String(res.skip_reason ?? res.challenger_version ?? "")} (${String(res.evidence_label ?? "")})`
                        );
                        setShowRetrainModal(false);
                        const refreshed = await getLifecycleStatus().catch(() => null);
                        if (refreshed) setLifecycle(refreshed);
                      } catch (err) {
                        setRetrainMsg(err instanceof Error ? err.message : "Retrain run failed.");
                      } finally {
                        setRetrainBusy(false);
                      }
                    }}
                  >
                    Confirm Run Now
                  </Button>
                  <Button size="sm" variant="secondary" onClick={() => setShowRetrainModal(false)}>
                    Cancel
                  </Button>
                </div>
              </div>
            )}

            {showPromoteModal && lifecycle.pending_proposal && (
              <div className="rounded-lg border border-indigo-300 bg-indigo-50 p-3 space-y-2 text-xs text-indigo-950">
                <div className="font-semibold">
                  Confirm Promotion → {lifecycle.pending_proposal.version_id}
                </div>
                <p className="text-[11px]">
                  Evidence: <strong>{lifecycle.pending_proposal.evidence_label}</strong>. Previous active pointer is backed up
                  automatically and rollback stays one command.
                </p>
                <input
                  type="text"
                  value={promoteReason}
                  onChange={(e) => setPromoteReason(e.target.value)}
                  className="w-full rounded border border-indigo-200 bg-white px-2 py-1 text-xs"
                  placeholder="Reason for promotion"
                />
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    onClick={async () => {
                      try {
                        await postLifecyclePromote({
                          version_id: lifecycle.pending_proposal!.version_id,
                          confirm: true,
                          reason: promoteReason,
                        });
                        setShowPromoteModal(false);
                        setRetrainMsg(`Promoted ${lifecycle.pending_proposal!.version_id} as active champion.`);
                        const refreshed = await getLifecycleStatus().catch(() => null);
                        if (refreshed) setLifecycle(refreshed);
                      } catch (err) {
                        setRetrainMsg(err instanceof Error ? err.message : "Promotion failed.");
                      }
                    }}
                  >
                    Confirm Promote
                  </Button>
                  <Button size="sm" variant="secondary" onClick={() => setShowPromoteModal(false)}>
                    Cancel
                  </Button>
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      {(data.open_transfer_requests_count !== undefined || data.in_transit_transfers_count !== undefined) && (
        <section className="bg-white rounded-xl border border-slate-200 p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 shadow-2xs">
          <div className="space-y-1">
            <h2 className="text-sm font-bold text-slate-900">Outlet Transfers</h2>
            <p className="text-xs text-slate-600">
              <strong>{data.open_transfer_requests_count ?? 0}</strong> open request(s) ·{" "}
              <strong>{data.in_transit_transfers_count ?? 0}</strong> in transit ·{" "}
              <strong>{data.open_urgent_transfers_count ?? 0}</strong> urgent ·{" "}
              <strong data-testid="town-overrides-count">{data.emergency_worth_it_overrides_count ?? 0}</strong> emergency worth-it override(s).
            </p>
            {(data.open_transfers ?? []).length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-1">
                {(data.open_transfers ?? []).slice(0, 4).map((tr) => (
                  <span key={tr.transfer_id} className="px-2 py-0.5 rounded-full text-[11px] bg-slate-100 border border-slate-200 text-slate-700">
                    {tr.from_outlet_id} → {tr.to_outlet_id}: {tr.qty} {tr.unit} {tr.ingredient_name} ({tr.status.replace("_", " ")})
                  </span>
                ))}
              </div>
            )}
          </div>
          <Button size="sm" variant="secondary" onClick={() => onOpenOutletScreen("OUT01", "transfers")}>
            Open Transfers →
          </Button>
        </section>
      )}

      <section className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-2xs">
        <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-bold text-slate-900">
              Priority Alerts ({data.priority_alerts.length})
            </h2>
            <p className="text-[11px] text-slate-500">Sorted by severity and highest rupee impact first.</p>
          </div>
        </div>
        {data.priority_alerts.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-500">
            No active shortage, expiry, or missing-data alerts across town.
          </div>
        ) : (
          <div className="divide-y divide-slate-100 max-h-96 overflow-y-auto">
            {data.priority_alerts.slice(0, 20).map((a) => (
              <div
                key={a.id}
                className="px-4 py-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 hover:bg-slate-50"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <StatusPill
                      status={a.severity}
                      label={a.type.replace("_", " ")}
                      rule={
                        a.type === "shortage"
                          ? data.status_rules.shortage_count
                          : a.type === "missing_data"
                            ? data.status_rules.stock_value
                            : data.status_rules.expiry_risk
                      }
                    />
                    <span className="text-xs font-bold text-slate-900">{a.outlet_id}</span>
                    <span className="text-xs font-medium text-slate-800">{a.title}</span>
                  </div>
                  <div className="text-[11px] text-slate-500 mt-0.5">{a.detail}</div>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => onOpenOutletScreen(a.outlet_id, a.target_screen)}
                >
                  Open {a.target_screen === "orders" ? "Orders" : a.target_screen === "stock" ? "Stock" : "Today"} →
                </Button>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* 4. Read-Only Ingredient × Outlet Balance Matrix */}
      <section className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-2xs">
        <div className="px-4 py-3 border-b border-slate-100 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div>
            <h2 className="text-sm font-bold text-slate-900">
              Ingredient Balance Across Outlets (Read-Only)
            </h2>
            <p className="text-[11px] text-slate-500">
              Side-by-side shortages vs surplus (&gt;7d cover) or expiring batches (0–3d). No transfers in this phase.
            </p>
          </div>
          <div className="flex items-center gap-1 bg-slate-100 p-0.5 rounded-lg text-[11px] self-start sm:self-auto">
            <button
              type="button"
              onClick={() => setOnlyImbalanced(true)}
              className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${
                onlyImbalanced ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"
              }`}
            >
              Attention items
            </button>
            <button
              type="button"
              onClick={() => setOnlyImbalanced(false)}
              className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${
                !onlyImbalanced ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"
              }`}
            >
              All ({data.ingredient_matrix.length})
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-slate-600 text-left border-b border-slate-200">
              <tr>
                <th className="px-4 py-2.5 font-semibold sticky left-0 bg-slate-50">Ingredient</th>
                {data.outlets.map((o) => (
                  <th key={o.outlet_id} className="px-3 py-2.5 font-semibold whitespace-nowrap">
                    {o.outlet_id}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filteredIngredients.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-slate-500">
                    No shortages or expiring ingredients detected right now.
                  </td>
                </tr>
              ) : (
                filteredIngredients.map((row) => (
                  <tr key={row.ingredient_id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2.5 sticky left-0 bg-white">
                      <div className="font-semibold text-slate-900 whitespace-nowrap">
                        {row.ingredient_name}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        {row.is_imbalanced ? "Mixed: short & surplus/expiring" : row.unit}
                      </div>
                    </td>
                    {data.outlets.map((o) => {
                      const cell = row.outlets[o.outlet_id] ?? { status: "no_data", qty: 0, days_of_cover: null, near_expiry_qty: 0 };
                      const meta = CELL_STYLES[cell.status] ?? CELL_STYLES.no_data;
                      return (
                        <td key={o.outlet_id} className="px-3 py-2.5">
                          <span
                            className={`inline-block px-2 py-0.5 rounded border text-[10px] font-semibold whitespace-nowrap ${meta.cls}`}
                          >
                            {meta.label}
                          </span>
                          <div className="text-[10px] text-slate-600 mt-0.5 tabular-nums whitespace-nowrap">
                            {cell.status === "no_data"
                              ? "—"
                              : `${cell.qty} ${row.unit}${cell.days_of_cover !== null ? ` (${cell.days_of_cover}d)` : ""}`}
                          </div>
                        </td>
                      );
                    })}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* 5. 7-Day Trend Charts Per Outlet (Sales & Waste) */}
      <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-4 shadow-2xs">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div>
            <h2 className="text-sm font-bold text-slate-900">7-Day Sales &amp; Waste Trend</h2>
            <p className="text-[11px] text-slate-500">
              Sales chart uses synthetic daily history ({data.sales_history_window}); waste chart uses recorded ledger waste events.
            </p>
          </div>
          <div className="flex flex-wrap gap-1">
            {data.outlets.map((o) => (
              <button
                key={o.outlet_id}
                type="button"
                onClick={() => setChartOutletId(o.outlet_id)}
                className={`px-2.5 py-1 rounded-lg text-xs font-semibold border cursor-pointer transition ${
                  chartOutletId === o.outlet_id
                    ? "bg-slate-900 text-white border-slate-900"
                    : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
                }`}
              >
                {o.outlet_id}
              </button>
            ))}
          </div>
        </div>

        {activeChartOutlet && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="rounded-xl border border-slate-100 bg-slate-50/50 p-3">
              <div className="text-xs font-semibold text-slate-800 mb-2">
                {activeChartOutlet.outlet_id} · Daily Sales (₹, synthetic history)
              </div>
              <div className="h-56 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={activeChartOutlet.sales_7d_series}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="date" tickFormatter={shortDate} tick={{ fontSize: 11 }} />
                    <YAxis tick={{ fontSize: 11 }} />
                    <Tooltip formatter={(v) => [formatInr(Number(v)), "Sales"]} />
                    <Bar dataKey="revenue_inr" fill="#4f46e5" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>

            <div className="rounded-xl border border-slate-100 bg-slate-50/50 p-3">
              <div className="text-xs font-semibold text-slate-800 mb-2">
                {activeChartOutlet.outlet_id} · Daily Waste (₹, recorded events)
              </div>
              <div className="h-56 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={activeChartOutlet.waste_7d_series}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="date" tickFormatter={shortDate} tick={{ fontSize: 11 }} />
                    <YAxis tick={{ fontSize: 11 }} />
                    <Tooltip formatter={(v) => [formatInr(Number(v)), "Waste"]} />
                    <Bar dataKey="waste_cost_inr" fill="#e11d48" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>
        )}
      </section>

      {/* Owner-only Confirmation Modal for DEMO Town Seed */}
      {seedModalOpen && userRole === "owner" && (
        <div
          className="fixed inset-0 z-50 bg-slate-900/50 flex items-center justify-center p-4"
          onClick={() => !seeding && setSeedModalOpen(false)}
        >
          <div
            className="w-full max-w-md bg-white rounded-2xl border border-slate-200 shadow-xl p-5 space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div>
              <h3 className="text-base font-bold text-slate-900">Load DEMO Town Stock?</h3>
              <p className="text-xs text-slate-600 mt-1">
                This will <strong>first back up <code>ledger_v1.sqlite</code></strong>, then load clearly labelled{" "}
                <strong>DEMO</strong> stock profiles across all 5 outlets (<code>OUT01–OUT05</code>) with different
                surplus, shortage, and near-expiry situations.
              </p>
              <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg p-2.5 mt-2">
                It refuses to run if any real/non-demo stock exists. Display imbalances are NOT evidence that stock
                sharing reduces waste.
              </p>
            </div>

            <label className="flex items-start gap-2 text-xs text-slate-800 cursor-pointer">
              <input
                type="checkbox"
                checked={seedConfirmed}
                onChange={(e) => setSeedConfirmed(e.target.checked)}
                className="mt-0.5"
              />
              <span>I understand this loads synthetic DEMO stock data for display only.</span>
            </label>

            <div className="flex justify-end gap-2">
              <Button size="sm" variant="secondary" disabled={seeding} onClick={() => setSeedModalOpen(false)}>
                Cancel
              </Button>
              <Button size="sm" disabled={!seedConfirmed || seeding} onClick={() => void handleSeedDemo()}>
                {seeding ? "Seeding…" : "Back Up & Load DEMO"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
