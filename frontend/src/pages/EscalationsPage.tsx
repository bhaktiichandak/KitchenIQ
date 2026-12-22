import { useEffect, useState } from "react";
import { type EscalationsResponse, formatNum, getEscalations } from "../api";
import { Badge } from "../components/ui/Badge";
import { EmptyState } from "../components/ui/EmptyState";
import { formatShortDate, friendlyError, riskLabel } from "../lib/labels";

const TABS = [
  { id: "URGENT", label: "Urgent" },
  { id: "DELAYED_PIPELINE", label: "Delayed delivery" },
  { id: "OTHER", label: "Needs review" },
  { id: "LATER_ORDER_EXPECTED", label: "Order later" },
] as const;

export default function EscalationsPage() {
  const [category, setCategory] = useState<string>("URGENT");
  const [origin, setOrigin] = useState("");
  const [outletId, setOutletId] = useState("");
  const [search, setSearch] = useState("");
  const [data, setData] = useState<EscalationsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    getEscalations({ category, origin, outlet_id: outletId, search })
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(friendlyError(err));
      });
    return () => {
      cancelled = true;
    };
  }, [category, origin, outletId, search]);

  const totals = data?.summary.totals ?? {};

  return (
    <div className="space-y-4">
      <header className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">Urgent Reviews</h1>
          <Badge tone="neutral">Normal operations replay</Badge>
        </div>
        <p className="text-sm text-slate-600">
          Shortage items from the Dec 2025 replay that cannot be fixed by a normal order in time.
        </p>
      </header>

      <div className="flex flex-wrap gap-1.5">
        {TABS.map((t) => {
          const active = category === t.id;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setCategory(t.id)}
              className={`px-3 py-1.5 rounded-full text-xs font-medium border cursor-pointer transition ${
                active
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
              }`}
            >
              {t.label}
              {totals[t.id] !== undefined && (
                <span className={`ml-1.5 tabular-nums ${active ? "text-slate-300" : "text-slate-400"}`}>
                  {totals[t.id]}
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div className="bg-white rounded-xl border border-slate-200 p-3 shadow-xs flex flex-wrap gap-2.5 items-center text-xs">
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All plan dates</option>
          {(data?.facets.origins ?? []).map((o) => <option key={o} value={o}>As of {formatShortDate(o)}</option>)}
        </select>
        <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All outlets</option>
          {(data?.facets.outlets ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search ingredient…"
          className="border border-slate-300 rounded-lg px-2.5 py-1.5 flex-1 min-w-[160px]"
        />
        <span className="text-slate-500 ml-auto">{data ? `${data.total} items` : ""}</span>
      </div>

      {error && <EmptyState tone="danger" title="Couldn't load urgent reviews" description={error} />}

      <div className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr className="text-left">
              {(category === "URGENT" || category === "DELAYED_PIPELINE") && <th className="px-3 py-2.5">Rank</th>}
              <th className="px-3 py-2.5">Plan date</th>
              <th className="px-3 py-2.5">Outlet</th>
              <th className="px-3 py-2.5">Ingredient</th>
              <th className="px-3 py-2.5">Urgency</th>
              <th className="px-3 py-2.5 text-right">Gap before delivery</th>
              <th className="px-3 py-2.5">Earliest date</th>
              <th className="px-3 py-2.5 text-right">Late orders</th>
              {category === "OTHER" && <th className="px-3 py-2.5">Reason</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data?.rows ?? []).map((r) => {
              const mapped = riskLabel(r.risk_class);
              return (
                <tr key={`${r.origin}-${r.outlet_id}-${r.ingredient_id}`} className="hover:bg-slate-50">
                  {(category === "URGENT" || category === "DELAYED_PIPELINE") && (
                    <td className="px-3 py-2 font-semibold tabular-nums">#{r.escalation_rank ?? "—"}</td>
                  )}
                  <td className="px-3 py-2 tabular-nums whitespace-nowrap">{formatShortDate(r.origin)}</td>
                  <td className="px-3 py-2 font-medium">{r.outlet_id}</td>
                  <td className="px-3 py-2 font-medium text-slate-900">{r.ingredient_name}</td>
                  <td className="px-3 py-2"><Badge tone={mapped.tone}>{mapped.label}</Badge></td>
                  <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_shortage_before_arrival)} {r.unit}</td>
                  <td className="px-3 py-2 tabular-nums whitespace-nowrap">{formatShortDate(r.earliest_likely_stockout_date)}</td>
                  <td className="px-3 py-2 text-right tabular-nums">{r.overdue_po_count}</td>
                  {category === "OTHER" && <td className="px-3 py-2 max-w-md text-slate-700">{r.review_reason}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
