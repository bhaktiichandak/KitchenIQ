import { useCallback, useEffect, useState } from "react";
import {
  type AuditEntry,
  type RecommendationRow,
  type RecommendationsResponse,
  formatInr,
  formatNum,
  getAuditLog,
  getRecommendations,
  submitDecision,
} from "../api";

const STATUS_BADGE: Record<string, string> = {
  proposed: "bg-slate-100 text-slate-700",
  approved: "bg-emerald-100 text-emerald-800",
  rejected: "bg-red-100 text-red-800",
};

export default function RecommendationsPage() {
  const [policy, setPolicy] = useState<"baseline_sS" | "proposed_heuristic">("baseline_sS");
  const [origin, setOrigin] = useState("");
  const [outletId, setOutletId] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 25;

  const [data, setData] = useState<RecommendationsResponse | null>(null);
  const [auditRows, setAuditRows] = useState<AuditEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  // Active inline approval/reject form state
  const [activeRec, setActiveRec] = useState<{ rec: RecommendationRow; action: "approve" | "reject" } | null>(null);
  const [actor, setActor] = useState("");
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(() => {
    setError(null);
    Promise.all([
      getRecommendations({ policy, origin, outlet_id: outletId, status: statusFilter, limit, offset }),
      getAuditLog(),
    ])
      .then(([recRes, auditRes]) => {
        setData(recRes);
        setAuditRows(auditRes.rows);
      })
      .catch((err) => setError(String(err)));
  }, [policy, origin, outletId, statusFilter, offset]);

  useEffect(() => {
    setOffset(0);
  }, [policy, origin, outletId, statusFilter]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleSubmitDecision(e: React.FormEvent) {
    e.preventDefault();
    if (!activeRec) return;
    setSubmitting(true);
    setError(null);
    setFeedback(null);
    try {
      const entry = await submitDecision(activeRec.rec.id, activeRec.action, actor.trim(), reason.trim());
      setFeedback(`Audit #${entry.audit_id}: ${entry.rec_id} -> ${entry.new_status} by ${entry.actor}`);
      setActiveRec(null);
      setActor("");
      setReason("");
      load();
    } catch (err) {
      setError(String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-5">
      <header className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="text-2xl font-semibold tracking-tight flex items-center gap-2">
            Recommendations & Approval
            <span className="text-xs px-2 py-0.5 rounded bg-slate-900 text-white font-medium">warmup only</span>
          </h1>
          <div className="flex gap-1 bg-white border border-slate-300 rounded-lg p-0.5 text-xs">
            <button
              onClick={() => setPolicy("baseline_sS")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                policy === "baseline_sS" ? "bg-indigo-600 text-white" : "text-slate-700 hover:bg-slate-100"
              }`}
            >
              baseline_sS (Default)
            </button>
            <button
              onClick={() => setPolicy("proposed_heuristic")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                policy === "proposed_heuristic" ? "bg-slate-800 text-white" : "text-slate-700 hover:bg-slate-100"
              }`}
            >
              proposed_heuristic (Alternative)
            </button>
          </div>
        </div>

        <div className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2 text-xs text-red-900 font-medium">
          {data?.auth_warning ?? "Simulated approval only — typed name is NOT authenticated. No real order is executed."}
        </div>
        {data && (
          <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs text-indigo-900">
            <span className="font-semibold">{data.policy_label}:</span> {data.scope_note}
          </div>
        )}
      </header>

      <div className="bg-white rounded-xl border border-slate-200 p-3 shadow-sm flex flex-wrap gap-3 items-center text-xs">
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All origins</option>
          {(data?.facets.origins ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All outlets</option>
          {(data?.facets.outlets ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All statuses</option>
          {(data?.facets.statuses ?? []).map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        {data && (
          <div className="ml-auto flex gap-2 text-[11px]">
            {Object.entries(data.status_counts_all).map(([st, cnt]) => (
              <span key={st} className={`px-2 py-0.5 rounded-full font-medium ${STATUS_BADGE[st] ?? "bg-slate-100"}`}>
                {st}: {cnt}
              </span>
            ))}
          </div>
        )}
      </div>

      {feedback && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs">{feedback}</div>}
      {error && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{error}</div>}

      {activeRec && (
        <form onSubmit={handleSubmitDecision} className="bg-white rounded-xl border-2 border-indigo-500 p-4 shadow-sm space-y-3">
          <div className="text-sm font-semibold">
            {activeRec.action === "approve" ? "Approve" : "Reject"} {activeRec.rec.id} ({activeRec.rec.outlet_id} • {activeRec.rec.ingredient_name})
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
            <label className="block">
              <span className="text-slate-600 font-medium">Reviewer Name (NOT authenticated)</span>
              <input
                required
                value={actor}
                onChange={(e) => setActor(e.target.value)}
                placeholder="e.g. Ops Manager"
                className="mt-1 w-full border border-slate-300 rounded-md px-2.5 py-1.5"
              />
            </label>
            <label className="block">
              <span className="text-slate-600 font-medium">Reason (required for audit log)</span>
              <input
                required
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Enter justification…"
                className="mt-1 w-full border border-slate-300 rounded-md px-2.5 py-1.5"
              />
            </label>
          </div>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={submitting}
              className={`px-3 py-1.5 rounded-md text-xs font-medium text-white cursor-pointer ${
                activeRec.action === "approve" ? "bg-emerald-600 hover:bg-emerald-700" : "bg-red-600 hover:bg-red-700"
              }`}
            >
              {submitting ? "Saving…" : `Confirm ${activeRec.action}`}
            </button>
            <button
              type="button"
              onClick={() => setActiveRec(null)}
              className="px-3 py-1.5 rounded-md text-xs border border-slate-300 bg-white cursor-pointer"
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr className="text-left">
              <th className="px-3 py-2">ID</th>
              <th className="px-3 py-2">Origin</th>
              <th className="px-3 py-2">Outlet / Ingredient</th>
              <th className="px-3 py-2">Type</th>
              <th className="px-3 py-2 text-right">Qty</th>
              <th className="px-3 py-2 text-right">Cost</th>
              <th className="px-3 py-2">Status</th>
              <th className="px-3 py-2">Action</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data?.rows ?? []).map((r) => {
              const disabled = r.status !== "proposed";
              return (
                <tr key={r.id} className="hover:bg-slate-50 align-top">
                  <td className="px-3 py-2 font-mono text-[11px] whitespace-nowrap">{r.id}</td>
                  <td className="px-3 py-2 tabular-nums whitespace-nowrap">{r.origin}</td>
                  <td className="px-3 py-2">
                    <div className="font-medium">{r.outlet_id} • {r.ingredient_name} ({r.ingredient_id})</div>
                    <div className="text-[11px] text-slate-500 max-w-md mt-0.5">{r.numeric_justification}</div>
                    {r.conflict_approved_by && (
                      <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded px-1.5 py-0.5 mt-1 inline-block">
                        Cross-policy conflict: already approved {r.conflict_approved_by}
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-2 whitespace-nowrap">{r.type}</td>
                  <td className="px-3 py-2 text-right tabular-nums whitespace-nowrap">{formatNum(r.quantity)} {r.unit}</td>
                  <td className="px-3 py-2 text-right tabular-nums whitespace-nowrap">{formatInr(r.cost_inr)}</td>
                  <td className="px-3 py-2">
                    <span className={`px-2 py-0.5 rounded-full font-medium ${STATUS_BADGE[r.status] ?? "bg-slate-100"}`}>
                      {r.status}
                    </span>
                  </td>
                  <td className="px-3 py-2 whitespace-nowrap">
                    <div className="flex gap-1.5">
                      <button
                        disabled={disabled || Boolean(r.conflict_approved_by)}
                        onClick={() => { setActiveRec({ rec: r, action: "approve" }); setError(null); setFeedback(null); }}
                        className="px-2 py-1 rounded bg-emerald-600 text-white disabled:opacity-35 cursor-pointer"
                      >
                        Approve
                      </button>
                      <button
                        disabled={disabled}
                        onClick={() => { setActiveRec({ rec: r, action: "reject" }); setError(null); setFeedback(null); }}
                        className="px-2 py-1 rounded bg-red-600 text-white disabled:opacity-35 cursor-pointer"
                      >
                        Reject
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {data && (
        <div className="flex items-center justify-between text-xs text-slate-600">
          <span>Showing {data.total === 0 ? 0 : offset + 1}–{Math.min(offset + limit, data.total)} of {data.total}</span>
          <div className="flex gap-2">
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))} className="px-3 py-1 rounded border border-slate-300 bg-white disabled:opacity-40 cursor-pointer">
              Previous
            </button>
            <button disabled={offset + limit >= data.total} onClick={() => setOffset(offset + limit)} className="px-3 py-1 rounded border border-slate-300 bg-white disabled:opacity-40 cursor-pointer">
              Next
            </button>
          </div>
        </div>
      )}

      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
        <h2 className="text-sm font-semibold mb-2">Approval Audit Log ({auditRows.length} entries)</h2>
        {auditRows.length === 0 ? (
          <p className="text-xs text-slate-500">No simulated approvals or rejections recorded yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-1.5 pr-3">#</th>
                  <th className="py-1.5 pr-3">Rec ID</th>
                  <th className="py-1.5 pr-3">Policy</th>
                  <th className="py-1.5 pr-3">Transition</th>
                  <th className="py-1.5 pr-3">Actor (unauth)</th>
                  <th className="py-1.5 pr-3">Reason</th>
                  <th className="py-1.5">Timestamp (UTC)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {auditRows.map((a) => (
                  <tr key={a.audit_id}>
                    <td className="py-1.5 pr-3 tabular-nums">{a.audit_id}</td>
                    <td className="py-1.5 pr-3 font-mono text-[11px]">{a.rec_id}</td>
                    <td className="py-1.5 pr-3">{a.policy_source}</td>
                    <td className="py-1.5 pr-3">{a.previous_status} → <span className="font-semibold">{a.new_status}</span></td>
                    <td className="py-1.5 pr-3">{a.actor}</td>
                    <td className="py-1.5 pr-3">{a.reason}</td>
                    <td className="py-1.5 tabular-nums whitespace-nowrap text-slate-500">{a.timestamp_utc}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
