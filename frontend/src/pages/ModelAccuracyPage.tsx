import { useEffect, useState } from "react";
import { type CafeLiveResponse, formatNum, getCafeLive } from "../api";
import { Badge } from "../components/ui/Badge";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { friendlyError } from "../lib/labels";

export default function ModelAccuracyPage({
  outletId,
  mode,
}: {
  outletId: string;
  mode: "synthetic" | "uploaded";
}) {
  const [data, setData] = useState<CafeLiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    getCafeLive(outletId, mode)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(friendlyError(err));
      });
    return () => {
      cancelled = true;
    };
  }, [outletId, mode]);

  if (error) {
    return <EmptyState tone="danger" title="Could not load accuracy report" description={error} />;
  }
  if (!data) {
    return <div className="text-sm text-slate-500 py-8 text-center">Loading accuracy report…</div>;
  }

  const bt = data.backtest_2026;
  if (!bt) {
    return (
      <EmptyState
        title="No accuracy report available yet"
        description="Run the 2026 forecast evaluation to compare KitchenIQ against last week's sales."
      />
    );
  }

  const winnerLabel = bt.winner_by_wape.toLowerCase().includes("lightgbm")
    ? "KitchenIQ forecast"
    : "Same day last week";

  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl sm:text-2xl font-semibold tracking-tight text-slate-900">
            Model Accuracy (2026 Check)
          </h1>
          <Badge tone="info">Winner: {winnerLabel}</Badge>
        </div>
        <p className="text-sm text-slate-600">
          Compares our sales forecast against a simple &ldquo;same day last week&rdquo; guess across{" "}
          {bt.n_origins} weekly test dates ({bt.first_origin} to {bt.last_origin}).
        </p>
        <div
          className={`inline-flex flex-wrap items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs ${
            bt.active_model_version && bt.calibrated_on_model && bt.active_model_version !== bt.calibrated_on_model
              ? "bg-amber-50 border-amber-300 text-amber-950"
              : "bg-slate-50 border-slate-200 text-slate-700"
          }`}
        >
          <span>
            {bt.calibration_note ??
              `Calibrated on model ${bt.calibrated_on_model ?? "v0_optimized_baseline"}; recheck after a model change.`}
          </span>
          {bt.active_model_version && bt.calibrated_on_model && bt.active_model_version !== bt.calibrated_on_model && (
            <strong className="font-semibold">
              (Active model is now {bt.active_model_version} — metrics above are stale until re-evaluated.)
            </strong>
          )}
        </div>
      </header>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <section className="bg-white rounded-xl border border-indigo-200 p-5 shadow-xs space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">KitchenIQ Forecast</h2>
            <Badge tone="success">More accurate</Badge>
          </div>
          <dl className="grid grid-cols-2 gap-3 text-xs">
            <div className="bg-slate-50 rounded-lg p-3">
              <dt className="text-slate-500 flex items-center gap-1">
                Typical % error
                <InfoTooltip text="WAPE (Weighted Absolute Percentage Error). Lower is better." />
              </dt>
              <dd className="text-xl font-bold tabular-nums mt-0.5">{formatNum(bt.lightgbm_p50.WAPE_pct)}%</dd>
            </div>
            <div className="bg-slate-50 rounded-lg p-3">
              <dt className="text-slate-500 flex items-center gap-1">
                Avg miss (plates)
                <InfoTooltip text="MAE (Mean Absolute Error) per dish per day." />
              </dt>
              <dd className="text-xl font-bold tabular-nums mt-0.5">{formatNum(bt.lightgbm_p50.MAE)}</dd>
            </div>
            <div className="bg-slate-50 rounded-lg p-3">
              <dt className="text-slate-500 flex items-center gap-1">
                Over / under guess
                <InfoTooltip text="Bias = predicted minus actual. Negative means slightly low." />
              </dt>
              <dd className="text-base font-semibold tabular-nums mt-0.5">{bt.lightgbm_p50.bias_pred_minus_act}</dd>
            </div>
            <div className="bg-slate-50 rounded-lg p-3">
              <dt className="text-slate-500 flex items-center gap-1">
                Range hit rate
                <InfoTooltip text="How often actual sales fell inside the Low–High range (P10–P90)." />
              </dt>
              <dd className="text-base font-semibold tabular-nums mt-0.5">{bt.lightgbm_p50.p10_p90_coverage_pct}%</dd>
            </div>
          </dl>
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">Same Day Last Week (Simple Baseline)</h2>
            <Badge tone="neutral">Reference</Badge>
          </div>
          <dl className="grid grid-cols-2 gap-3 text-xs">
            <div className="bg-slate-50 rounded-lg p-3">
              <dt className="text-slate-500">Typical % error (WAPE)</dt>
              <dd className="text-xl font-bold tabular-nums mt-0.5">{formatNum(bt.same_weekday_last_week_lag7.WAPE_pct)}%</dd>
            </div>
            <div className="bg-slate-50 rounded-lg p-3">
              <dt className="text-slate-500">Avg miss (plates / MAE)</dt>
              <dd className="text-xl font-bold tabular-nums mt-0.5">{formatNum(bt.same_weekday_last_week_lag7.MAE)}</dd>
            </div>
            <div className="bg-slate-50 rounded-lg p-3 col-span-2">
              <dt className="text-slate-500">Over / under guess (bias)</dt>
              <dd className="text-base font-semibold tabular-nums mt-0.5">
                {bt.same_weekday_last_week_lag7.bias_pred_minus_act} (avg demand: {bt.mean_actual_units} plates/dish/day)
              </dd>
            </div>
          </dl>
        </section>
      </div>

      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs text-xs text-slate-600 space-y-1.5">
        <div className="font-semibold text-slate-900">Technical notes</div>
        <p>{bt.disclaimer}</p>
        <ul className="list-disc pl-4 space-y-1">
          {data.meta.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      </section>
    </div>
  );
}
