import { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  type CafeActionsResponse,
  type CafeLiveResponse,
  type CafeMenuResponse,
  type ExpiryOffersResponse,
  type LedgerResponse,
  type SalesProgressResponse,
  type ShortageActionRow,
  type UserRole,
  createEmailDraft,
  formatInr,
  formatNum,
  getCafeActions,
  getCafeLive,
  getCafeMenu,
  getCafeSalesProgress,
  getExpiryOffers,
  getLedger,
  seedDemoLedger,
  uploadCafeCsv,
} from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { useToast } from "../components/ui/Toast";
import IntradayReplanPanel from "../components/IntradayReplanPanel";
import ConfidenceStrip from "../components/ConfidenceStrip";
import {
  TOOLTIPS,
  formatDayHeading,
  formatShortDate,
  friendlyError,
  riskLabel,
} from "../lib/labels";
import type { Screen } from "../App";

interface TodayPageProps {
  outletId: string;
  mode: "synthetic" | "uploaded";
  userRole: UserRole;
  refreshTick: number;
  onDataChanged: () => void;
  onModeChange: (m: "synthetic" | "uploaded") => void;
  onNavigate: (s: Screen) => void;
}

type TopAction =
  | { kind: "order"; key: string; row: ShortageActionRow }
  | { kind: "approve_draft"; key: string; draftId: string; ingredientName: string; qty: number; unit: string; cost: number; supplier: string }
  | { kind: "offer"; key: string; ingredientName: string; dishName: string; daysLeft: number; leftoverQty: number; unit: string; discountPct: number; savedInr: number };

export default function TodayPage({
  outletId,
  mode,
  userRole,
  refreshTick,
  onDataChanged,
  onModeChange,
  onNavigate,
}: TodayPageProps) {
  const canManage = userRole === "owner" || userRole === "manager";
  const isOwner = userRole === "owner";
  const { showToast } = useToast();
  const [live, setLive] = useState<CafeLiveResponse | null>(null);
  const [actions, setActions] = useState<CafeActionsResponse | null>(null);
  const [expiry, setExpiry] = useState<ExpiryOffersResponse | null>(null);
  const [ledger, setLedger] = useState<LedgerResponse | null>(null);
  const [menu, setMenu] = useState<CafeMenuResponse | null>(null);
  const [salesProgress, setSalesProgress] = useState<SalesProgressResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [seeding, setSeeding] = useState(false);
  const [showPrepSheet, setShowPrepSheet] = useState(false);
  const [subView, setSubView] = useState<"today" | "intraday">("today");

  async function loadAll() {
    setError(null);
    try {
      const [liveRes, actRes, expRes, ledRes, menuRes, progRes] = await Promise.all([
        getCafeLive(outletId, mode),
        getCafeActions(outletId, mode),
        getExpiryOffers(outletId, mode),
        getLedger(outletId),
        getCafeMenu(outletId, mode).catch(() => null),
        getCafeSalesProgress(outletId, mode).catch(() => null),
      ]);
      setLive(liveRes);
      setActions(actRes);
      setExpiry(expRes);
      setLedger(ledRes);
      setMenu(menuRes);
      setSalesProgress(progRes);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    setLoading(true);
    void loadAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [outletId, mode, refreshTick]);

  // Prevent background page double-scrollbar while the printable Prep Sheet overlay is open
  useEffect(() => {
    if (!showPrepSheet) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [showPrepSheet]);

  async function handleSeedDemo() {
    setSeeding(true);
    try {
      await seedDemoLedger(outletId);
      showToast("Demo stock loaded (3 days of sample sales applied).");
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setSeeding(false);
    }
  }

  async function handleDraftOrder(row: ShortageActionRow, actionKey: string) {
    setBusyKey(actionKey);
    try {
      await createEmailDraft({
        outlet_id: outletId,
        ingredient_id: row.ingredient_id,
        ingredient_name: row.ingredient_name,
        supplier_id: row.supplier_id,
        supplier_name: row.supplier_name,
        quantity: row.suggested_order_qty,
        unit: row.unit,
        unit_price: row.unit_price_inr,
        expected_arrival_date: row.expected_arrival_date,
        is_demo: true,
        note: "Drafted from Today's top actions",
      });
      showToast(
        `Draft order created for ${row.ingredient_name} (${formatNum(row.suggested_order_qty)} ${row.unit}).`,
        "success",
        { label: "Open Orders", onClick: () => onNavigate("orders") }
      );
      onDataChanged();
    } catch (err) {
      const msg = friendlyError(err);
      if (/open po|already exists|duplicate|409/i.test(msg)) {
        showToast(
          `An order for ${row.ingredient_name} is already open.`,
          "info",
          { label: "Open Orders", onClick: () => onNavigate("orders") }
        );
      } else {
        showToast(msg, "error");
      }
    } finally {
      setBusyKey(null);
    }
  }

  async function handleUpload(kind: "sales" | "stock" | "calendar", file: File | null) {
    if (!file) return;
    try {
      const text = await file.text();
      const res = await uploadCafeCsv(kind, file.name, text);
      const label = kind === "sales" ? "Sales" : kind === "stock" ? "Stock" : "Events";
      showToast(`${label} file uploaded (${String(res.rows_saved ?? 0)} rows saved).`);
      if (kind === "sales") onModeChange("uploaded");
      onDataChanged();
    } catch (err) {
      showToast(`Upload failed: ${friendlyError(err)}`, "error");
    }
  }

  if (error) {
    return (
      <EmptyState
        tone="danger"
        title="Couldn't load today's summary"
        description={error}
        action={<Button onClick={() => { setLoading(true); void loadAll(); }}>Try again</Button>}
      />
    );
  }

  if (loading || !live) {
    return <div className="py-12 text-center text-sm text-slate-500">Loading today's summary…</div>;
  }

  const stockReady = Boolean(actions?.ledger_initialized || live.ingredient_shortages.stock_available);

  // Build top 3 prioritized actions strictly from existing backend data
  const topActions: TopAction[] = [];

  if (actions?.ledger_initialized) {
    const sortedShortages = [...actions.actions_to_order].sort((a, b) => a.days_of_cover - b.days_of_cover);
    for (const row of sortedShortages) {
      if (topActions.length >= 3) break;
      topActions.push({ kind: "order", key: `order-${row.ingredient_id}`, row });
    }
  }

  if (topActions.length < 3) {
    const waitingDrafts = (ledger?.email_drafts ?? []).filter((d) => d.status === "draft");
    for (const d of waitingDrafts) {
      if (topActions.length >= 3) break;
      topActions.push({
        kind: "approve_draft",
        key: `draft-${d.draft_id}`,
        draftId: d.draft_id,
        ingredientName: d.ingredient_name,
        qty: d.quantity,
        unit: d.unit,
        cost: d.total_cost,
        supplier: d.supplier_name,
      });
    }
  }

  if (topActions.length < 3) {
    const pendingOffers = (expiry?.offers ?? []).filter(
      (o) => o.status === "proposed" && (o.action_type === "offer" || o.action_type === "use_first")
    );
    for (const o of pendingOffers) {
      if (topActions.length >= 3) break;
      topActions.push({
        kind: "offer",
        key: `offer-${o.offer_id}`,
        ingredientName: o.ingredient_name,
        dishName: o.dish_name,
        daysLeft: o.days_left,
        leftoverQty: o.leftover_qty,
        unit: o.unit,
        discountPct: o.discount_pct,
        savedInr: o.estimated_rupees_saved_inr,
      });
    }
  }

  const totalActionCount =
    (actions?.ledger_initialized ? actions.actions_to_order.length : 0) +
    (ledger?.email_drafts ?? []).filter((d) => d.status === "draft").length +
    (expiry?.offers ?? []).filter((o) => o.status === "proposed" && o.action_type !== "review").length;

  const weatherToday = live.seven_day_series[0];
  const useFirstBatches = (ledger?.balances ?? [])
    .flatMap((b) =>
      (b.batches ?? [])
        .filter((bt) => bt.status === "use_first")
        .map((bt) => ({ ...bt, ingredient_name: b.ingredient_name }))
    )
    .sort((a, b) => a.expiry_date.localeCompare(b.expiry_date));
  const deliveriesDueToday = (ledger?.email_drafts ?? []).filter(
    (d) =>
      (d.status === "approved" || d.status === "sent") &&
      d.expected_arrival_date <= live.meta.today
  );
  const headline = !stockReady
    ? "Load stock data to see what needs ordering today"
    : totalActionCount === 0
    ? "All caught up — stock looks healthy today"
    : totalActionCount === 1
    ? "1 item needs your attention today"
    : `${totalActionCount} items need your attention today`;

  const chartData = live.seven_day_series.map((d) => ({
    date: formatShortDate(d.date),
    Low: Math.round(d.units_p10),
    Expected: Math.round(d.units_p50),
    High: Math.round(d.units_p90),
  }));

  return (
    <div className="space-y-5">
      {/* Headline */}
      <header className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-medium text-indigo-700" data-testid="today-date-heading">
            {live.meta.is_stale
              ? `Forecast date: ${formatDayHeading(live.meta.today)} (stale — today is ${formatDayHeading(live.meta.system_today ?? new Date().toISOString().slice(0, 10))})`
              : formatDayHeading(live.meta.today)}
            {weatherToday ? ` · ${weatherToday.weather_condition}, ${Math.round(weatherToday.temperature_c)}°C` : ""}
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <div className="inline-flex bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setSubView("today")}
                className={`px-3 py-1 rounded-md font-medium cursor-pointer ${subView === "today" ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"}`}
              >
                Today Plan
              </button>
              <button
                type="button"
                onClick={() => setSubView("intraday")}
                className={`px-3 py-1 rounded-md font-medium cursor-pointer ${subView === "intraday" ? "bg-white text-indigo-800 shadow-2xs" : "text-slate-600"}`}
              >
                Intraday Replan
              </button>
            </div>
            {subView === "today" && (
              <Button size="sm" variant="secondary" onClick={() => setShowPrepSheet(true)}>
                Print prep sheet
              </Button>
            )}
          </div>
        </div>
      </header>
      {subView === "intraday" ? (
        <IntradayReplanPanel
          outletId={outletId}
          mode={mode}
          userRole={userRole}
          onNavigate={onNavigate}
        />
      ) : (
        <>
        <section className="space-y-2">
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900">
          {headline}
        </h1>
        <p className="text-sm text-slate-600 flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>
            Expected today:{" "}
            <strong className="text-slate-900 tabular-nums">{Math.round(live.today_totals.units_p50)} plates</strong>{" "}
            <span className="tabular-nums">({formatInr(live.today_totals.revenue_p50_inr)})</span>
          </span>
          <InfoTooltip text={TOOLTIPS.demandRange} label="About the sales range" />
          <span className="text-slate-300">·</span>
          <span className="text-xs text-slate-500">
            Range: {Math.round(live.today_totals.units_p10)}–{Math.round(live.today_totals.units_p90)} plates
          </span>
        </p>
        <ConfidenceStrip outletId={outletId} mode={mode} showCriticalRatio />

        {menu?.offer_comparison.has_approved_offers && (
          <div className="space-y-3 pt-1">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              <div className="rounded-xl bg-white border border-slate-200 px-4 py-3 shadow-xs">
                <div className="text-[11px] font-medium text-slate-500">Normal forecast (unchanged)</div>
                <div className="text-sm sm:text-base font-bold text-slate-900 tabular-nums mt-0.5">
                  {formatNum(live.today_totals.units_p50, 0)} plates · {formatInr(live.today_totals.revenue_p50_inr)}
                </div>
              </div>
              <div className="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-3 shadow-xs">
                <div className="text-[11px] font-medium text-emerald-800 flex items-center gap-1.5">
                  <span>
                    With approved offer ({menu.offer_comparison.approved_offer_count}) — assumption
                  </span>
                  <InfoTooltip text={menu.offer_comparison.assumption_label} label="About offer assumption" />
                </div>
                <div className="text-sm sm:text-base font-bold text-emerald-950 tabular-nums mt-0.5">
                  {formatNum(menu.offer_comparison.with_offer_units_p50, 0)} plates (
                  {menu.offer_comparison.delta_units >= 0 ? "+" : ""}
                  {formatNum(menu.offer_comparison.delta_units, 1)}) ·{" "}
                  {formatInr(menu.offer_comparison.with_offer_revenue_p50_inr)} (
                  {menu.offer_comparison.delta_revenue_inr >= 0 ? "+" : ""}
                  {formatInr(menu.offer_comparison.delta_revenue_inr)})
                </div>
              </div>
            </div>

            {menu.active_offers && menu.active_offers.length > 0 && (
              <section className="rounded-xl bg-white border border-emerald-200 p-4 shadow-xs space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-emerald-900">
                    Active offers ({menu.active_offers.length})
                  </h2>
                  <button
                    type="button"
                    onClick={() => onNavigate("menu")}
                    className="text-xs font-medium text-indigo-700 hover:underline cursor-pointer"
                  >
                    Open Menu →
                  </button>
                </div>
                <div className="space-y-2">
                  {menu.active_offers.map((off) => (
                    <div
                      key={off.offer_id}
                      className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 rounded-lg bg-emerald-50/70 border border-emerald-100 px-3 py-2.5 text-xs"
                    >
                      <div className="space-y-0.5 min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold text-slate-900">{off.dish_name}</span>
                          <Badge tone="success">{off.customer_label}</Badge>
                          <span className="text-slate-400 line-through tabular-nums">
                            {formatInr(off.original_price_inr)}
                          </span>
                          <span className="font-bold text-emerald-700 tabular-nums">
                            {formatInr(off.new_price_inr)}
                          </span>
                          <span className="text-slate-500">
                            · Valid until {formatShortDate(off.valid_until)}
                          </span>
                        </div>
                        <div className="text-[11px] text-emerald-900/80">
                          {off.batch_label ? `Batch ${off.batch_label} · ` : ""}
                          {off.reason_ingredient}
                          {off.batch_qty ? ` (${formatNum(off.batch_qty, 1)})` : ""} ({off.days_left}d left) · assumed +{off.assumed_uplift_pct}% uplift
                        </div>
                      </div>
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          if (navigator.clipboard && navigator.clipboard.writeText) {
                            void navigator.clipboard.writeText(off.customer_message).then(
                              () => showToast("Customer message copied."),
                              () => showToast("Could not copy automatically.", "error")
                            );
                          } else {
                            showToast("Open Menu to copy customer message.", "info");
                          }
                        }}
                        className="sm:shrink-0 w-full sm:w-auto"
                      >
                        Copy message
                      </Button>
                    </div>
                  ))}
                </div>
              </section>
            )}
          </div>
        )}
      </section>

      {/* Compact Sold-So-Far-Today vs Full-Day Forecast Card */}
      {salesProgress && (
        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-600">
                Sold so far today vs full-day forecast
              </h2>
              <Badge tone="success">Real served/billed QR orders</Badge>
            </div>
            <div className="text-xs text-slate-600 tabular-nums">
              <strong className="text-slate-900">{salesProgress.sold_units_so_far}</strong>
              {" / "}
              {Math.round(salesProgress.forecast_units_p50)} plates
              {salesProgress.pct_of_full_day_units !== null ? ` (${formatNum(salesProgress.pct_of_full_day_units, 1)}%)` : ""}
              {" · "}
              <strong className="text-slate-900">{formatInr(salesProgress.sold_net_revenue_inr)}</strong>
              {" / "}
              {formatInr(salesProgress.forecast_revenue_p50_inr)}
            </div>
          </div>

          <div className="relative h-3 rounded-full bg-slate-100 overflow-visible border border-slate-200/80">
            <div
              className="h-full rounded-full bg-emerald-600 transition-all"
              style={{
                width: `${Math.min(100, Math.max(0, salesProgress.pct_of_full_day_units ?? 0))}%`,
              }}
            />
            {salesProgress.show_pace && salesProgress.assumed_pace_pct_by_now !== null && (
              <div
                title={`Assumed pace by now: ${salesProgress.assumed_pace_pct_by_now}% (assumed curve ${salesProgress.curve_hours})`}
                className="absolute -top-1 -bottom-1 w-0.5 bg-slate-900"
                style={{ left: `${Math.min(100, Math.max(0, salesProgress.assumed_pace_pct_by_now))}%` }}
              />
            )}
          </div>

          <div className="text-[11px] text-slate-500 space-y-1">
            <p>
              {salesProgress.real_order_count_today === 0
                ? "No served or billed QR orders recorded today yet."
                : `${salesProgress.real_order_count_today} served/billed order${salesProgress.real_order_count_today === 1 ? "" : "s"} counted (excludes cancelled orders).`}
              {salesProgress.open_orders_count > 0
                ? ` ${salesProgress.open_orders_count} open order${salesProgress.open_orders_count === 1 ? "" : "s"} (${salesProgress.open_orders_units} plates) still in kitchen.`
                : ""}
            </p>
            {salesProgress.show_pace && salesProgress.pace_note && (
              <p className="text-slate-700 font-medium">{salesProgress.pace_note}</p>
            )}
          </div>
        </section>
      )}

      {/* Compact stale-data notice */}
      {live.meta.is_stale && (
        <div
          data-testid="stale-data-banner"
          className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-950 flex flex-wrap items-center justify-between gap-2"
        >
          <span>
            <strong>Stale data:</strong>{" "}
            {live.meta.stale_message ||
              `Forecast uses data through ${formatShortDate(live.meta.max_sales_date)}; today is ${formatShortDate(live.meta.system_today ?? new Date().toISOString().slice(0, 10))}. Upload sales or refresh the data.`}
          </span>
          <label className="cursor-pointer font-semibold underline underline-offset-2 text-amber-900 shrink-0">
            Upload sales CSV
            <input
              type="file"
              accept=".csv"
              className="hidden"
              onChange={(e) => handleUpload("sales", e.target.files?.[0] ?? null)}
            />
          </label>
        </div>
      )}

      {/* Top 3 Actions */}
      <section className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
            {stockReady ? "Top actions" : "Get started"}
          </h2>
          {stockReady && totalActionCount > 3 && (
            <button
              type="button"
              onClick={() => onNavigate("orders")}
              className="text-xs font-medium text-indigo-700 hover:underline cursor-pointer"
            >
              See all {totalActionCount} →
            </button>
          )}
        </div>

        {!stockReady ? (
          <EmptyState
            tone="amber"
            title="No stock count loaded yet"
            description="Load sample stock to try ordering, expiring stock offers, and stock tracking right away — or upload your own stock CSV."
            action={
              isOwner ? (
                <>
                  <Button onClick={handleSeedDemo} disabled={seeding}>
                    {seeding ? "Loading…" : "Load demo data"}
                  </Button>
                  <label className="inline-flex items-center justify-center px-4 py-2 rounded-lg text-sm font-medium bg-white border border-slate-300 text-slate-800 hover:bg-slate-50 min-h-[44px] sm:min-h-[38px] cursor-pointer">
                    Upload stock CSV
                    <input
                      type="file"
                      accept=".csv"
                      className="hidden"
                      onChange={(e) => handleUpload("stock", e.target.files?.[0] ?? null)}
                    />
                  </label>
                </>
              ) : canManage ? (
                <label className="inline-flex items-center justify-center px-4 py-2 rounded-lg text-sm font-medium bg-white border border-slate-300 text-slate-800 hover:bg-slate-50 min-h-[44px] sm:min-h-[38px] cursor-pointer">
                  Upload stock CSV
                  <input
                    type="file"
                    accept=".csv"
                    className="hidden"
                    onChange={(e) => handleUpload("stock", e.target.files?.[0] ?? null)}
                  />
                </label>
              ) : undefined
            }
          />
        ) : topActions.length === 0 ? (
          <EmptyState
            tone="success"
            title="Nothing urgent right now"
            description="All tracked ingredients look healthy and no orders are waiting for approval."
            action={
              <Button variant="secondary" size="sm" onClick={() => onNavigate("stock")}>
                Check stock
              </Button>
            }
          />
        ) : (
          <div className="space-y-2.5">
            {topActions.map((item) => {
              if (item.kind === "order") {
                const r = item.row;
                const risk = riskLabel(r.risk_class);
                return (
                  <div
                    key={item.key}
                    className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
                  >
                    <div className="space-y-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-slate-900">
                          {r.ingredient_name} is running low
                        </span>
                        <Badge tone={risk.tone}>{risk.label}</Badge>
                      </div>
                      <p className="text-xs text-slate-600">
                        ~{formatNum(r.days_of_cover, 1)} days left · Order{" "}
                        <strong className="text-slate-900 tabular-nums">
                          {formatNum(r.suggested_order_qty)} {r.unit}
                        </strong>{" "}
                        from {r.supplier_name} ({formatInr(r.estimated_po_cost_inr)}, arrives{" "}
                        {formatShortDate(r.expected_arrival_date)})
                      </p>
                    </div>
                    {canManage ? (
                      <Button
                        onClick={() => handleDraftOrder(r, item.key)}
                        disabled={busyKey === item.key}
                        className="sm:shrink-0 w-full sm:w-auto"
                      >
                        {busyKey === item.key ? "Drafting…" : "Draft order email"}
                      </Button>
                    ) : (
                      <Badge tone="amber">Manager orders</Badge>
                    )}
                  </div>
                );
              }

              if (item.kind === "approve_draft") {
                return (
                  <div
                    key={item.key}
                    className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
                  >
                    <div className="space-y-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-slate-900">
                          Order waiting for approval: {item.ingredientName}
                        </span>
                        <Badge tone="amber">Waiting approval</Badge>
                      </div>
                      <p className="text-xs text-slate-600">
                        {formatNum(item.qty)} {item.unit} from {item.supplier} · {formatInr(item.cost)}
                      </p>
                    </div>
                    <Button
                      variant="secondary"
                      onClick={() => onNavigate("orders")}
                      className="sm:shrink-0 w-full sm:w-auto"
                    >
                      Review order
                    </Button>
                  </div>
                );
              }

              return (
                <div
                  key={item.key}
                  className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
                >
                  <div className="space-y-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-slate-900">
                        {item.ingredientName} expires in {item.daysLeft}d
                      </span>
                      <Badge tone="amber">Expiring soon</Badge>
                    </div>
                    <p className="text-xs text-slate-600">
                      {formatNum(item.leftoverQty)} {item.unit} leftover · Try {item.discountPct}% off{" "}
                      {item.dishName}
                      {item.savedInr > 0 ? ` (est. +${formatInr(item.savedInr)})` : ""}
                    </p>
                  </div>
                  <Button
                    variant="secondary"
                    onClick={() => onNavigate("stock")}
                    className="sm:shrink-0 w-full sm:w-auto"
                  >
                    Review offer
                  </Button>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Collapsed Details */}
      <div className="space-y-2.5 pt-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
          More details
        </h2>

        <Collapsible
          title="7-day sales outlook"
          subtitle={`Expected plates from ${formatShortDate(live.seven_day_series[0]?.date)} to ${formatShortDate(live.seven_day_series[live.seven_day_series.length - 1]?.date)}`}
        >
          <div className="h-64 mt-2">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="Low" fill="#cbd5e1" radius={[3, 3, 0, 0]} />
                <Bar dataKey="Expected" fill="#0f172a" radius={[3, 3, 0, 0]} />
                <Bar dataKey="High" fill="#6366f1" radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <p className="text-[11px] text-slate-500 mt-2">
            {live.meta.weather.is_live_weather
              ? `Using live weather forecast for ${live.meta.weather.location}.`
              : "Using typical monthly weather as a fallback."}
          </p>
        </Collapsible>

        <Collapsible
          title="Today's dish forecast"
          subtitle={`${live.today_dishes.length} dishes · Expected ${formatInr(live.today_totals.revenue_p50_inr)}`}
        >
          <div className="overflow-x-auto mt-2">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-2 pr-2">Dish</th>
                  <th className="py-2 px-2 text-right">Low</th>
                  <th className="py-2 px-2 text-right">Expected</th>
                  <th className="py-2 px-2 text-right">High</th>
                  <th className="py-2 pl-2 text-right">Est. sales</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {live.today_dishes.map((d) => (
                  <tr key={d.menu_item_id} className="hover:bg-slate-50">
                    <td className="py-2 pr-2 font-medium text-slate-900">{d.menu_item_name}</td>
                    <td className="py-2 px-2 text-right tabular-nums text-slate-500">{formatNum(d.p10, 0)}</td>
                    <td className="py-2 px-2 text-right tabular-nums font-semibold text-slate-900">{formatNum(d.p50, 0)}</td>
                    <td className="py-2 px-2 text-right tabular-nums text-slate-500">{formatNum(d.p90, 0)}</td>
                    <td className="py-2 pl-2 text-right tabular-nums">{formatInr(d.revenue_p50_inr)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Collapsible>

        <Collapsible
          title="Prep list for today"
          subtitle={`${live.prep_list.ingredients.length} ingredients based on standard recipes`}
        >
          <div className="overflow-x-auto mt-2">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-2 pr-2">Ingredient</th>
                  <th className="py-2 px-2 text-right">Expected need</th>
                  <th className="py-2 pl-2 text-right">High-day buffer</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {live.prep_list.ingredients.map((ing) => (
                  <tr key={ing.ingredient_id} className="hover:bg-slate-50">
                    <td className="py-2 pr-2 font-medium text-slate-900">{ing.ingredient_name}</td>
                    <td className="py-2 px-2 text-right tabular-nums font-semibold">
                      {formatNum(ing.need_p50)} {ing.unit}
                    </td>
                    <td className="py-2 pl-2 text-right tabular-nums text-slate-500">
                      {formatNum(ing.need_p90)} {ing.unit}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Collapsible>

        <Collapsible
          title="Upload sales, stock, or events file"
          subtitle="Use your own CSV files instead of sample data"
        >
          <div className="mt-2 flex flex-wrap gap-2">
            <label className="inline-flex items-center px-3 py-2 rounded-lg border border-slate-300 bg-slate-50 hover:bg-slate-100 text-xs font-medium cursor-pointer">
              Sales CSV
              <input type="file" accept=".csv" className="hidden" onChange={(e) => handleUpload("sales", e.target.files?.[0] ?? null)} />
            </label>
            <label className="inline-flex items-center px-3 py-2 rounded-lg border border-slate-300 bg-slate-50 hover:bg-slate-100 text-xs font-medium cursor-pointer">
              Current stock CSV
              <input type="file" accept=".csv" className="hidden" onChange={(e) => handleUpload("stock", e.target.files?.[0] ?? null)} />
            </label>
            <label className="inline-flex items-center px-3 py-2 rounded-lg border border-slate-300 bg-slate-50 hover:bg-slate-100 text-xs font-medium cursor-pointer">
              Events / promos CSV (optional)
              <input type="file" accept=".csv" className="hidden" onChange={(e) => handleUpload("calendar", e.target.files?.[0] ?? null)} />
            </label>
          </div>
          <p className="text-[11px] text-slate-500 mt-2">
            Uploaded sales are kept separate from demo data and update stock automatically once per day.
          </p>
        </Collapsible>
      </div>

      {/* Printable Morning Kitchen Prep & Fridge Pull Sheet */}
      {showPrepSheet && (
        <div className="fixed inset-0 z-50 bg-white overflow-y-auto p-6 sm:p-10">
          <div className="max-w-4xl mx-auto space-y-6">
            <div className="no-print flex items-center justify-between gap-2 pb-3 border-b border-slate-200">
              <div className="text-sm font-semibold text-slate-900">Morning Kitchen Prep &amp; Pull Sheet</div>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => window.print()}>Print</Button>
                <Button size="sm" variant="secondary" onClick={() => setShowPrepSheet(false)}>Close</Button>
              </div>
            </div>

            <div className="border-b border-slate-300 pb-3">
              <h2 className="text-2xl font-bold text-slate-900">Kitchen Prep Sheet — {outletId}</h2>
              <p className="text-xs text-slate-600 mt-0.5">
                {formatDayHeading(live.meta.today)} · Expected {Math.round(live.today_totals.units_p50)} plates
              </p>
            </div>

            <section className="space-y-2">
              <h3 className="text-sm font-bold uppercase tracking-wider text-amber-900">
                1. Pull from fridge first (use-first batches)
              </h3>
              {useFirstBatches.length === 0 ? (
                <p className="text-xs text-slate-500">No near-expiry batches to prioritize today (expired batches excluded).</p>
              ) : (
                <table className="w-full text-xs border border-amber-200">
                  <thead className="bg-amber-50 text-left text-amber-950 border-b border-amber-200">
                    <tr>
                      <th className="py-1.5 px-2.5">Batch ID</th>
                      <th className="py-1.5 px-2.5">Ingredient</th>
                      <th className="py-1.5 px-2.5 text-right">Qty</th>
                      <th className="py-1.5 px-2.5">Expires</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-amber-100">
                    {useFirstBatches.map((bt) => (
                      <tr key={bt.batch_id}>
                        <td className="py-1.5 px-2.5 font-mono font-semibold">{bt.batch_label}</td>
                        <td className="py-1.5 px-2.5">{bt.ingredient_name}</td>
                        <td className="py-1.5 px-2.5 text-right tabular-nums">{formatNum(bt.remaining_qty)} {bt.unit}</td>
                        <td className="py-1.5 px-2.5 tabular-nums">
                          {formatShortDate(bt.expiry_date)} ({bt.days_left === 0 ? "today" : `${bt.days_left}d left`})
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-bold uppercase tracking-wider text-slate-900">
                2. Ingredient prep quantities
              </h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-8 text-xs">
                {live.prep_list.ingredients.map((ing) => (
                  <div key={ing.ingredient_id} className="flex justify-between py-1 border-b border-slate-100">
                    <span className="font-medium">{ing.ingredient_name}</span>
                    <span className="tabular-nums">
                      <strong>{formatNum(ing.need_p50)} {ing.unit}</strong>{" "}
                      <span className="text-slate-400">(high: {formatNum(ing.need_p90)})</span>
                    </span>
                  </div>
                ))}
              </div>
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-bold uppercase tracking-wider text-slate-900">
                3. Expected deliveries today
              </h3>
              {deliveriesDueToday.length === 0 ? (
                <p className="text-xs text-slate-500">No approved deliveries due today.</p>
              ) : (
                <ul className="space-y-1 text-xs">
                  {deliveriesDueToday.map((d) => (
                    <li key={d.draft_id} className="flex justify-between py-1 border-b border-slate-100">
                      <span><strong>{d.ingredient_name}</strong> — {formatNum(d.quantity)} {d.unit} ({d.supplier_name})</span>
                      <span className="text-slate-500 capitalize">{d.status}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </div>
      )}
        </>
      )}
    </div>
  );
}
