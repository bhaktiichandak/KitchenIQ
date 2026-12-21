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

export default function OverviewPage({ dataset }: { dataset: DatasetName }) {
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
        if (!cancelled) setError(String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [dataset]);

  if (error) return <div className="p-4 rounded-lg bg-red-50 border border-red-200 text-red-800 text-sm">Error: {error}</div>;
  if (!data) return <div className="text-sm text-slate-500">Loading {dataset}_v3_fixed overview from API…</div>;

  const policies = data.optimization.primary_realized;
  const costChartData = policies.map((p) => ({
    policy: p.policy,
    "No Salvage": p.total_cost_no_salvage_inr,
    "On-Hand Salvage": p.total_cost_with_salvage_inr,
    "On-Hand + In-Transit": p.total_cost_with_salvage_and_intransit_inr,
  }));

  const mults = Array.from(new Set(data.optimization.sensitivity.map((s) => s.penalty_mult)));
  const sensChartData = mults.map((m) => {
    const entry: Record<string, string | number> = { mult: `${m}x` };
    for (const s of data.optimization.sensitivity) {
      if (s.penalty_mult === m) entry[s.policy] = s.total_cost_with_salvage_and_intransit_inr;
    }
    return entry;
  });

  const riskEval = data.unmitigated_risk.eval;
  const overdueEntries = Object.entries(data.unmitigated_risk.overdue_sensitivity);

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Overview — {data.dataset_label}</h1>
          <p className="text-sm text-slate-600 mt-1">
            Default policy: <span className="font-semibold text-slate-900">{data.default_policy}</span> •{" "}
            {data.banner.backtest_window} • {data.banner.realized_weather_note}
          </p>
        </div>
        <span className="text-xs px-2.5 py-1 rounded-full bg-indigo-50 border border-indigo-200 text-indigo-800 font-medium">
          Ranking changed across 0.5x/1x/2x? {String(data.optimization.ranking_changed_with_both)}
        </span>
      </header>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {policies.map((p) => {
          const isDefault = p.policy === data.default_policy;
          return (
            <div
              key={p.policy}
              className={`rounded-xl border p-4 bg-white shadow-sm ${
                isDefault ? "border-indigo-500 ring-1 ring-indigo-500/20" : "border-slate-200"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold text-slate-900">{p.policy}</span>
                {isDefault && (
                  <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800">
                    Default
                  </span>
                )}
                {p.policy === "proposed_heuristic" && (
                  <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-700">
                    Alternative
                  </span>
                )}
              </div>
              <div className="text-2xl font-bold mt-2 tabular-nums">
                {formatInr(p.total_cost_with_salvage_and_intransit_inr)}
              </div>
              <div className="text-[11px] text-slate-500">Full cutoff total (on-hand + in-transit credit)</div>
              <dl className="grid grid-cols-3 gap-2 mt-4 pt-3 border-t border-slate-100 text-xs">
                <div>
                  <dt className="text-slate-500">Service</dt>
                  <dd className="font-semibold tabular-nums">{formatNum(p.service_level_pct)}%</dd>
                </div>
                <div>
                  <dt className="text-slate-500">SO Freq</dt>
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

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <h2 className="text-sm font-semibold mb-1">Realized Demand — 3-Total Accounting Comparison (INR)</h2>
          <p className="text-xs text-slate-500 mb-3">1.0x stock-out penalty, causal v3_fixed replay</p>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={costChartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="policy" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => `${(v / 1e6).toFixed(1)}M`} />
                <Tooltip formatter={(val) => formatInr(Number(val))} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="No Salvage" fill="#94a3b8" radius={[3, 3, 0, 0]} />
                <Bar dataKey="On-Hand Salvage" fill="#6366f1" radius={[3, 3, 0, 0]} />
                <Bar dataKey="On-Hand + In-Transit" fill="#0f172a" radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <h2 className="text-sm font-semibold mb-1">Penalty Sensitivity — On-Hand + In-Transit Total (INR)</h2>
          <p className="text-xs text-slate-500 mb-3">0.5x, 1.0x, and 2.0x stock-out penalty multipliers</p>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={sensChartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="mult" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => `${(v / 1e6).toFixed(1)}M`} />
                <Tooltip formatter={(val) => formatInr(Number(val))} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="do_nothing" fill="#cbd5e1" radius={[3, 3, 0, 0]} />
                <Bar dataKey="baseline_sS" fill="#0f172a" radius={[3, 3, 0, 0]} />
                <Bar dataKey="proposed_heuristic" fill="#6366f1" radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <h2 className="text-sm font-semibold mb-3">Unmitigated Risk Evaluation ({data.dataset}_v3)</h2>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs mb-4">
            <div className="p-2.5 rounded-lg bg-slate-50">
              <div className="text-slate-500">Observed Rate</div>
              <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.observed_stockout_rate, 4)}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-50">
              <div className="text-slate-500">Mean Pred Prob</div>
              <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.mean_mc_predicted_prob, 4)}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-50">
              <div className="text-slate-500">Brier (All)</div>
              <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.brier_all, 4)}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-50">
              <div className="text-slate-500">Uncertain ({riskEval.uncertain_count})</div>
              <div className="text-base font-semibold tabular-nums">{formatNum(riskEval.brier_uncertain, 4)}</div>
            </div>
          </div>
          <h3 className="text-xs font-semibold text-slate-700 mb-2">Overdue Delay Assumption Sensitivity</h3>
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-slate-500 border-b border-slate-200">
                <th className="py-1.5">Assumption</th>
                <th className="py-1.5">Days past origin+1d</th>
                <th className="py-1.5">Mean Prob</th>
                <th className="py-1.5">Mean Shortage</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {overdueEntries.map(([name, entry]) => (
                <tr key={name}>
                  <td className="py-1.5 font-medium">{name}</td>
                  <td className="py-1.5 tabular-nums">[{entry.range_days[0]}, {entry.range_days[1]}]</td>
                  <td className="py-1.5 tabular-nums">{formatNum(entry.mean_stockout_prob, 4)}</td>
                  <td className="py-1.5 tabular-nums">{formatNum(entry.mean_expected_shortage, 4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <h2 className="text-sm font-semibold mb-3">Secondary MC Demand Eval (1.0x, On-Hand + In-Transit)</h2>
          <table className="w-full text-xs mb-4">
            <thead>
              <tr className="text-left text-slate-500 border-b border-slate-200">
                <th className="py-1.5">Policy</th>
                <th className="py-1.5">SL (%)</th>
                <th className="py-1.5">SO (%)</th>
                <th className="py-1.5">In-Transit Credit</th>
                <th className="py-1.5">Full Total</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.optimization.secondary_mc.map((p) => (
                <tr key={p.policy}>
                  <td className="py-1.5 font-medium">{p.policy}</td>
                  <td className="py-1.5 tabular-nums">{formatNum(p.service_level_pct)}</td>
                  <td className="py-1.5 tabular-nums">{formatNum(p.stockout_freq_pct)}</td>
                  <td className="py-1.5 tabular-nums">{formatInr(p.in_transit_credit_inr)}</td>
                  <td className="py-1.5 font-semibold tabular-nums">{formatInr(p.total_cost_with_salvage_and_intransit_inr)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="text-[11px] text-slate-500 border-t border-slate-100 pt-2">
            Warmup triage summary: {data.triage_warmup_summary.total_critical_high_items} critical/high items
            ({data.triage_warmup_summary.covered_by_baseline_day0} covered day-0, {data.triage_warmup_summary.unrecommended_critical_high} unrecommended;{" "}
            {data.triage_warmup_summary.totals.escalated_a_plus_b} escalated a+b, {data.triage_warmup_summary.totals.OTHER} OTHER).
          </div>
        </section>
      </div>

      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
        <h2 className="text-sm font-semibold mb-3">Known Limitations & Assumptions</h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {data.limitations.map((lim) => (
            <div key={lim.title} className="p-3 rounded-lg bg-slate-50 border border-slate-100 text-xs">
              <div className="font-semibold text-slate-800">{lim.title}</div>
              <div className="text-slate-600 mt-0.5">{lim.detail}</div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
