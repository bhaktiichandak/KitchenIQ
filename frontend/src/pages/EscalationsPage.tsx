import { useEffect, useState } from "react";
import { type EscalationsResponse, formatNum, getEscalations } from "../api";

const TABS = [
  { id: "URGENT", label: "URGENT (a)" },
  { id: "DELAYED_PIPELINE", label: "DELAYED_PIPELINE (b)" },
  { id: "OTHER", label: "OTHER (human review)" },
  { id: "LATER_ORDER_EXPECTED", label: "LATER_ORDER_EXPECTED (c)" },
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
        if (!cancelled) setError(String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [category, origin, outletId, search]);

  const totals = data?.summary.totals ?? {};

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight flex items-center gap-2">
            Escalations & Triage
            <span className="text-xs px-2 py-0.5 rounded bg-slate-900 text-white font-medium">warmup only</span>
          </h1>
          <p className="text-sm text-slate-600 mt-1">{data?.note ?? "Loading triage summary…"}</p>
        </div>
        {data && (
          <div className="text-xs text-slate-600 bg-white border border-slate-200 rounded-lg px-3 py-2">
            Critical/high: <span className="font-semibold">{data.summary.total_critical_high_items}</span> • Day-0 covered:{" "}
            <span className="font-semibold">{data.summary.covered_by_baseline_day0}</span> • Unrecommended:{" "}
            <span className="font-semibold">{data.summary.unrecommended_critical_high}</span>
          </div>
        )}
      </header>

      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => {
          const active = category === t.id;
          return (
            <button
              key={t.id}
              onClick={() => setCategory(t.id)}
              className={`px-3 py-2 rounded-lg text-xs font-medium border cursor-pointer transition ${
                active
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
              }`}
            >
              {t.label}
              {totals[t.id] !== undefined && (
                <span className={`ml-2 px-1.5 py-0.5 rounded ${active ? "bg-white/20" : "bg-slate-100"}`}>
                  {totals[t.id]}
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div className="bg-white rounded-xl border border-slate-200 p-3 shadow-sm flex flex-wrap gap-3 items-center text-xs">
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All origins</option>
          {(data?.facets.origins ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All outlets</option>
          {(data?.facets.outlets ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search ingredient or outlet…"
          className="border border-slate-300 rounded-md px-2.5 py-1.5 min-w-52"
        />
        <span className="ml-auto text-slate-500">{data ? `${data.total} items in ${category}` : ""}</span>
      </div>

      {error && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{error}</div>}

      <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr className="text-left">
              {(category === "URGENT" || category === "DELAYED_PIPELINE") && <th className="px-3 py-2">Rank</th>}
              <th className="px-3 py-2">Origin</th>
              <th className="px-3 py-2">Outlet</th>
              <th className="px-3 py-2">Ingredient</th>
              <th className="px-3 py-2">Class</th>
              <th className="px-3 py-2 text-right">Shortage Before Arr</th>
              <th className="px-3 py-2 text-right">Exp 7d Shortage</th>
              <th className="px-3 py-2">Earliest SO</th>
              <th className="px-3 py-2 text-right">Overdue POs</th>
              <th className="px-3 py-2">Qty Invented</th>
              {category === "OTHER" && <th className="px-3 py-2">Review Reason</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data?.rows ?? []).map((r) => (
              <tr key={`${r.origin}-${r.outlet_id}-${r.ingredient_id}`} className="hover:bg-slate-50">
                {(category === "URGENT" || category === "DELAYED_PIPELINE") && (
                  <td className="px-3 py-2 font-semibold tabular-nums">#{r.escalation_rank ?? "—"}</td>
                )}
                <td className="px-3 py-2 tabular-nums whitespace-nowrap">{r.origin}</td>
                <td className="px-3 py-2 font-medium">{r.outlet_id}</td>
                <td className="px-3 py-2">
                  <span className="font-medium">{r.ingredient_name}</span>{" "}
                  <span className="text-slate-400">({r.ingredient_id})</span>
                </td>
                <td className="px-3 py-2">
                  <span className={`px-2 py-0.5 rounded-full font-medium ${r.risk_class === "critical" ? "bg-red-100 text-red-800" : "bg-orange-100 text-orange-800"}`}>
                    {r.risk_class}
                  </span>
                </td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_shortage_before_arrival)} {r.unit}</td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_shortage_qty)} {r.unit}</td>
                <td className="px-3 py-2 tabular-nums whitespace-nowrap">{r.earliest_likely_stockout_date || "—"}</td>
                <td className="px-3 py-2 text-right tabular-nums">{r.overdue_po_count}</td>
                <td className="px-3 py-2 font-mono text-[11px] text-slate-600">{r.recommended_qty_invented}</td>
                {category === "OTHER" && (
                  <td className="px-3 py-2 max-w-md text-slate-700">{r.review_reason}</td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
