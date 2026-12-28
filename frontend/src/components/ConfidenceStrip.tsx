import { useEffect, useState } from "react";
import { type UncertaintyPlanResponse, getUncertaintyPlan } from "../api";
import { Badge } from "./ui/Badge";

interface ConfidenceStripProps {
  outletId: string;
  mode?: "synthetic" | "uploaded";
  showCriticalRatio?: boolean;
}

const TONE_MAP = {
  high: "success",
  medium: "warning",
  low: "danger",
} as const;

export default function ConfidenceStrip({
  outletId,
  mode = "synthetic",
  showCriticalRatio = false,
}: ConfidenceStripProps) {
  const [plan, setPlan] = useState<UncertaintyPlanResponse | null>(null);
  const [openCr, setOpenCr] = useState(false);

  useEffect(() => {
    let active = true;
    void getUncertaintyPlan(outletId, mode, 0.0)
      .then((res) => {
        if (active) setPlan(res);
      })
      .catch(() => {
        if (active) setPlan(null);
      });
    return () => {
      active = false;
    };
  }, [outletId, mode]);

  if (!plan || !plan.available) return null;

  const badgeTone = TONE_MAP[plan.outlet_label] ?? "neutral";
  const c = plan.summary_counts;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span
          className="inline-flex items-center gap-1.5 cursor-help"
          title={plan.outlet_rule_explanation}
        >
          <Badge tone={badgeTone}>
            Forecast confidence: {plan.outlet_label.toUpperCase()}
          </Badge>
          <span className="text-[11px] text-slate-500">
            ({c.high} high · {c.medium} med · {c.low} low)
          </span>
        </span>
        <span className="text-[11px] text-slate-500">
          {plan.wording}
        </span>
        {plan.live_drift_overlay && (
          <span
            className="text-[10px] px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 border border-slate-200 cursor-help"
            title={plan.live_drift_overlay.note}
          >
            Live drift overlay ({plan.live_drift_overlay.fallback_to_baseline ? "fallback" : "normal"}) — unevaluated
          </span>
        )}
        {showCriticalRatio && plan.critical_ratio_plan.length > 0 && (
          <button
            type="button"
            onClick={() => setOpenCr((v) => !v)}
            className="text-[11px] font-medium text-indigo-700 hover:underline cursor-pointer"
          >
            {openCr ? "Hide critical-ratio prep ▲" : "Show critical-ratio prep (optional) ▼"}
          </button>
        )}
      </div>

      {showCriticalRatio && openCr && (
        <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-bold text-slate-900">
                Optional Critical-Ratio Prep Suggestion (Clipped to [P10, P90] · Read-Only)
              </h3>
              <p className="text-[11px] text-slate-500">
                Formula: GM / (GM + unsold cost). Clipped to [0.10, 0.90] (zero extrapolation). Frozen <code>baseline_sS</code> ordering policy is unchanged.
                Note: 2026 P10–P90 intervals under-cover (69.08% vs 80%), so P90-clipped dishes can still under-prep on spikes.
              </p>
            </div>
            <Badge tone="warning">Synthetic costs &amp; forecast</Badge>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]">
              <thead className="bg-slate-50 text-slate-600 border-b border-slate-200 text-left">
                <tr>
                  <th className="px-2 py-1.5">Dish</th>
                  <th className="px-2 py-1.5">Conf.</th>
                  <th className="px-2 py-1.5 text-right">P50</th>
                  <th className="px-2 py-1.5 text-right">CR (q)</th>
                  <th className="px-2 py-1.5 text-right">Suggested</th>
                  <th className="px-2 py-1.5">Arithmetic</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 tabular-nums">
                {plan.critical_ratio_plan.slice(0, 10).map((r) => (
                  <tr key={r.menu_item_id}>
                    <td className="px-2 py-1.5 font-medium text-slate-900">{r.menu_item_name}</td>
                    <td className="px-2 py-1.5">
                      {r.confidence ? (
                        <span title={r.rule_explanation ?? ""} className="cursor-help">
                          <Badge tone={TONE_MAP[r.confidence]}>{r.confidence}</Badge>
                        </span>
                      ) : "—"}
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-600">{r.p50 ?? "—"}</td>
                    <td className="px-2 py-1.5 text-right">
                      {r.raw_critical_ratio !== null ? r.raw_critical_ratio.toFixed(3) : "—"}
                      {r.clipped && (
                        <span className="ml-1 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[9px] font-semibold">
                          clipped {r.effective_quantile?.toFixed(2)}
                        </span>
                      )}
                    </td>
                    <td className="px-2 py-1.5 text-right font-semibold text-indigo-700">{r.suggested_qty ?? "refused"}</td>
                    <td className="px-2 py-1.5 text-slate-600 max-w-md">{r.arithmetic}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
