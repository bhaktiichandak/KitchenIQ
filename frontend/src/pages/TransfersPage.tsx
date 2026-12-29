import { useCallback, useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import {
  type TransferBenefitResponse,
  type TransferMonteCarloResponse,
  type TransferRecord,
  type TransferSuggestionRow,
  type TransferSuggestionsResponse,
  type TransfersMetaResponse,
  type UserRole,
  formatInr,
  getTransferBenefitSim,
  getTransferMonteCarlo,
  getTransferSuggestions,
  getTransfersList,
  getTransfersMeta,
  postTransferApprove,
  postTransferCancel,
  postTransferDispatch,
  postTransferReceive,
  postTransferReject,
  postTransferRequest,
} from "../api";
import { Button } from "../components/ui/Button";
import { useToast } from "../components/ui/Toast";
import EmergencyTransferPanel from "../components/EmergencyTransferPanel";

interface TransfersPageProps {
  outletId: string;
  userRole: UserRole;
  userOutlets: string[];
  mode: "synthetic" | "uploaded";
  refreshTick: number;
  onDataChanged: () => void;
}

const STATUS_BADGE: Record<string, string> = {
  requested: "bg-amber-100 text-amber-800 border-amber-200",
  approved: "bg-indigo-100 text-indigo-800 border-indigo-200",
  in_transit: "bg-sky-100 text-sky-800 border-sky-200",
  received: "bg-emerald-100 text-emerald-800 border-emerald-200",
  rejected: "bg-red-100 text-red-800 border-red-200",
  cancelled: "bg-slate-100 text-slate-600 border-slate-200",
};

const OUTLETS = ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"];
const MAIN_OUTLET = "OUT01";

export default function TransfersPage({
  outletId,
  userRole,
  userOutlets,
  mode,
  refreshTick,
  onDataChanged,
}: TransfersPageProps) {
  const { showToast } = useToast();
  const isMainOutletView = outletId === MAIN_OUTLET && (userRole === "owner" || userRole === "network_manager");
  const canSeeBenefit = isMainOutletView;
  const scopeOutletId = isMainOutletView ? undefined : outletId;
  const isReadOnly = userRole === "network_manager" || userRole === "staff";

  const [tab, setTab] = useState<"suggestions" | "workflow" | "emergency" | "benefit">("suggestions");
  const [tickNow, setTickNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setTickNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  const [meta, setMeta] = useState<TransfersMetaResponse | null>(null);
  const [sugs, setSugs] = useState<TransferSuggestionsResponse | null>(null);
  const [transfers, setTransfers] = useState<TransferRecord[]>([]);
  const [benefit, setBenefit] = useState<TransferBenefitResponse | null>(null);
  const [mc, setMc] = useState<TransferMonteCarloResponse | null>(null);
  const [benefitLoading, setBenefitLoading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);

  // Manual request form state
  const [reqFrom, setReqFrom] = useState(outletId === "OUT02" ? "OUT01" : "OUT02");
  const [reqTo, setReqTo] = useState(outletId);
  const [reqIng, setReqIng] = useState("ING017");
  const [reqQty, setReqQty] = useState("10");
  const [reqReason, setReqReason] = useState("");
  const [receiptInputs, setReceiptInputs] = useState<Record<string, Record<number, string>>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [mRes, sRes, tRes] = await Promise.all([
        meta ? Promise.resolve(meta) : getTransfersMeta(),
        getTransferSuggestions(mode, scopeOutletId),
        getTransfersList("all", scopeOutletId),
      ]);
      if (!meta) setMeta(mRes);
      setSugs(sRes);
      setTransfers(tRes.transfers);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Failed to load transfers.", "error");
    } finally {
      setLoading(false);
    }
  }, [meta, mode, scopeOutletId, showToast]);

  const loadBenefit = useCallback(async () => {
    if (!canSeeBenefit || benefit !== null || benefitLoading) return;
    setBenefitLoading(true);
    try {
      const [bRes, mcRes] = await Promise.all([
        getTransferBenefitSim(),
        getTransferMonteCarlo(200, 42),
      ]);
      setBenefit(bRes);
      setMc(mcRes);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Failed to load benefit simulation.", "error");
    } finally {
      setBenefitLoading(false);
    }
  }, [canSeeBenefit, benefit, benefitLoading, showToast]);

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, outletId, refreshTick]);

  useEffect(() => {
    if (!canSeeBenefit && tab === "benefit") {
      setTab("suggestions");
    }
  }, [canSeeBenefit, tab]);

  useEffect(() => {
    setReqTo(outletId);
    setReqFrom(outletId === "OUT02" ? "OUT01" : "OUT02");
  }, [outletId]);

  useEffect(() => {
    if (tab === "benefit") {
      void loadBenefit();
    }
  }, [tab, loadBenefit]);

  const selectedIngMeta = useMemo(
    () => meta?.ingredients.find((x) => x.ingredient_id === reqIng) ?? null,
    [meta, reqIng]
  );
  const selectedRoute = useMemo(
    () => meta?.routes.find((r) => r.from_outlet_id === reqFrom && r.to_outlet_id === reqTo) ?? null,
    [meta, reqFrom, reqTo]
  );
  const coldChainBlocked = Boolean(
    selectedIngMeta?.requires_cold_chain && selectedRoute && !selectedRoute.cold_chain_allowed
  );

  function canActAsDonor(fromOid: string): boolean {
    if (isReadOnly) return false;
    return userRole === "owner" || userOutlets.includes(fromOid);
  }
  function canActAsReceiver(toOid: string): boolean {
    if (isReadOnly) return false;
    return userRole === "owner" || userOutlets.includes(toOid);
  }

  async function handleRequestSuggestion(s: TransferSuggestionRow) {
    setBusyId(s.suggestion_id);
    try {
      await postTransferRequest({
        from_outlet_id: s.from_outlet_id,
        to_outlet_id: s.to_outlet_id,
        ingredient_id: s.ingredient_id,
        requested_qty: s.suggested_qty,
        source_type: "suggestion",
        reason: `From ${s.trigger_type} suggestion (${s.suggestion_id})`,
        preferred_batches: s.batches.map((b) => ({ source_batch_id: b.source_batch_id, qty: b.qty ?? 0 })),
      });
      showToast(`Transfer requested: ${s.suggested_qty} ${s.unit} ${s.ingredient_name}.`, "success");
      setTab("workflow");
      onDataChanged();
      await load();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not create transfer request.", "error");
    } finally {
      setBusyId(null);
    }
  }

  async function handleManualRequest(e: React.FormEvent) {
    e.preventDefault();
    const qty = Number(reqQty);
    if (!qty || qty <= 0 || reqFrom === reqTo || coldChainBlocked) return;
    setBusyId("manual");
    try {
      await postTransferRequest({
        from_outlet_id: reqFrom,
        to_outlet_id: reqTo,
        ingredient_id: reqIng,
        requested_qty: qty,
        source_type: "manual",
        reason: reqReason.trim() || "Manual outlet request",
      });
      showToast("Manual transfer requested.", "success");
      setReqReason("");
      onDataChanged();
      await load();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Manual request failed.", "error");
    } finally {
      setBusyId(null);
    }
  }

  async function handleAction(tid: string, fn: () => Promise<TransferRecord>, okMsg: string) {
    setBusyId(tid);
    try {
      await fn();
      showToast(okMsg, "success");
      onDataChanged();
      await load();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Action failed.", "error");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="space-y-5 pb-20 lg:pb-8">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h1 className="text-xl sm:text-2xl font-bold text-slate-900">Outlet Stock Sharing</h1>
            {isReadOnly && (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-200 text-slate-700">
                Read-only
              </span>
            )}
          </div>
          <p className="text-xs sm:text-sm text-slate-600">
            Batch-level transfers preserving expiry dates. Stock leaves donor at <strong>In Transit</strong> and enters receiver at <strong>Received</strong>.
          </p>
        </div>

        <div className="flex bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs self-start sm:self-auto flex-wrap">
          <button type="button" onClick={() => setTab("suggestions")} className={`px-3 py-1.5 rounded-md font-medium cursor-pointer ${tab === "suggestions" ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"}`}>
            Suggestions ({sugs?.suggestions.length ?? 0})
          </button>
          <button type="button" onClick={() => setTab("workflow")} className={`px-3 py-1.5 rounded-md font-medium cursor-pointer ${tab === "workflow" ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"}`}>
            Requests ({transfers.length})
          </button>
          <button type="button" onClick={() => setTab("emergency")} className={`px-3 py-1.5 rounded-md font-medium cursor-pointer ${tab === "emergency" ? "bg-white text-red-800 shadow-2xs" : "text-slate-600"}`}>
            Emergency
          </button>
          {canSeeBenefit && (
            <button type="button" onClick={() => setTab("benefit")} className={`px-3 py-1.5 rounded-md font-medium cursor-pointer ${tab === "benefit" ? "bg-white text-slate-900 shadow-2xs" : "text-slate-600"}`}>
              Benefit Check
            </button>
          )}
        </div>
      </div>

      {/* Prominent Synthetic Assumptions Banner */}
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-950">
        <strong>Synthetic Assumptions:</strong> Transport cost (₹250 fixed + per-unit) and lead time (0–1 days) are <strong>synthetic assumptions</strong> from <code>transfer_costs.csv</code>. Every transfer requires explicit human approval.
      </div>

      {!isMainOutletView && (
        <div className="rounded-xl border border-sky-200 bg-sky-50 px-4 py-2.5 text-xs text-sky-950">
          <strong>Outlet view ({outletId}):</strong> Showing only transfers that involve <strong>{outletId}</strong> (sending or receiving). The main outlet (<strong>OUT01</strong>) admin sees and coordinates all other transfers across the chain.
        </div>
      )}

      {loading && <div className="p-6 text-sm text-slate-500">Loading transfers…</div>}

      {/* TAB 1: SUGGESTIONS */}
      {!loading && tab === "suggestions" && sugs && (
        <div className="space-y-4">
          {sugs.suggestions.length === 0 ? (
            <div className="bg-white rounded-xl border border-slate-200 p-6 text-center text-xs text-slate-500">
              No policy-compliant transfer suggestions right now (all outlets may be balanced, missing stock data, or already have open transfers).
            </div>
          ) : (
            <div className="space-y-3">
              {sugs.suggestions.map((s) => (
                <div key={s.suggestion_id} className="bg-white rounded-xl border border-slate-200 p-4 space-y-2.5 shadow-2xs">
                  <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                    <div className="space-y-1">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className={`px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase ${s.trigger_type === "shortage" ? "bg-red-100 text-red-800" : "bg-amber-100 text-amber-800"}`}>
                          {s.trigger_type.replace("_", " ")}
                        </span>
                        <span className="text-sm font-bold text-slate-900">
                          {s.from_outlet_id} → {s.to_outlet_id}: {s.suggested_qty} {s.unit} {s.ingredient_name}
                        </span>
                        {s.requires_cold_chain && (
                          <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-cyan-100 text-cyan-800 border border-cyan-200">
                            requires cold chain
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-slate-600">{s.arithmetic}</div>
                    </div>
                    {canActAsReceiver(s.to_outlet_id) && (
                      <Button size="sm" disabled={busyId === s.suggestion_id} onClick={() => void handleRequestSuggestion(s)}>
                        {busyId === s.suggestion_id ? "Requesting…" : "Request Transfer"}
                      </Button>
                    )}
                  </div>

                  <div className="flex flex-wrap gap-2 text-[11px]">
                    {s.batches.map((b) => (
                      <span key={b.source_batch_id} className="px-2 py-1 rounded bg-slate-50 border border-slate-200 text-slate-700 tabular-nums">
                        Batch <strong>{b.batch_code}</strong>: {b.qty} {s.unit} · exp {b.expiry_date} ({b.days_left}d left)
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          {sugs.skipped_open_transfers.length > 0 && (
            <div className="bg-slate-50 rounded-xl border border-slate-200 p-4 space-y-1.5 text-xs">
              <div className="font-semibold text-slate-800">Skipped Duplicate Suggestions ({sugs.skipped_open_transfers.length})</div>
              {sugs.skipped_open_transfers.map((sk, idx) => (
                <div key={idx} className="text-slate-600">
                  <strong>{sk.to_outlet_id} · {sk.ingredient_name}:</strong> {sk.reason}
                </div>
              ))}
            </div>
          )}

          {isMainOutletView && sugs.rejected_candidates.length > 0 && (
            <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-1.5 text-xs">
              <div className="font-semibold text-slate-800">Rejected Candidates ({sugs.rejected_candidates.length})</div>
              <div className="space-y-1 max-h-48 overflow-y-auto">
                {sugs.rejected_candidates.map((rc, idx) => (
                  <div key={idx} className="text-slate-600">
                    <strong>{rc.from_outlet_id} → {rc.to_outlet_id} · {rc.ingredient_name}{rc.batch_code ? ` (${rc.batch_code})` : ""}:</strong> {rc.reason}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* TAB 2: REQUESTS & WORKFLOW */}
      {!loading && tab === "workflow" && (
        <div className="space-y-4">
          {!isReadOnly && (
            <form onSubmit={(e) => void handleManualRequest(e)} className="bg-white rounded-xl border border-slate-200 p-4 space-y-3 shadow-2xs">
              <div className="text-sm font-bold text-slate-900">Manual Transfer Request</div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5 text-xs">
                <label className="space-y-1">
                  <span className="text-slate-600 font-medium">Donor outlet</span>
                  <select value={reqFrom} onChange={(e) => setReqFrom(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
                    {OUTLETS.map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-slate-600 font-medium">Receiver outlet</span>
                  <select value={reqTo} onChange={(e) => setReqTo(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
                    {(userRole === "owner" ? OUTLETS : userOutlets).map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-slate-600 font-medium">Ingredient</span>
                  <select value={reqIng} onChange={(e) => setReqIng(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
                    {(meta?.ingredients ?? []).map((i) => (
                      <option key={i.ingredient_id} value={i.ingredient_id}>
                        {i.ingredient_name} ({i.unit}){i.requires_cold_chain ? " [cold chain]" : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-slate-600 font-medium">Quantity</span>
                  <input type="number" min="0.1" step="0.1" value={reqQty} onChange={(e) => setReqQty(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5" />
                </label>
                <label className="space-y-1">
                  <span className="text-slate-600 font-medium">Reason (optional)</span>
                  <input type="text" value={reqReason} onChange={(e) => setReqReason(e.target.value)} placeholder="e.g. Weekend rush" className="w-full border border-slate-300 rounded-lg px-2 py-1.5" />
                </label>
              </div>
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="text-[11px] text-slate-600">
                  {selectedIngMeta?.requires_cold_chain && (
                    <span className="mr-2 px-2 py-0.5 rounded-full font-semibold bg-cyan-100 text-cyan-800 border border-cyan-200">
                      requires cold chain
                    </span>
                  )}
                  {selectedRoute && (
                    <span>
                      Est. synthetic cost: {formatInr(selectedRoute.fixed_cost + Number(reqQty || 0) * selectedRoute.cost_per_unit)} · Lead time {selectedRoute.lead_time_days}d
                    </span>
                  )}
                  {coldChainBlocked && (
                    <span className="ml-2 text-red-700 font-semibold">Blocked: cold chain not allowed on this route.</span>
                  )}
                </div>
                <Button size="sm" type="submit" disabled={busyId === "manual" || reqFrom === reqTo || coldChainBlocked}>
                  {busyId === "manual" ? "Submitting…" : "Submit Request"}
                </Button>
              </div>
            </form>
          )}

          {transfers.length === 0 ? (
            <div className="bg-white rounded-xl border border-slate-200 p-6 text-center text-xs text-slate-500">
              No transfer requests yet.
            </div>
          ) : (
            <div className="space-y-3">
              {transfers.map((t) => {
                const draftInputs = receiptInputs[t.transfer_id] ?? {};
                return (
                  <div key={t.transfer_id} className="bg-white rounded-xl border border-slate-200 p-4 space-y-3 shadow-2xs">
                    <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold uppercase ${STATUS_BADGE[t.status]}`}>
                            {t.status.replace("_", " ")}
                          </span>
                          {t.is_urgent && (
                            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-red-100 text-red-800 border border-red-200">
                              URGENT
                            </span>
                          )}
                          {t.is_urgent && t.status === "requested" && t.response_deadline_utc && (() => {
                            const remSec = Math.max(0, Math.floor((Date.parse(t.response_deadline_utc) - tickNow) / 1000));
                            const mm = Math.floor(remSec / 60);
                            const ss = String(remSec % 60).padStart(2, "0");
                            return (
                              <span data-testid="urgent-countdown" className={`px-2 py-0.5 rounded-full text-[10px] font-semibold tabular-nums border ${remSec === 0 ? "bg-red-600 text-white border-red-700" : "bg-amber-50 text-amber-900 border-amber-300"}`}>
                                {remSec === 0 ? "Response overdue" : `Donor reply in ${mm}:${ss}`}
                              </span>
                            );
                          })()}
                          <span className="font-bold text-sm text-slate-900">
                            {t.transfer_id} · {t.from_outlet_id} → {t.to_outlet_id}
                          </span>
                          <span className="text-xs font-semibold text-slate-700">
                            {t.requested_qty} {t.unit} {t.ingredient_name}
                          </span>
                          {t.requires_cold_chain && (
                            <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-cyan-100 text-cyan-800 border border-cyan-200">
                              requires cold chain
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] text-slate-500 mt-1">
                          Synthetic transport cost: {formatInr(t.est_transport_cost_inr)} · Lead time {t.lead_time_days}d · ETA: <strong>{t.eta_label ?? t.expected_arrival_date}</strong>
                          {t.status === "received" && ` · Received ${t.received_qty}, Loss ${t.loss_qty}, Expired on arrival ${t.expired_on_arrival_qty}`}
                        </div>
                        {t.is_urgent && t.worth_it_override_reason && (
                          <div className="text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded px-2 py-1 mt-1">
                            <strong>Worth-it override ({t.worth_it_override_by ?? "manager"}):</strong> {t.worth_it_override_reason}
                          </div>
                        )}
                        {t.is_urgent && (t.escalations ?? []).length > 0 && (
                          <div className="text-[11px] text-red-900 bg-red-50 border border-red-200 rounded px-2 py-1 mt-1 space-y-0.5">
                            {(t.escalations ?? []).map((e) => (
                              <div key={e.id}>
                                <strong>Escalation #{e.step_num}:</strong> {e.reason}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>

                      <div className="flex flex-wrap gap-1.5">
                        {t.status === "requested" && canActAsDonor(t.from_outlet_id) && (
                          <>
                            <Button size="sm" disabled={busyId === t.transfer_id} onClick={() => void handleAction(t.transfer_id, () => postTransferApprove(t.transfer_id), "Approved.")}>
                              Approve
                            </Button>
                            <Button size="sm" variant="secondary" disabled={busyId === t.transfer_id} onClick={() => void handleAction(t.transfer_id, () => postTransferReject(t.transfer_id), "Rejected.")}>
                              Reject
                            </Button>
                          </>
                        )}
                        {t.status === "approved" && canActAsDonor(t.from_outlet_id) && (
                          <Button size="sm" disabled={busyId === t.transfer_id} onClick={() => void handleAction(t.transfer_id, () => postTransferDispatch(t.transfer_id), "Marked in transit; donor stock deducted.")}>
                            Mark In Transit
                          </Button>
                        )}
                        {(t.status === "requested" || t.status === "approved") && canActAsReceiver(t.to_outlet_id) && (
                          <Button size="sm" variant="secondary" disabled={busyId === t.transfer_id} onClick={() => void handleAction(t.transfer_id, () => postTransferCancel(t.transfer_id), "Cancelled.")}>
                            Cancel
                          </Button>
                        )}
                      </div>
                    </div>

                    {/* Batch table + receipt input */}
                    <div className="flex flex-wrap gap-2 text-[11px]">
                      {t.batches.map((b) => (
                        <div key={b.source_batch_id} className="px-2.5 py-1.5 rounded-lg bg-slate-50 border border-slate-200 space-y-1">
                          <div className="font-semibold text-slate-800">
                            {b.batch_code} · exp {b.expiry_date}
                          </div>
                          <div className="text-slate-600 tabular-nums">
                            Alloc {b.allocated_qty} {t.unit}
                            {b.shipped_qty ? ` · Shipped ${b.shipped_qty}` : ""}
                            {t.status === "received" ? ` · Rec ${b.received_qty} · Loss ${b.loss_qty} · ExpArr ${b.expired_on_arrival_qty}` : ""}
                          </div>
                          {t.status === "in_transit" && canActAsReceiver(t.to_outlet_id) && (
                            <label className="flex items-center gap-1.5">
                              <span>Received:</span>
                              <input
                                type="number"
                                min="0"
                                max={String(b.shipped_qty ?? b.allocated_qty ?? 0)}
                                step="0.1"
                                value={draftInputs[b.source_batch_id] ?? String(b.shipped_qty ?? b.allocated_qty ?? 0)}
                                onChange={(e) =>
                                  setReceiptInputs((prev) => ({
                                    ...prev,
                                    [t.transfer_id]: { ...(prev[t.transfer_id] ?? {}), [b.source_batch_id]: e.target.value },
                                  }))
                                }
                                className="w-20 border border-slate-300 rounded px-1.5 py-0.5 bg-white"
                              />
                            </label>
                          )}
                        </div>
                      ))}
                    </div>

                    {t.status === "in_transit" && canActAsReceiver(t.to_outlet_id) && (
                      <div>
                        <Button
                          size="sm"
                          disabled={busyId === t.transfer_id}
                          onClick={() =>
                            void handleAction(
                              t.transfer_id,
                              () =>
                                postTransferReceive(
                                  t.transfer_id,
                                  t.batches.map((b) => ({
                                    source_batch_id: b.source_batch_id,
                                    received_qty: Number(draftInputs[b.source_batch_id] ?? b.shipped_qty ?? b.allocated_qty ?? 0),
                                  }))
                                ),
                              "Receipt confirmed."
                            )
                          }
                        >
                          Confirm Receipt
                        </Button>
                      </div>
                    )}

                    <details className="text-[11px] text-slate-600">
                      <summary className="cursor-pointer font-medium text-slate-700">Audit log ({t.audit_log.length})</summary>
                      <div className="mt-1.5 space-y-1 pl-2 border-l-2 border-slate-200">
                        {t.audit_log.map((a) => (
                          <div key={a.audit_id}>
                            <strong>{a.to_status}</strong> by {a.actor} ({a.actor_role}) · {a.qty ?? "—"} · {a.note}
                          </div>
                        ))}
                      </div>
                    </details>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* TAB 3: BENEFIT CHECK (3 SYNTHETIC LAYOUTS) */}
      {!loading && tab === "emergency" && (
        <EmergencyTransferPanel
          outletId={outletId}
          userRole={userRole}
          userOutlets={userOutlets}
          mode={mode}
          meta={meta}
          onCreated={() => {
            setTab("workflow");
            onDataChanged();
            void load();
          }}
        />
      )}

      {!loading && tab === "benefit" && benefitLoading && !benefit && (
        <div className="bg-white rounded-xl border border-slate-200 p-6 text-sm text-slate-500">
          Running 3-layout and 200-draw Monte Carlo benefit simulations…
        </div>
      )}
      {!loading && tab === "benefit" && benefit && (
        <div className="space-y-4">
          <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-950">
            <strong>Synthetic Measurement Notice:</strong> {benefit.disclaimer}
          </div>

          {mc && (
            <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-3 shadow-2xs">
              <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                <div>
                  <h2 className="text-sm font-bold text-slate-900">
                    Monte Carlo Evaluation (No Hand-Made Imbalances · {mc.n_draws} draws · seed {mc.seed})
                  </h2>
                  <p className="text-xs text-slate-600 mt-0.5">
                    {mc.opening_stock_policy}. Avg transfers/draw: <strong>{mc.avg_transfers_per_draw}</strong> · Draws where transfers helped:{" "}
                    <strong>{mc.share_of_draws_helped_pct}%</strong>.
                  </p>
                </div>
                <span className="px-2.5 py-1 rounded-full text-[11px] font-semibold bg-amber-100 text-amber-800 shrink-0">
                  Synthetic
                </span>
              </div>

              <div className="text-xs text-slate-700 bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
                <strong>Waste result:</strong> {mc.waste_explanation}
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-slate-50 text-slate-600 text-left border-b border-slate-200">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Metric (With − Without)</th>
                      <th className="px-3 py-2 font-semibold text-right">Mean</th>
                      <th className="px-3 py-2 font-semibold text-right">Median</th>
                      <th className="px-3 py-2 font-semibold text-right">P10</th>
                      <th className="px-3 py-2 font-semibold text-right">P90</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 tabular-nums">
                    <tr>
                      <td className="px-3 py-2 font-medium text-slate-900">Stock-outs avoided (plates)</td>
                      <td className="px-3 py-2 text-right">{mc.metrics.stockouts_avoided_units.mean.toFixed(1)}</td>
                      <td className="px-3 py-2 text-right">{mc.metrics.stockouts_avoided_units.median.toFixed(1)}</td>
                      <td className="px-3 py-2 text-right">{mc.metrics.stockouts_avoided_units.p10.toFixed(1)}</td>
                      <td className="px-3 py-2 text-right">{mc.metrics.stockouts_avoided_units.p90.toFixed(1)}</td>
                    </tr>
                    <tr className="bg-indigo-50/40">
                      <td className="px-3 py-2 font-semibold text-indigo-950">Lost gross margin avoided (MAIN)</td>
                      <td className="px-3 py-2 text-right font-semibold">{formatInr(mc.metrics.stockouts_avoided_gross_margin_inr.mean)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_gross_margin_inr.median)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_gross_margin_inr.p10)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_gross_margin_inr.p90)}</td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 text-slate-700">Lost revenue avoided (separate)</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_revenue_inr.mean)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_revenue_inr.median)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_revenue_inr.p10)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.stockouts_avoided_revenue_inr.p90)}</td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 text-slate-700">Waste saved</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.waste_saved_inr.mean)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.waste_saved_inr.median)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.waste_saved_inr.p10)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.waste_saved_inr.p90)}</td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 text-slate-700">Transport cost (synthetic)</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.transport_cost_inr.mean)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.transport_cost_inr.median)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.transport_cost_inr.p10)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.transport_cost_inr.p90)}</td>
                    </tr>
                    <tr className="bg-slate-50 font-semibold">
                      <td className="px-3 py-2 text-slate-900">Net benefit (GM + waste − transport)</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.net_benefit_inr.mean)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.net_benefit_inr.median)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.net_benefit_inr.p10)}</td>
                      <td className="px-3 py-2 text-right">{formatInr(mc.metrics.net_benefit_inr.p90)}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div className="text-[10px] text-slate-500">
                Source: {mc.residual_source} ({mc.residual_vector_count} joint residual vectors; mean bias {mc.residual_mean_bias_plates} plates). {mc.valuation_note}
              </div>
            </div>
          )}

          {benefit.layouts.map((lay) => {
            const chartData = [
              { metric: "Waste (₹)", Without: lay.without_transfers.waste_inr, With: lay.with_transfers.waste_inr },
              { metric: "Stock-outs (₹)", Without: lay.without_transfers.stockout_inr, With: lay.with_transfers.stockout_inr },
              { metric: "Transport (₹)", Without: 0, With: lay.transport_cost_inr },
            ];
            return (
              <div key={lay.layout_key} className="bg-white rounded-xl border border-slate-200 p-4 space-y-3 shadow-2xs">
                <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-bold text-slate-900">{lay.layout_label}</h2>
                    <p className="text-xs text-slate-600">{lay.transfers_planned} transfer(s) planned · Identical 7-day P50 demand &amp; opening stock</p>
                  </div>
                  <span className={`px-2.5 py-1 rounded-full text-[11px] font-semibold ${lay.transport_cost_outweighs_savings ? "bg-red-100 text-red-800" : lay.transfers_planned === 0 ? "bg-slate-100 text-slate-600" : "bg-emerald-100 text-emerald-800"}`}>
                    {lay.transfers_planned === 0 ? "No transfers needed" : lay.transport_cost_outweighs_savings ? "Cost outweighs savings" : "Net positive (simulated)"}
                  </span>
                </div>

                <div className="text-xs font-medium text-slate-800 bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
                  {lay.verdict}
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <div className="h-48">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={chartData}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                        <XAxis dataKey="metric" tick={{ fontSize: 11 }} />
                        <YAxis tick={{ fontSize: 11 }} />
                        <Tooltip formatter={(v) => formatInr(Number(v))} />
                        <Legend wrapperStyle={{ fontSize: 11 }} />
                        <Bar dataKey="Without" fill="#94a3b8" radius={[4, 4, 0, 0]} />
                        <Bar dataKey="With" fill="#4f46e5" radius={[4, 4, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>

                  <div className="overflow-x-auto">
                    <table className="w-full text-[11px]">
                      <thead className="bg-slate-50 text-slate-600 text-left border-b border-slate-200">
                        <tr>
                          <th className="px-2 py-1.5">Outlet</th>
                          <th className="px-2 py-1.5">Waste (No→With)</th>
                          <th className="px-2 py-1.5">Stock-out ₹ (No→With)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 tabular-nums">
                        {lay.per_outlet.map((po) => (
                          <tr key={po.outlet_id}>
                            <td className="px-2 py-1.5 font-semibold">{po.outlet_id}</td>
                            <td className="px-2 py-1.5">{formatInr(po.no_transfer_waste_inr)} → {formatInr(po.with_transfer_waste_inr)}</td>
                            <td className="px-2 py-1.5">{formatInr(po.no_transfer_stockout_inr)} → {formatInr(po.with_transfer_stockout_inr)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
