import { useCallback, useEffect, useState } from "react";
import {
  type EmergencyDonorRow,
  type EmergencyRankResponse,
  type RouteTravelTimeRow,
  type TransfersMetaResponse,
  type UserRole,
  formatInr,
  getEmergencyRank,
  getTransferTravelTimes,
  postEmergencyRequest,
  putTransferTravelTime,
} from "../api";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { useToast } from "./ui/Toast";

interface EmergencyTransferPanelProps {
  outletId: string;
  userRole: UserRole;
  userOutlets: string[];
  mode: "synthetic" | "uploaded";
  meta: TransfersMetaResponse | null;
  onCreated: () => void;
}

const ALL_OUTLETS = ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"];

export default function EmergencyTransferPanel({
  outletId,
  userRole,
  userOutlets,
  mode,
  meta,
  onCreated,
}: EmergencyTransferPanelProps) {
  const { showToast } = useToast();
  const allowedToOutlets = userRole === "owner" ? ALL_OUTLETS : userOutlets;
  const [toOutlet, setToOutlet] = useState(allowedToOutlets.includes(outletId) ? outletId : allowedToOutlets[0] ?? outletId);
  const [ingId, setIngId] = useState("ING017");
  const [reqQty, setReqQty] = useState("10");
  const [grossShort, setGrossShort] = useState("");
  const [timeoutMin, setTimeoutMin] = useState("30");
  const [reason, setReason] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [ranking, setRanking] = useState<EmergencyRankResponse | null>(null);
  const [routes, setRoutes] = useState<RouteTravelTimeRow[]>([]);
  const [travelDrafts, setTravelDrafts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  const canRequestHere = userRole === "owner" || (userRole === "manager" && userOutlets.includes(toOutlet));
  const isOwner = userRole === "owner";

  const loadTravelTimes = useCallback(async () => {
    try {
      const res = await getTransferTravelTimes();
      setRoutes(res.routes);
      const init: Record<string, string> = {};
      for (const r of res.routes) {
        init[`${r.from_outlet_id}_${r.to_outlet_id}`] = r.travel_minutes != null ? String(r.travel_minutes) : "";
      }
      setTravelDrafts(init);
    } catch {
      // non-fatal
    }
  }, []);

  useEffect(() => {
    void loadTravelTimes();
  }, [loadTravelTimes]);

  async function handleRank() {
    setBusy(true);
    try {
      const res = await getEmergencyRank({
        to_outlet_id: toOutlet,
        ingredient_id: ingId,
        requested_qty: Math.max(0.1, Number(reqQty) || 1),
        gross_shortage_qty: grossShort.trim() !== "" ? Number(grossShort) : undefined,
        mode,
      });
      setRanking(res);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not rank donors.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmitUrgent(donor: EmergencyDonorRow) {
    if (!donor.worth_it.worth_it_passed && !overrideReason.trim()) {
      showToast("Worth-it gate failed — enter a written override reason (owner or receiver manager only).", "error");
      return;
    }
    setBusy(true);
    try {
      await postEmergencyRequest({
        to_outlet_id: toOutlet,
        from_outlet_id: donor.from_outlet_id,
        ingredient_id: ingId,
        requested_qty: donor.suggested_qty,
        gross_shortage_qty: grossShort.trim() !== "" ? Number(grossShort) : undefined,
        timeout_minutes: Math.max(1, Number(timeoutMin) || 30),
        override_reason: !donor.worth_it.worth_it_passed ? overrideReason.trim() : "",
        reason: reason.trim() || `Emergency request from ${donor.from_outlet_id} (${donor.eta_label})`,
        mode,
      });
      showToast(`Urgent request sent to ${donor.from_outlet_id} (response timeout ${timeoutMin} min).`, "success");
      setOverrideReason("");
      setRanking(null);
      onCreated();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not submit urgent request.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveTravelTime(frm: string, to: string) {
    const key = `${frm}_${to}`;
    const raw = (travelDrafts[key] ?? "").trim();
    const val = raw === "" ? null : Number(raw);
    if (val !== null && (Number.isNaN(val) || val <= 0 || val > 1440)) {
      showToast("Enter minutes between 1 and 1440 (or leave blank to clear).", "error");
      return;
    }
    setBusy(true);
    try {
      await putTransferTravelTime({ from_outlet_id: frm, to_outlet_id: to, travel_minutes: val });
      showToast(`Saved travel_minutes for ${frm} → ${to}.`, "success");
      await loadTravelTimes();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "Could not save travel_minutes.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-950 space-y-1">
        <div className="font-semibold">Phase 3 — Emergency Nearest Outlet (Approval Required · Synthetic Assumptions)</div>
        <p>
          ETAs show <strong>&quot;same day&quot;</strong> or <strong>&quot;next day&quot;</strong> from whole-day <code>lead_time_days</code> until <code>travel_minutes</code> is filled in (no hour ETA is invented).
          Margin saved uses the receiver&apos;s <strong>real uncovered shortage</strong> (after open POs and inbound transfers) and is a <strong>synthetic assumption</strong>.
        </p>
      </div>

      {/* Rank Nearest Donors Form */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
        <div className="text-sm font-bold text-slate-900">Find &amp; Rank Nearest Donor Outlets</div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5 text-xs">
          <label className="space-y-1">
            <span className="text-slate-600 font-medium">Receiver outlet</span>
            <select value={toOutlet} onChange={(e) => setToOutlet(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
              {allowedToOutlets.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          </label>
          <label className="space-y-1">
            <span className="text-slate-600 font-medium">Ingredient</span>
            <select value={ingId} onChange={(e) => setIngId(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white">
              {(meta?.ingredients ?? []).map((i) => (
                <option key={i.ingredient_id} value={i.ingredient_id}>
                  {i.ingredient_name} ({i.unit}){i.requires_cold_chain ? " [cold chain]" : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1">
            <span className="text-slate-600 font-medium">Requested qty</span>
            <input type="number" min="0.1" step="0.1" value={reqQty} onChange={(e) => setReqQty(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5" />
          </label>
          <label className="space-y-1">
            <span className="text-slate-600 font-medium">Gross shortage (optional)</span>
            <input type="number" min="0" step="0.1" placeholder="Auto from stock" value={grossShort} onChange={(e) => setGrossShort(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5" />
          </label>
          <label className="space-y-1">
            <span className="text-slate-600 font-medium">Response timeout (min)</span>
            <input type="number" min="1" max="240" value={timeoutMin} onChange={(e) => setTimeoutMin(e.target.value)} className="w-full border border-slate-300 rounded-lg px-2 py-1.5" />
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Urgent reason (e.g. Friday dinner rush)"
            className="flex-1 min-w-[200px] border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs"
          />
          <Button size="sm" disabled={busy || !canRequestHere} onClick={() => void handleRank()}>
            {busy ? "Ranking…" : "Rank Nearest Donors"}
          </Button>
        </div>
      </div>

      {/* Ranking Results */}
      {ranking && (
        <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div>
              <h3 className="text-sm font-bold text-slate-900">
                Ranked Donors for {ranking.ingredient_name} → {ranking.to_outlet_id}
              </h3>
              <p className="text-[11px] text-slate-500">
                Gross shortage: {ranking.gross_shortage_qty} · Open PO on order: {ranking.on_order_po_qty} · Inbound transfer: {ranking.inbound_transfer_qty} ·{" "}
                <strong>Real uncovered shortage: {ranking.real_shortage_qty} {ranking.unit}</strong>
              </p>
            </div>
            <Badge tone={ranking.can_donate ? "success" : "danger"}>{ranking.can_donate ? `${ranking.ranked_donors.length} eligible` : "Nobody can donate"}</Badge>
          </div>

          {!ranking.can_donate ? (
            <div className="rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-900">
              {ranking.message}
            </div>
          ) : (
            <div className="space-y-2.5">
              {ranking.ranked_donors.map((d) => (
                <div key={d.from_outlet_id} className="rounded-xl border border-slate-200 p-3 text-xs space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <Badge tone="info">#{d.rank}</Badge>
                      <strong className="text-slate-900">{d.from_outlet_id} → {d.to_outlet_id}</strong>
                      <Badge tone={d.eta_is_minutes ? "success" : "warning"}>ETA: {d.eta_label}</Badge>
                      {d.requires_cold_chain && <Badge tone="info">requires cold chain</Badge>}
                    </div>
                    <div className="text-slate-600 tabular-nums">
                      Send <strong>{d.suggested_qty} {d.unit}</strong> (max {d.max_transferable_qty}) · Cost <strong>{formatInr(d.transport_cost_inr)}</strong>
                    </div>
                  </div>
                  <div className="text-[11px] text-slate-500">{d.eta_note}</div>
                  <div className={`rounded-lg px-2.5 py-2 text-[11px] border ${d.worth_it.worth_it_passed ? "bg-emerald-50 border-emerald-200 text-emerald-950" : "bg-red-50 border-red-200 text-red-950"}`}>
                    <strong>{d.worth_it.worth_it_passed ? "Worth-it check PASSED:" : "Worth-it check FAILED:"}</strong>{" "}
                    {d.worth_it.arithmetic}
                  </div>
                  {canRequestHere && (
                    <div className="flex flex-wrap items-center gap-2">
                      {!d.worth_it.worth_it_passed && (
                        <input
                          type="text"
                          value={overrideReason}
                          onChange={(e) => setOverrideReason(e.target.value)}
                          placeholder="Required override reason (owner or receiving manager only)"
                          className="flex-1 min-w-[220px] border border-red-300 rounded-lg px-2 py-1 text-xs"
                        />
                      )}
                      <Button size="sm" disabled={busy} onClick={() => void handleSubmitUrgent(d)}>
                        {d.worth_it.worth_it_passed ? "Send Urgent Request" : "Override & Send Urgent"}
                      </Button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {ranking.rejected_donors.length > 0 && (
            <div className="text-[11px] text-slate-500 pt-1">
              <strong>Excluded donors:</strong>{" "}
              {ranking.rejected_donors.map((rj) => `${rj.from_outlet_id} (${rj.reason})`).join(" · ")}
            </div>
          )}
        </div>
      )}

      {/* Optional Editable travel_minutes Table */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div>
            <h3 className="text-sm font-bold text-slate-900">Outlet Travel Times (Optional — Blank = Whole Days)</h3>
            <p className="text-[11px] text-slate-500">
              No coordinates or fake minutes are invented. Owner may enter real driving minutes per pair below.
            </p>
          </div>
          {!isOwner && <Badge tone="warning">Owner edits only</Badge>}
        </div>
        <div className="overflow-x-auto max-h-60 overflow-y-auto">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 border-b border-slate-200 text-left sticky top-0">
              <tr>
                <th className="px-2 py-1.5">Route</th>
                <th className="px-2 py-1.5">Lead (days)</th>
                <th className="px-2 py-1.5">Current ETA</th>
                <th className="px-2 py-1.5">travel_minutes</th>
                {isOwner && <th className="px-2 py-1.5 text-right">Save</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 tabular-nums">
              {routes.slice(0, 20).map((r) => {
                const key = `${r.from_outlet_id}_${r.to_outlet_id}`;
                return (
                  <tr key={key}>
                    <td className="px-2 py-1 font-medium">{r.from_outlet_id} → {r.to_outlet_id}</td>
                    <td className="px-2 py-1">{r.lead_time_days}d</td>
                    <td className="px-2 py-1"><Badge tone={r.travel_minutes ? "success" : "warning"}>{r.eta_label}</Badge></td>
                    <td className="px-2 py-1">
                      {isOwner ? (
                        <input
                          type="number"
                          min="1"
                          max="1440"
                          placeholder="blank"
                          value={travelDrafts[key] ?? ""}
                          onChange={(e) => setTravelDrafts((prev) => ({ ...prev, [key]: e.target.value }))}
                          className="w-20 border border-slate-300 rounded px-1.5 py-0.5 text-xs"
                        />
                      ) : (
                        <span>{r.travel_minutes ?? "—"}</span>
                      )}
                    </td>
                    {isOwner && (
                      <td className="px-2 py-1 text-right">
                        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSaveTravelTime(r.from_outlet_id, r.to_outlet_id)}>
                          Save
                        </Button>
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
