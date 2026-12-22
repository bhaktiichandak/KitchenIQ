import { Fragment, useCallback, useEffect, useState } from "react";
import {
  type ExpiryOfferRow,
  type ExpiryOffersResponse,
  type LedgerResponse,
  type UserRole,
  decideExpiryOffer,
  formatInr,
  formatNum,
  getExpiryOffers,
  getLedger,
  postLedgerEvent,
  seedDemoLedger,
  uploadCafeCsv,
} from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { useToast } from "../components/ui/Toast";
import {
  OFFER_ACTION_LABELS,
  TOOLTIPS,
  eventTypeLabel,
  formatShortDate,
  friendlyError,
} from "../lib/labels";

interface StockPageProps {
  outletId: string;
  mode: "synthetic" | "uploaded";
  userRole: UserRole;
  refreshTick: number;
  onDataChanged: () => void;
  onModeChange: (m: "synthetic" | "uploaded") => void;
}

export default function StockPage({
  outletId,
  mode,
  userRole,
  refreshTick,
  onDataChanged,
  onModeChange,
}: StockPageProps) {
  const canManage = userRole === "owner" || userRole === "manager";
  const isOwner = userRole === "owner";
  const { showToast } = useToast();
  const [ledger, setLedger] = useState<LedgerResponse | null>(null);
  const [expiry, setExpiry] = useState<ExpiryOffersResponse | null>(null);
  const [selectedIng, setSelectedIng] = useState("ING017");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "ordered" | "expiring">("all");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [seeding, setSeeding] = useState(false);

  // Panels
  const [showEventForm, setShowEventForm] = useState(false);
  const [showUpload, setShowUpload] = useState(false);
  const [expandedIng, setExpandedIng] = useState<string | null>(null);
  const [expandedOfferMath, setExpandedOfferMath] = useState<string | null>(null);

  // Stock update form
  const [eventType, setEventType] = useState<"physical_count_correction" | "opening_count" | "delivery" | "waste">("physical_count_correction");
  const [eventDate, setEventDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [ingId, setIngId] = useState("ING017");
  const [qty, setQty] = useState("");
  const [expiryDate, setExpiryDate] = useState("");
  const [note, setNote] = useState("");
  const [savingEvent, setSavingEvent] = useState(false);

  // Expiry offer decision
  const [activeOffer, setActiveOffer] = useState<{ row: ExpiryOfferRow; action: "approve" | "reject" } | null>(null);
  const [offerReason, setOfferReason] = useState("Reviewed expiring batch");
  const [savingOffer, setSavingOffer] = useState(false);

  const load = useCallback(async (reconcileId = selectedIng) => {
    setError(null);
    try {
      const [ledRes, expRes] = await Promise.all([
        getLedger(outletId, reconcileId),
        getExpiryOffers(outletId, mode),
      ]);
      setLedger(ledRes);
      setExpiry(expRes);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setLoading(false);
    }
  }, [outletId, mode, selectedIng]);

  useEffect(() => {
    setLoading(true);
    void load(selectedIng);
  }, [load, refreshTick, selectedIng]);

  async function handleSeed() {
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

  async function handleRecordEvent(e: React.FormEvent) {
    e.preventDefault();
    setSavingEvent(true);
    try {
      const ingName = ledger?.balances.find((b) => b.ingredient_id === ingId)?.ingredient_name ?? ingId;
      await postLedgerEvent({
        event_type: eventType,
        event_date: eventDate,
        outlet_id: outletId,
        ingredient_id: ingId,
        qty: Number(qty),
        expiry_date: expiryDate || null,
        note,
      });
      showToast(`${eventTypeLabel(eventType)} saved for ${ingName}.`);
      setQty("");
      setNote("");
      setShowEventForm(false);
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setSavingEvent(false);
    }
  }

  async function handleOfferDecision(e: React.FormEvent) {
    e.preventDefault();
    if (!activeOffer) return;
    setSavingOffer(true);
    try {
      await decideExpiryOffer(
        activeOffer.row.offer_id,
        activeOffer.action,
        offerReason.trim() || "Reviewed in Stock"
      );
      showToast(
        activeOffer.action === "approve"
          ? `Offer approved for ${activeOffer.row.ingredient_name}.`
          : `Offer rejected for ${activeOffer.row.ingredient_name}.`
      );
      setActiveOffer(null);
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setSavingOffer(false);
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
        title="Couldn't load stock"
        description={error}
        action={<Button onClick={() => { setLoading(true); void load(); }}>Try again</Button>}
      />
    );
  }

  if (loading || !ledger) {
    return <div className="py-12 text-center text-sm text-slate-500">Loading stock…</div>;
  }

  const todayIso = new Date().toISOString().slice(0, 10);
  const daysUntil = (iso: string | null) => {
    if (!iso) return null;
    const diff = (new Date(iso).getTime() - new Date(todayIso).getTime()) / 86400000;
    return Math.ceil(diff);
  };

  const balances = ledger.balances.filter((b) => {
    const q = search.trim().toLowerCase();
    if (q && !b.ingredient_name.toLowerCase().includes(q) && !b.ingredient_id.toLowerCase().includes(q)) {
      return false;
    }
    if (statusFilter === "ordered") return b.on_order_qty > 0;
    if (statusFilter === "expiring") {
      const dl = daysUntil(b.earliest_expiry_date);
      return dl !== null && dl <= 3;
    }
    return true;
  });

  const rec = ledger.worked_example_reconciliation;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 flex items-center gap-2">
            Stock
            <InfoTooltip text={TOOLTIPS.oldestFirst} label="How stock is counted" />
          </h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Estimated on hand using oldest stock first, updated automatically from sales.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {ledger.has_stock_data && (
            <>
              <Button size="sm" onClick={() => { setShowEventForm((v) => !v); setShowUpload(false); }}>
                + Update stock
              </Button>
              {canManage && (
                <Button size="sm" variant="secondary" onClick={() => { setShowUpload((v) => !v); setShowEventForm(false); }}>
                  Upload CSV
                </Button>
              )}
            </>
          )}
          {!ledger.has_stock_data && isOwner && (
            <Button onClick={handleSeed} disabled={seeding}>
              {seeding ? "Loading…" : "Load demo data"}
            </Button>
          )}
        </div>
      </header>

      {/* Update Stock Form */}
      {showEventForm && (
        <form onSubmit={handleRecordEvent} className="bg-white rounded-xl border border-indigo-200 p-4 shadow-xs space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Record a stock change</h2>
            <Button size="sm" variant="ghost" onClick={() => setShowEventForm(false)}>Close</Button>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 text-xs">
            <label className="block">
              <span className="font-medium text-slate-700">Type</span>
              <select
                value={eventType}
                onChange={(e) => setEventType(e.target.value as typeof eventType)}
                className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
              >
                <option value="physical_count_correction">Stock count</option>
                <option value="delivery">Delivery received</option>
                <option value="waste">Waste / spoiled</option>
                {canManage && <option value="opening_count">Starting count</option>}
              </select>
            </label>
            <label className="block">
              <span className="font-medium text-slate-700">Ingredient</span>
              <select
                value={ingId}
                onChange={(e) => setIngId(e.target.value)}
                className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
              >
                {ledger.balances.map((b) => (
                  <option key={b.ingredient_id} value={b.ingredient_id}>
                    {b.ingredient_name} ({b.unit})
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="font-medium text-slate-700">Quantity</span>
              <input
                type="number"
                step="0.01"
                min="0"
                required
                value={qty}
                onChange={(e) => setQty(e.target.value)}
                placeholder="e.g. 12.5"
                className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
              />
            </label>
            <label className="block">
              <span className="font-medium text-slate-700">Date</span>
              <input
                type="date"
                required
                value={eventDate}
                onChange={(e) => setEventDate(e.target.value)}
                className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
              />
            </label>
            <label className="block">
              <span className="font-medium text-slate-700">Expiry date (optional)</span>
              <input
                type="date"
                value={expiryDate}
                onChange={(e) => setExpiryDate(e.target.value)}
                className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
              />
            </label>
            <label className="block">
              <span className="font-medium text-slate-700">Note (optional)</span>
              <input
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="e.g. Morning shelf count"
                className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
              />
            </label>
          </div>
          <div className="flex gap-2">
            <Button type="submit" disabled={savingEvent}>
              {savingEvent ? "Saving…" : "Save update"}
            </Button>
            <Button variant="secondary" onClick={() => setShowEventForm(false)}>
              Cancel
            </Button>
          </div>
        </form>
      )}

      {/* Upload CSV Panel */}
      {showUpload && (
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Upload CSV files</h2>
            <Button size="sm" variant="ghost" onClick={() => setShowUpload(false)}>Close</Button>
          </div>
          <p className="text-xs text-slate-600">
            Sales files update stock automatically once per day. Demo data is kept separate.
          </p>
          <div className="flex flex-wrap gap-2">
            <label className="inline-flex items-center px-3 py-2 rounded-lg border border-slate-300 bg-slate-50 hover:bg-slate-100 text-xs font-medium cursor-pointer">
              Sales CSV
              <input type="file" accept=".csv" className="hidden" onChange={(e) => handleUpload("sales", e.target.files?.[0] ?? null)} />
            </label>
            <label className="inline-flex items-center px-3 py-2 rounded-lg border border-slate-300 bg-slate-50 hover:bg-slate-100 text-xs font-medium cursor-pointer">
              Current stock CSV
              <input type="file" accept=".csv" className="hidden" onChange={(e) => handleUpload("stock", e.target.files?.[0] ?? null)} />
            </label>
            <label className="inline-flex items-center px-3 py-2 rounded-lg border border-slate-300 bg-slate-50 hover:bg-slate-100 text-xs font-medium cursor-pointer">
              Events / promos CSV
              <input type="file" accept=".csv" className="hidden" onChange={(e) => handleUpload("calendar", e.target.files?.[0] ?? null)} />
            </label>
          </div>
        </div>
      )}

      {!ledger.has_stock_data ? (
        <EmptyState
          tone="amber"
          title="No stock count recorded yet"
          description="Load sample stock to see 3 days of automatic sales usage, low-stock alerts, expiring items, and a pre-expired batch excluded from use."
          action={
            isOwner ? (
              <>
                <Button onClick={handleSeed} disabled={seeding}>
                  {seeding ? "Loading…" : "Load demo data"}
                </Button>
                <Button variant="secondary" onClick={() => setShowUpload(true)}>
                  Upload stock CSV
                </Button>
              </>
            ) : canManage ? (
              <Button variant="secondary" onClick={() => setShowUpload(true)}>
                Upload stock CSV
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          {/* Expiring Soon Offers */}
          {expiry && (expiry.offers.length > 0 || expiry.expired_excluded_count > 0) && (
            <section className="space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
                  Expiring soon (within 3 days)
                  <InfoTooltip text={TOOLTIPS.offerMath} label="How offer savings work" />
                </h2>
                {expiry.expired_excluded_count > 0 && (
                  <Badge tone="danger">
                    {expiry.expired_excluded_count} expired excluded — do not use
                  </Badge>
                )}
              </div>

              {activeOffer && (
                <form
                  onSubmit={handleOfferDecision}
                  className="rounded-xl border-2 border-indigo-500 bg-indigo-50/60 p-4 space-y-3"
                >
                  <div className="text-sm font-semibold text-slate-900">
                    {activeOffer.action === "approve" ? "Approve offer" : "Reject offer"}: {activeOffer.row.ingredient_name}
                  </div>
                  <label className="block text-xs">
                    <span className="font-medium text-slate-700">Short reason (recorded under your signed-in account)</span>
                    <input
                      required
                      value={offerReason}
                      onChange={(e) => setOfferReason(e.target.value)}
                      className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
                    />
                  </label>
                  <div className="flex gap-2">
                    <Button
                      type="submit"
                      variant={activeOffer.action === "approve" ? "success" : "danger"}
                      disabled={savingOffer}
                    >
                      {activeOffer.action === "approve" ? "Confirm approve" : "Confirm reject"}
                    </Button>
                    <Button variant="secondary" onClick={() => setActiveOffer(null)}>Cancel</Button>
                  </div>
                </form>
              )}

              <div className="space-y-2.5">
                {expiry.offers.map((o) => {
                  const tag = OFFER_ACTION_LABELS[o.action_type] ?? { label: o.action_type, tone: "neutral" as const };
                  const showMath = expandedOfferMath === o.offer_id;
                  return (
                    <div
                      key={o.offer_id}
                      className="bg-white rounded-xl border border-amber-200 p-4 shadow-xs space-y-2.5"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="space-y-1 min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {o.ingredient_name} — {formatNum(o.leftover_qty)} {o.unit} leftover
                            </span>
                            <Badge tone={tag.tone}>{tag.label}</Badge>
                            <span className="text-xs text-slate-500">
                              Expires in {o.days_left}d ({formatShortDate(o.expiry_date)})
                            </span>
                          </div>
                          <p className="text-xs text-slate-700">
                            {o.action_type === "offer"
                              ? `${o.discount_pct}% off ${o.dish_name} · est. net benefit ${formatInr(o.estimated_rupees_saved_inr)} · clears ${formatNum(o.leftover_cleared_pct, 1)}%`
                              : o.reason}
                          </p>
                          {o.low_clearance_warning && (
                            <p className="text-xs font-medium text-amber-800">
                              Tip: Offer clears less than half — consider reducing next order or transferring stock.
                            </p>
                          )}
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          {o.status === "proposed" ? (
                            canManage ? (
                              <>
                                <Button
                                  size="sm"
                                  variant="success"
                                  onClick={() => setActiveOffer({ row: o, action: "approve" })}
                                >
                                  Approve
                                </Button>
                                <Button
                                  size="sm"
                                  variant="danger"
                                  onClick={() => setActiveOffer({ row: o, action: "reject" })}
                                >
                                  Reject
                                </Button>
                              </>
                            ) : (
                              <Badge tone="amber">Waiting manager approval</Badge>
                            )
                          ) : (
                            <Badge tone={o.status === "approved" ? "success" : "danger"}>
                              {o.status === "approved" ? "Approved" : "Rejected"}
                            </Badge>
                          )}
                        </div>
                      </div>

                      <button
                        type="button"
                        onClick={() => setExpandedOfferMath(showMath ? null : o.offer_id)}
                        className="text-xs font-medium text-indigo-700 hover:underline cursor-pointer"
                      >
                        {showMath ? "Hide details ▾" : "How was this calculated? ▸"}
                      </button>
                      {showMath && (
                        <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 text-xs text-slate-700 space-y-1">
                          <div>Extra plates needed (assumed +{expiry.uplift_assumption_pct}% boost): <strong>{Math.round(o.extra_plates_needed)}</strong></div>
                          <div>Break-even sales boost: <strong>{o.breakeven_uplift_pct !== null ? `${formatNum(o.breakeven_uplift_pct, 1)}%` : "—"}</strong></div>
                          <div className="font-mono text-[11px] bg-white border border-slate-200 rounded px-2 py-1 mt-1">
                            {o.arithmetic_breakdown}
                          </div>
                          <div className="text-[11px] text-slate-500">{o.uplift_assumption_note}</div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {expiry && expiry.stock_available && expiry.offers.length === 0 && (
            <div className="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-3 text-xs text-emerald-900 font-medium">
              No expiring stock needs an offer today — expected sales should use it up.
            </div>
          )}

          {/* Ingredient List + Search */}
          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                Current ingredients ({balances.length})
              </h2>
              <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto">
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search ingredient…"
                  className="flex-1 sm:w-48 bg-white border border-slate-300 rounded-lg px-3 py-1.5 text-xs"
                />
                <div className="flex gap-1 bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-[11px]">
                  {(
                    [
                      ["all", "All"],
                      ["ordered", "Ordered"],
                      ["expiring", "Expiring"],
                    ] as const
                  ).map(([id, label]) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => setStatusFilter(id)}
                      className={`px-2.5 py-1 rounded-md font-medium cursor-pointer transition ${
                        statusFilter === id ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Desktop Table */}
            <div className="hidden md:block bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
              <table className="w-full text-xs">
                <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
                  <tr className="text-left">
                    <th className="px-4 py-2.5">Ingredient</th>
                    <th className="px-3 py-2.5 text-right">On hand</th>
                    <th className="px-3 py-2.5 text-right">On order</th>
                    <th className="px-3 py-2.5">Earliest expiry</th>
                    <th className="px-4 py-2.5 text-right">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {balances.map((b) => {
                    const dl = daysUntil(b.earliest_expiry_date);
                    const isOpen = expandedIng === b.ingredient_id;
                    return (
                      <Fragment key={b.ingredient_id}>
                        <tr
                          onClick={() => {
                            const next = isOpen ? null : b.ingredient_id;
                            setExpandedIng(next);
                            if (next) setSelectedIng(next);
                          }}
                          className="hover:bg-slate-50 cursor-pointer"
                        >
                          <td className="px-4 py-2.5 font-medium text-slate-900">
                            <span className="text-slate-400 mr-1.5 inline-block">{isOpen ? "▾" : "▸"}</span>
                            {b.ingredient_name}
                          </td>
                          <td className="px-3 py-2.5 text-right tabular-nums font-semibold">
                            {formatNum(b.estimated_stock_qty)} {b.unit}
                          </td>
                          <td className="px-3 py-2.5 text-right tabular-nums text-slate-600">
                            {b.on_order_qty > 0 ? `${formatNum(b.on_order_qty)} ${b.unit}` : "—"}
                          </td>
                          <td className="px-3 py-2.5 tabular-nums text-slate-600">
                            {b.earliest_expiry_date ? formatShortDate(b.earliest_expiry_date) : "—"}
                          </td>
                          <td className="px-4 py-2.5 text-right">
                            <div className="inline-flex gap-1">
                              {b.expired_qty_excluded > 0 && <Badge tone="danger">Expired excl.</Badge>}
                              {dl !== null && dl <= 3 && <Badge tone="amber">Expiring</Badge>}
                              {b.on_order_qty > 0 && <Badge tone="info">Ordered</Badge>}
                              {b.expired_qty_excluded === 0 && (dl === null || dl > 3) && b.on_order_qty === 0 && (
                                <Badge tone="success">OK</Badge>
                              )}
                            </div>
                          </td>
                        </tr>
                        {isOpen && rec && rec.ingredient_id === b.ingredient_id && (
                          <tr key={`${b.ingredient_id}-detail`} className="bg-indigo-50/50">
                            <td colSpan={5} className="px-6 py-3">
                              <div className="text-[11px] font-semibold text-indigo-950 mb-2">
                                How on-hand stock adds up for {rec.ingredient_name}:
                              </div>
                              <div className="grid grid-cols-6 gap-2 text-xs">
                                <div className="bg-white rounded-lg border border-indigo-100 p-2">
                                  <div className="text-[10px] text-slate-500">Starting</div>
                                  <div className="font-semibold tabular-nums">{formatNum(rec.opening_qty)}</div>
                                </div>
                                <div className="bg-white rounded-lg border border-indigo-100 p-2">
                                  <div className="text-[10px] text-slate-500">+ Deliveries</div>
                                  <div className="font-semibold tabular-nums">{formatNum(rec.delivery_qty)}</div>
                                </div>
                                <div className="bg-white rounded-lg border border-indigo-100 p-2">
                                  <div className="text-[10px] text-slate-500">− Sales</div>
                                  <div className="font-semibold tabular-nums text-amber-800">{formatNum(rec.sales_depletion_qty)}</div>
                                </div>
                                <div className="bg-white rounded-lg border border-indigo-100 p-2">
                                  <div className="text-[10px] text-slate-500">− Waste</div>
                                  <div className="font-semibold tabular-nums text-red-700">{formatNum(rec.waste_qty)}</div>
                                </div>
                                <div className="bg-white rounded-lg border border-indigo-100 p-2">
                                  <div className="text-[10px] text-slate-500">± Count adj</div>
                                  <div className="font-semibold tabular-nums">{formatNum(rec.physical_adjustment_qty)}</div>
                                </div>
                                <div className="bg-indigo-600 text-white rounded-lg p-2">
                                  <div className="text-[10px] text-indigo-100">= On hand</div>
                                  <div className="font-bold tabular-nums">{formatNum(rec.estimated_stock_qty)} {rec.unit}</div>
                                </div>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {/* Mobile Stacked Cards */}
            <div className="md:hidden space-y-2">
              {balances.map((b) => {
                const dl = daysUntil(b.earliest_expiry_date);
                const isOpen = expandedIng === b.ingredient_id;
                return (
                  <button
                    key={b.ingredient_id}
                    type="button"
                    onClick={() => {
                      const next = isOpen ? null : b.ingredient_id;
                      setExpandedIng(next);
                      if (next) setSelectedIng(next);
                    }}
                    className="w-full text-left bg-white rounded-xl border border-slate-200 p-3.5 shadow-xs space-y-2 cursor-pointer"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-slate-900">{b.ingredient_name}</span>
                      <span className="text-sm font-bold tabular-nums">
                        {formatNum(b.estimated_stock_qty)} {b.unit}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-1 text-xs text-slate-600">
                      <span>
                        On order: {b.on_order_qty > 0 ? `${formatNum(b.on_order_qty)} ${b.unit}` : "—"} · Exp:{" "}
                        {b.earliest_expiry_date ? formatShortDate(b.earliest_expiry_date) : "—"}
                      </span>
                      {b.expired_qty_excluded > 0 ? (
                        <Badge tone="danger">Expired excl.</Badge>
                      ) : dl !== null && dl <= 3 ? (
                        <Badge tone="amber">Expiring</Badge>
                      ) : b.on_order_qty > 0 ? (
                        <Badge tone="info">Ordered</Badge>
                      ) : (
                        <Badge tone="success">OK</Badge>
                      )}
                    </div>
                    {isOpen && rec && rec.ingredient_id === b.ingredient_id && (
                      <div className="pt-2 border-t border-slate-100 text-[11px] text-slate-700 grid grid-cols-2 gap-1.5">
                        <div>Starting: <strong>{formatNum(rec.opening_qty)}</strong></div>
                        <div>+ Deliveries: <strong>{formatNum(rec.delivery_qty)}</strong></div>
                        <div>− Sales: <strong>{formatNum(rec.sales_depletion_qty)}</strong></div>
                        <div>− Waste: <strong>{formatNum(rec.waste_qty)}</strong></div>
                      </div>
                    )}
                  </button>
                );
              })}
            </div>
          </section>

          {ledger.events.length > 0 && (
            <Collapsible
              title="Recent stock changes"
              subtitle={`${ledger.events.length} logged updates`}
            >
              <div className="overflow-x-auto mt-2">
                <table className="w-full text-xs">
                  <thead className="text-left text-slate-500 border-b border-slate-200">
                    <tr>
                      <th className="py-2 pr-3">Date</th>
                      <th className="py-2 pr-3">Type</th>
                      <th className="py-2 pr-3">Ingredient</th>
                      <th className="py-2 pr-3 text-right">Change</th>
                      <th className="py-2">Note</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {ledger.events.slice(0, 20).map((ev) => {
                      const name = ledger.balances.find((b) => b.ingredient_id === ev.ingredient_id)?.ingredient_name ?? ev.ingredient_id;
                      return (
                        <tr key={ev.event_id}>
                          <td className="py-2 pr-3 tabular-nums whitespace-nowrap">{formatShortDate(ev.event_date)}</td>
                          <td className="py-2 pr-3 font-medium whitespace-nowrap">{eventTypeLabel(ev.event_type)}</td>
                          <td className="py-2 pr-3">{name}</td>
                          <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap">
                            {formatNum(ev.qty_delta)} {ev.unit}
                          </td>
                          <td className="py-2 text-slate-500">{ev.note}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Collapsible>
          )}
        </>
      )}
    </div>
  );
}
