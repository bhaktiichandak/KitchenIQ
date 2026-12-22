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
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { useToast } from "../components/ui/Toast";
import { formatShortDate, friendlyError, orderStatusLabel, policyLabel } from "../lib/labels";

export default function RecommendationsPage() {
  const { showToast } = useToast();
  const [policy, setPolicy] = useState<"baseline_sS" | "proposed_heuristic">("baseline_sS");
  const [origin, setOrigin] = useState("");
  const [outletId, setOutletId] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 25;

  const [data, setData] = useState<RecommendationsResponse | null>(null);
  const [auditRows, setAuditRows] = useState<AuditEntry[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [activeRec, setActiveRec] = useState<{ rec: RecommendationRow; action: "approve" | "reject" } | null>(null);
  const [actor, setActor] = useState("Cafe Manager");
  const [reason, setReason] = useState("Reviewed in Dec 2025 replay");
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
      .catch((err) => setError(friendlyError(err)));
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
    try {
      await submitDecision(activeRec.rec.id, activeRec.action, actor.trim() || "Cafe Manager", reason.trim());
      showToast(
        activeRec.action === "approve"
          ? `Recorded approval for ${activeRec.rec.ingredient_name}.`
          : `Recorded rejection for ${activeRec.rec.ingredient_name}.`
      );
      setActiveRec(null);
      load();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">Past Approvals</h1>
            <Badge tone="neutral">Dec 2025 replay</Badge>
          </div>
          <p className="text-sm text-slate-600">
            Historical suggestions from the simulation. Saved locally only — no real orders are sent.
          </p>
        </div>

        <div className="flex gap-1 bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs">
          {(["baseline_sS", "proposed_heuristic"] as const).map((p) => (
            <button
              key={p}
              type="button"
              onClick={() => setPolicy(p)}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                policy === p ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {policyLabel(p)}
            </button>
          ))}
        </div>
      </header>

      <div className="bg-white rounded-xl border border-slate-200 p-3 shadow-xs flex flex-wrap gap-2.5 items-center text-xs">
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All plan dates</option>
          {(data?.facets.origins ?? []).map((o) => <option key={o} value={o}>As of {formatShortDate(o)}</option>)}
        </select>
        <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All outlets</option>
          {(data?.facets.outlets ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All statuses</option>
          {(data?.facets.statuses ?? []).map((s) => <option key={s} value={s}>{orderStatusLabel(s).label}</option>)}
        </select>
        {data && (
          <div className="ml-auto flex flex-wrap gap-1.5">
            {Object.entries(data.status_counts_all).map(([st, cnt]) => {
              const label = orderStatusLabel(st);
              return (
                <Badge key={st} tone={label.tone}>
                  {label.label}: {cnt}
                </Badge>
              );
            })}
          </div>
        )}
      </div>

      {error && <EmptyState tone="danger" title="Couldn't load replay suggestions" description={error} />}

      {activeRec && (
        <form onSubmit={handleSubmitDecision} className="rounded-xl border-2 border-indigo-500 bg-indigo-50/60 p-4 space-y-3">
          <div className="text-sm font-semibold text-slate-900">
            {activeRec.action === "approve" ? "Approve" : "Reject"}: {activeRec.rec.outlet_id} · {activeRec.rec.ingredient_name}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
            <label className="block">
              <span className="font-medium text-slate-700">Your name</span>
              <input required value={actor} onChange={(e) => setActor(e.target.value)} className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm" />
            </label>
            <label className="block">
              <span className="font-medium text-slate-700">Reason</span>
              <input required value={reason} onChange={(e) => setReason(e.target.value)} className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm" />
            </label>
          </div>
          <div className="flex gap-2">
            <Button type="submit" variant={activeRec.action === "approve" ? "success" : "danger"} disabled={submitting}>
              {submitting ? "Saving…" : `Confirm ${activeRec.action}`}
            </Button>
            <Button variant="secondary" onClick={() => setActiveRec(null)}>Cancel</Button>
          </div>
        </form>
      )}

      <div className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr className="text-left">
              <th className="px-3 py-2.5">Plan date</th>
              <th className="px-3 py-2.5">Outlet / Ingredient</th>
              <th className="px-3 py-2.5 text-right">Qty</th>
              <th className="px-3 py-2.5 text-right">Cost</th>
              <th className="px-3 py-2.5">Status</th>
              <th className="px-3 py-2.5 text-right">Action</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data?.rows ?? []).map((r) => {
              const disabled = r.status !== "proposed";
              const st = orderStatusLabel(r.status);
              return (
                <tr key={r.id} className="hover:bg-slate-50 align-top">
                  <td className="px-3 py-2.5 tabular-nums whitespace-nowrap">{formatShortDate(r.origin)}</td>
                  <td className="px-3 py-2.5">
                    <div className="font-medium text-slate-900">{r.outlet_id} · {r.ingredient_name}</div>
                    <div className="text-[11px] text-slate-500 max-w-md mt-0.5">{r.numeric_justification}</div>
                    {r.conflict_approved_by && (
                      <div className="text-[11px] text-amber-800 mt-1">
                        Already approved under the other rule.
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-2.5 text-right tabular-nums whitespace-nowrap">{formatNum(r.quantity)} {r.unit}</td>
                  <td className="px-3 py-2.5 text-right tabular-nums whitespace-nowrap">{formatInr(r.cost_inr)}</td>
                  <td className="px-3 py-2.5"><Badge tone={st.tone}>{st.label}</Badge></td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-right">
                    <div className="inline-flex gap-1.5">
                      <Button
                        size="sm"
                        variant="success"
                        disabled={disabled || Boolean(r.conflict_approved_by)}
                        onClick={() => setActiveRec({ rec: r, action: "approve" })}
                      >
                        Approve
                      </Button>
                      <Button
                        size="sm"
                        variant="danger"
                        disabled={disabled}
                        onClick={() => setActiveRec({ rec: r, action: "reject" })}
                      >
                        Reject
                      </Button>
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
            <Button size="sm" variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Previous</Button>
            <Button size="sm" variant="secondary" disabled={offset + limit >= data.total} onClick={() => setOffset(offset + limit)}>Next</Button>
          </div>
        </div>
      )}

      <Collapsible title="Approval audit log" subtitle={`${auditRows.length} saved decisions`}>
        {auditRows.length === 0 ? (
          <p className="text-xs text-slate-500 mt-2">No replay approvals or rejections recorded yet.</p>
        ) : (
          <div className="overflow-x-auto mt-2">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-2 pr-3">Rule</th>
                  <th className="py-2 pr-3">Change</th>
                  <th className="py-2 pr-3">By</th>
                  <th className="py-2 pr-3">Reason</th>
                  <th className="py-2">Time</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {auditRows.map((a) => (
                  <tr key={a.audit_id}>
                    <td className="py-2 pr-3">{policyLabel(a.policy_source)}</td>
                    <td className="py-2 pr-3">{orderStatusLabel(a.previous_status).label} → <strong>{orderStatusLabel(a.new_status).label}</strong></td>
                    <td className="py-2 pr-3">{a.actor}</td>
                    <td className="py-2 pr-3 text-slate-600">{a.reason}</td>
                    <td className="py-2 tabular-nums whitespace-nowrap text-slate-500">{a.timestamp_utc.slice(0, 16).replace("T", " ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Collapsible>
    </div>
  );
}
