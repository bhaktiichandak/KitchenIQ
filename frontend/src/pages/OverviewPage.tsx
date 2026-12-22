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
import { type DatasetName, type OverviewResponse, formatInr, formatNum, getOverview } from "../api";
import { Badge } from "../components/ui/Badge";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { DATASET_LABELS, TOOLTIPS, friendlyError, policyLabel } from "../lib/labels";

export default function OverviewPage({
  dataset,
  onDatasetChange,
}: {
  dataset: DatasetName;
  onDatasetChange: (d: DatasetName) => void;
}) {
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setData(null);
    setError(null);
    getOverview(dataset)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(friendlyError(err));
      });
    return () => {
      cancelled = true;
    };
  }, [dataset]);

  if (error) return <EmptyState tone="danger" title="Couldn't load replay overview" description={error} />;
  if (!data) return <div className="py-10 text-center text-sm text-slate-500">Loading Dec 2025 replay…</div>;

  const policies = data.optimization.primary_realized;
  const costChartData = policies.map((p) => ({
    policy: policyLabel(p.policy),
    "Before credits": p.total_cost_no_salvage_inr,
    "With leftover credit": p.total_cost_with_salvage_inr,
    "Full total": p.total_cost_with_salvage_and_intransit_inr,
  }));

  const riskEval = data.unmitigated_risk.eval;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 flex items-center gap-2">
            Dec 2025 Replay — {DATASET_LABELS[dataset]}
            <InfoTooltip text={TOOLTIPS.decReplay} label="About this replay" />
          </h1>
          <p className="text-sm text-slate-600">
            Compares ordering rules over Dec 1–28, 2025 (sample data). Lower total cost is better.
          </p>
        </div>

        {/* Mobile scenario switch */}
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

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {policies.map((p) => {
          const isDefault = p.policy === data.default_policy;
          return (
            <div
              key={p.policy}
              className={`rounded-xl border p-4 bg-white shadow-xs ${
                isDefault ? "border-indigo-500 ring-1 ring-indigo-500/20" : "border-slate-200"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold text-slate-900">{policyLabel(p.policy)}</span>
                {isDefault && <Badge tone="info">Default</Badge>}
                {p.policy === "proposed_heuristic" && <Badge tone="neutral">Alternative</Badge>}
              </div>
              <div className="text-2xl font-bold mt-2 tabular-nums text-slate-900">
                {formatInr(p.total_cost_with_salvage_and_intransit_inr)}
              </div>
              <div className="text-[11px] text-slate-500">Total simulated cost (incl. leftover &amp; incoming credit)</div>
              <dl className="grid grid-cols-3 gap-2 mt-4 pt-3 border-t border-slate-100 text-xs">
                <div>
                  <dt className="text-slate-500">In stock</dt>
                  <dd className="font-semibold tabular-nums">{formatNum(p.service_level_pct)}%</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Shortages</dt>
                  <dd className="font-semibold tabular-nums">{formatNum(p.stockout_freq_pct)}%</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Waste</dt>
                  <dd className="font-semibold tabular-nums">{formatNum(p.expiry_waste_qty)}</dd>
                </div>
              </dl>
            </div>
          );
        })}
      </div>

      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
        <h2 className="text-sm font-semibold text-slate-900 mb-1">Cost comparison by ordering rule</h2>
        <p className="text-xs text-slate-500 mb-3">
          Compares total simulated spend with and without credit for remaining and on-the-way stock.
        </p>
        <div className="h-72">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={costChartData}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="policy" tick={{ fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => `${(v / 1e6).toFixed(1)}M`} />
              <Tooltip formatter={(val) => formatInr(Number(val))} />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Bar dataKey="Before credits" fill="#94a3b8" radius={[3, 3, 0, 0]} />
              <Bar dataKey="With leftover credit" fill="#6366f1" radius={[3, 3, 0, 0]} />
              <Bar dataKey="Full total" fill="#0f172a" radius={[3, 3, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </section>

      <Collapsible
        title="Risk score & simulation notes"
        subtitle="Technical evaluation metrics and known limitations"
      >
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs mt-2 mb-4">
          <div className="p-2.5 rounded-lg bg-slate-50">
            <div className="text-slate-500">Observed shortage rate</div>
            <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.observed_stockout_rate, 4)}</div>
          </div>
          <div className="p-2.5 rounded-lg bg-slate-50">
            <div className="text-slate-500">Avg predicted chance</div>
            <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.mean_mc_predicted_prob, 4)}</div>
          </div>
          <div className="p-2.5 rounded-lg bg-slate-50">
            <div className="text-slate-500 flex items-center gap-1">
              Error score
              <InfoTooltip text={TOOLTIPS.brierScore} label="About error score" />
            </div>
            <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.brier_all, 4)}</div>
          </div>
          <div className="p-2.5 rounded-lg bg-slate-50">
            <div className="text-slate-500">Uncertain items ({riskEval.uncertain_count})</div>
            <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.brier_uncertain, 4)}</div>
          </div>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
          {data.limitations.map((lim) => (
            <div key={lim.title} className="p-3 rounded-lg bg-slate-50 border border-slate-100 text-xs">
              <div className="font-semibold text-slate-800">{lim.title}</div>
              <div className="text-slate-600 mt-0.5">{lim.detail}</div>
            </div>
          ))}
        </div>
      </Collapsible>
    </div>
  );
}
