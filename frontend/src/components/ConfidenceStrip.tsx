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
        {plan.active_model_version && plan.calibrated_on_model && plan.active_model_version !== plan.calibrated_on_model && (
          <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 border border-amber-300">
            Calibrated on {plan.calibrated_on_model}; active is {plan.active_model_version} — recheck after model change
          </span>
        )}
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
                <strong>Assumptions (synthetic):</strong> single-period prep; unmet demand counted as lost margin only; default salvage = 0; prices &amp; recipe costs are synthetic assumptions.
                Formula: GM / (GM + unsold cost), clipped to [0.10, 0.90] (zero extrapolation). Frozen <code>baseline_sS</code> ordering policy is unchanged.
                <strong> Under-coverage:</strong> 2026 P10–P90 intervals cover 69.08% (67%–70% in every label vs 80% target), so the P90 end behaves like a lower quantile.
              </p>
            </div>
            <Badge tone="warning">Synthetic &amp; assumed</Badge>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]">
              <thead className="bg-slate-50 text-slate-600 border-b border-slate-200 text-left">
                <tr>
                  <th className="px-2 py-1.5">Dish</th>
                  <th className="px-2 py-1.5">Conf.</th>
                  <th className="px-2 py-1.5 text-right">P50 Qty</th>
                  <th className="px-2 py-1.5 text-right">CR Qty</th>
                  <th className="px-2 py-1.5 text-right">CR (q)</th>
                  <th className="px-2 py-1.5">Waste / Lost-Margin Trade-off (assumed)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 tabular-nums">
                {plan.critical_ratio_plan.slice(0, 10).map((r) => {
                  const extra = (r.suggested_qty !== null && r.p50 !== undefined) ? (r.suggested_qty - r.p50) : null;
                  const maxWasteRisk = (extra !== null && extra > 0) ? extra * r.cost_of_unsold_inr : 0;
                  const maxMarginProtected = (extra !== null && extra > 0) ? extra * r.unit_gross_margin_inr : 0;
                  return (
                    <tr key={r.menu_item_id}>
                      <td className="px-2 py-1.5 font-medium text-slate-900">{r.menu_item_name}</td>
                      <td className="px-2 py-1.5">
                        {r.confidence ? (
                          <span title={r.rule_explanation ?? ""} className="cursor-help">
                            <Badge tone={TONE_MAP[r.confidence]}>{r.confidence}</Badge>
                          </span>
                        ) : "—"}
                      </td>
                      <td className="px-2 py-1.5 text-right text-slate-700 font-medium">{r.p50 ?? "—"}</td>
                      <td className="px-2 py-1.5 text-right font-semibold text-indigo-700">{r.suggested_qty ?? "refused"}</td>
                      <td className="px-2 py-1.5 text-right">
                        {r.raw_critical_ratio !== null ? r.raw_critical_ratio.toFixed(3) : "—"}
                        {r.clipped && (
                          <span className="ml-1 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[9px] font-semibold">
                            clipped {r.effective_quantile?.toFixed(2)}
                          </span>
                        )}
                      </td>
                      <td className="px-2 py-1.5 text-slate-600 max-w-md">
                        {extra !== null && extra > 0 ? (
                          <span>
                            +{extra.toFixed(1)} plates vs P50: risks up to ₹{maxWasteRisk.toFixed(0)} extra unsold cost to protect up to ₹{maxMarginProtected.toFixed(0)} margin (assumed).
                            <span className="block text-[10px] text-slate-400">{r.arithmetic}</span>
                          </span>
                        ) : (
                          <span className="text-[10px] text-slate-500">{r.arithmetic}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
