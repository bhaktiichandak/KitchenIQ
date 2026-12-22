import { useEffect, useState } from "react";
import { type DatasetName, type RiskResponse, formatNum, getRisk } from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { EmptyState } from "../components/ui/EmptyState";
import { DATASET_LABELS, formatShortDate, friendlyError, riskLabel } from "../lib/labels";

export default function RiskPage({
  dataset,
  onDatasetChange,
}: {
  dataset: DatasetName;
  onDatasetChange: (d: DatasetName) => void;
}) {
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
        if (!cancelled) setError(friendlyError(err));
      });
    return () => {
      cancelled = true;
    };
  }, [dataset, origin, outletId, riskClass, search, offset]);

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900">
            Risk Log — {DATASET_LABELS[dataset]}
          </h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Estimated 7-day chance of running out if no new orders are placed (Dec 2025 replay).
          </p>
        </div>

        <div className="sm:hidden flex gap-1 bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs">
          {(["warmup", "stress"] as DatasetName[]).map((ds) => (
            <button
              key={ds}
              type="button"
              onClick={() => onDatasetChange(ds)}
              className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${
                dataset === ds ? "bg-slate-900 text-white" : "text-slate-700"
              }`}
            >
              {DATASET_LABELS[ds]}
            </button>
          ))}
        </div>
      </header>

      {data && (
        <div className="flex flex-wrap gap-2">
          {Object.entries(data.class_counts_all).map(([cls, cnt]) => {
            const mapped = riskLabel(cls);
            return (
              <Badge key={cls} tone={mapped.tone}>
                {mapped.label}: {cnt}
              </Badge>
            );
          })}
        </div>
      )}

      <div className="bg-white rounded-xl border border-slate-200 p-3 shadow-xs flex flex-wrap gap-2.5 items-center text-xs">
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All plan dates</option>
          {(data?.facets.origins ?? []).map((o) => <option key={o} value={o}>As of {formatShortDate(o)}</option>)}
        </select>
        <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All outlets</option>
          {(data?.facets.outlets ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
        <select value={riskClass} onChange={(e) => setRiskClass(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
          <option value="">All urgency levels</option>
          {(data?.facets.risk_classes ?? []).map((c) => <option key={c} value={c}>{riskLabel(c).label}</option>)}
        </select>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search ingredient…"
          className="border border-slate-300 rounded-lg px-2.5 py-1.5 flex-1 min-w-[160px]"
        />
        <span className="text-slate-500 tabular-nums ml-auto">{data ? `${data.total} rows` : ""}</span>
      </div>

      {error && <EmptyState tone="danger" title="Couldn't load risk log" description={error} />}

      <div className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr className="text-left">
              <th className="px-3 py-2.5">Plan date</th>
              <th className="px-3 py-2.5">Outlet</th>
              <th className="px-3 py-2.5">Ingredient</th>
              <th className="px-3 py-2.5">Urgency</th>
              <th className="px-3 py-2.5 text-right">Run-out chance</th>
              <th className="px-3 py-2.5 text-right">Expected gap</th>
              <th className="px-3 py-2.5">Earliest date</th>
              <th className="px-3 py-2.5 text-right">Days left</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {(data?.rows ?? []).map((r) => {
              const mapped = riskLabel(r.risk_class);
              return (
                <tr key={`${r.origin}-${r.outlet_id}-${r.ingredient_id}`} className="hover:bg-slate-50">
                  <td className="px-3 py-2 tabular-nums whitespace-nowrap">{formatShortDate(r.origin)}</td>
                  <td className="px-3 py-2 font-medium">{r.outlet_id}</td>
                  <td className="px-3 py-2 font-medium text-slate-900">{r.ingredient_name}</td>
                  <td className="px-3 py-2"><Badge tone={mapped.tone}>{mapped.label}</Badge></td>
                  <td className="px-3 py-2 text-right tabular-nums">{Math.round(r.stockout_prob_horizon * 100)}%</td>
                  <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_shortage_qty)} {r.unit}</td>
                  <td className="px-3 py-2 tabular-nums whitespace-nowrap">{formatShortDate(r.earliest_likely_stockout_date)}</td>
                  <td className="px-3 py-2 text-right tabular-nums">{formatNum(r.expected_days_of_cover, 1)}d</td>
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
            <Button size="sm" variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>
              Previous
            </Button>
            <Button size="sm" variant="secondary" disabled={offset + limit >= data.total} onClick={() => setOffset(offset + limit)}>
              Next
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
