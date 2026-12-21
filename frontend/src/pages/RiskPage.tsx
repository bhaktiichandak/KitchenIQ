import { useEffect, useState } from "react";
import { type DatasetName, type RiskResponse, formatNum, getRisk } from "../api";

const CLASS_STYLE: Record<string, string> = {
  critical: "bg-red-100 text-red-800",
  high: "bg-orange-100 text-orange-800",
  medium: "bg-amber-100 text-amber-800",
  low: "bg-emerald-100 text-emerald-800",
};

export default function RiskPage({ dataset }: { dataset: DatasetName }) {
  const [origin, setOrigin] = useState("");
  const [outletId, setOutletId] = useState("");
  const [riskClass, setRiskClass] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 25;

  const [data, setData] = useState<RiskResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setOffset(0);
  }, [dataset, origin, outletId, riskClass, search]);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    getRisk({ dataset, origin, outlet_id: outletId, risk_class: riskClass, search, limit, offset })
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [dataset, origin, outletId, riskClass, search, offset]);

  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Unmitigated Stock-Out Risk ({dataset}_v3)</h1>
        <p className="text-sm text-slate-600 mt-1">
          {data?.risk_type ?? "Loading…"} • Source: <code className="text-xs bg-slate-200/70 px-1.5 py-0.5 rounded">{data?.source_file ?? ""}</code>
        </p>
      </header>

      {data && (
        <div className="flex flex-wrap gap-2">
          {Object.entries(data.class_counts_all).map(([cls, cnt]) => (
            <span key={cls} className={`text-xs font-medium px-2.5 py-1 rounded-full ${CLASS_STYLE[cls] ?? "bg-slate-100 text-slate-700"}`}>
              {cls}: {cnt}
            </span>
          ))}
        </div>
      )}

      <div className="bg-white rounded-xl border border-slate-200 p-3 shadow-sm flex flex-wrap gap-3 items-center text-xs">
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All origins</option>
          {(data?.facets.origins ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All outlets</option>
          {(data?.facets.outlets ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={riskClass} onChange={(e) => setRiskClass(e.target.value)} className="border border-slate-300 rounded-md px-2.5 py-1.5">
          <option value="">All risk classes</option>
          {(data?.facets.risk_classes ?? []).map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search ingredient or outlet…"
          className="border border-slate-300 rounded-md px-2.5 py-1.5 min-w-52"
        />
        <span className="ml-auto text-slate-500 tabular-nums">{data ? `${data.total} matching rows` : ""}</span>
      </div>

      {error && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{error}</div>}

      <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr className="text-left">
              <th className="px-3 py-2">Origin</th>
              <th className="px-3 py-2">Outlet</th>
              <th className="px-3 py-2">Ingredient</th>
              <th className="px-3 py-2">Class</th>
              <th className="px-3 py-2 text-right">SO Prob</th>
              <th className="px-3 py-2 text-right">Exp Shortage</th>
              <th className="px-3 py-2 text-right">P90 Shortage</th>
              <th className="px-3 py-2">Earliest SO</th>
              <th className="px-3 py-2 text-right">Opening Usable</th>
              <th className="px-3 py-2 text-right">Days Cover</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data?.rows ?? []).map((r) => (
              <tr key={`${r.origin}-${r.outlet_id}-${r.ingredient_id}`} className="hover:bg-slate-50">
                <td className="px-3 py-2 tabular-nums whitespace-nowrap">{r.origin}</td>
                <td className="px-3 py-2 font-medium">{r.outlet_id}</td>
                <td className="px-3 py-2">
                  <span className="font-medium">{r.ingredient_name}</span>{" "}
                  <span className="text-slate-400">({r.ingredient_id})</span>
                </td>
                <td className="px-3 py-2">
                  <span className={`px-2 py-0.5 rounded-full font-medium ${CLASS_STYLE[r.risk_class] ?? ""}`}>{r.risk_class}</span>
                </td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.stockout_prob_horizon, 4)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_shortage_qty)} {r.unit}</td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.shortage_p90_qty)} {r.unit}</td>
                <td className="px-3 py-2 tabular-nums whitespace-nowrap">{r.earliest_likely_stockout_date || "—"}</td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.opening_usable_qty)} {r.unit}</td>
                <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_days_of_cover)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {data && (
        <div className="flex items-center justify-between text-xs text-slate-600">
          <span>Showing {data.total === 0 ? 0 : offset + 1}–{Math.min(offset + limit, data.total)} of {data.total}</span>
          <div className="flex gap-2">
            <button
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - limit))}
              className="px-3 py-1 rounded border border-slate-300 bg-white disabled:opacity-40 cursor-pointer"
            >
              Previous
            </button>
            <button
              disabled={offset + limit >= data.total}
              onClick={() => setOffset(offset + limit)}
              className="px-3 py-1 rounded border border-slate-300 bg-white disabled:opacity-40 cursor-pointer"
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
