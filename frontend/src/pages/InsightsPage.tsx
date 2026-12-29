import { useEffect, useState } from "react";
import { type InsightsResponse, formatInr, formatNum, getCafeInsights } from "../api";
import { Badge } from "../components/ui/Badge";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { friendlyError } from "../lib/labels";

export default function InsightsPage({
  outletId,
  mode,
}: {
  outletId: string;
  mode: "synthetic" | "uploaded";
}) {
  const [data, setData] = useState<InsightsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    getCafeInsights(outletId, mode)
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
    return <EmptyState tone="danger" title="Couldn't load insights" description={error} />;
  }
  if (!data) {
    return <div className="py-10 text-center text-sm text-slate-500">Loading waste &amp; margin insights…</div>;
  }

  const { waste_summary: waste, margin_summary: margin } = data;

  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 flex items-center gap-2">
          Waste &amp; Margins
          <InfoTooltip text={data.disclaimer} label="About cost estimates" />
        </h1>
        <p className="text-sm text-slate-600">
          Estimated ingredient waste value and dish food-cost percentages for <strong>{outletId}</strong>.
        </p>
        <p className="text-[11px] font-medium text-amber-800" data-testid="insights-data-label">
          Data source: Demo / synthetic ledger waste events × assumed unit costs and recipes.
        </p>
      </header>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
        <div className="bg-white rounded-xl border border-red-200 p-4 shadow-xs">
          <div className="text-slate-500">Recorded waste cost</div>
          <div className="text-xl font-bold tabular-nums text-red-700 mt-1">
            {formatInr(waste.total_waste_cost_inr)}
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">
            {waste.waste_event_count} waste event{waste.waste_event_count === 1 ? "" : "s"}
          </div>
        </div>
        <div className="bg-white rounded-xl border border-amber-200 p-4 shadow-xs">
          <div className="text-slate-500">Expired stock value</div>
          <div className="text-xl font-bold tabular-nums text-amber-800 mt-1">
            {formatInr(waste.expired_value_inr)}
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">
            {waste.expired_items.length} ingredient{waste.expired_items.length === 1 ? "" : "s"} excluded
          </div>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
          <div className="text-slate-500">Avg food cost %</div>
          <div className="text-xl font-bold tabular-nums text-slate-900 mt-1">
            {formatNum(margin.avg_food_cost_pct, 1)}%
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">Across {margin.dish_count} dishes</div>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
          <div className="text-slate-500">High food-cost dishes</div>
          <div className="text-xl font-bold tabular-nums text-slate-900 mt-1">
            {margin.high_food_cost_count}
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5">Above 40% of menu price</div>
        </div>
      </div>

      {/* Top Wasted Ingredients */}
      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
        <h2 className="text-sm font-semibold text-slate-900">Top wasted ingredients</h2>
        {waste.top_wasted_ingredients.length === 0 ? (
          <p className="text-xs text-slate-500">No waste events recorded yet for this outlet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-2 pr-3">Ingredient</th>
                  <th className="py-2 px-3 text-right">Qty wasted</th>
                  <th className="py-2 px-3 text-right">Est. unit cost</th>
                  <th className="py-2 pl-3 text-right">Est. loss</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {waste.top_wasted_ingredients.map((w) => (
                  <tr key={w.ingredient_id}>
                    <td className="py-2 pr-3 font-medium text-slate-900">{w.ingredient_name}</td>
                    <td className="py-2 px-3 text-right tabular-nums">
                      {formatNum(w.qty_wasted)} {w.unit}
                    </td>
                    <td className="py-2 px-3 text-right tabular-nums text-slate-600">
                      {formatInr(w.unit_cost_inr)}
                    </td>
                    <td className="py-2 pl-3 text-right tabular-nums font-semibold text-red-700">
                      {formatInr(w.waste_cost_inr)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Dish Food Cost & Gross Margin */}
      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
        <h2 className="text-sm font-semibold text-slate-900">Dish food cost &amp; margin</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="text-left text-slate-500 border-b border-slate-200">
              <tr>
                <th className="py-2 pr-3">Dish</th>
                <th className="py-2 px-3 text-right">Price</th>
                <th className="py-2 px-3 text-right">Recipe cost</th>
                <th className="py-2 px-3 text-right">Margin</th>
                <th className="py-2 px-3 text-right">Food cost %</th>
                <th className="py-2 pl-3 text-right">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {margin.dishes.map((d) => (
                <tr key={d.menu_item_id} className="hover:bg-slate-50">
                  <td className="py-2 pr-3 font-medium text-slate-900">{d.menu_item_name}</td>
                  <td className="py-2 px-3 text-right tabular-nums">{formatInr(d.regular_price_inr)}</td>
                  <td className="py-2 px-3 text-right tabular-nums text-slate-600">{formatInr(d.recipe_cost_inr)}</td>
                  <td className="py-2 px-3 text-right tabular-nums font-semibold text-emerald-700">
                    {formatInr(d.gross_margin_inr)}
                  </td>
                  <td className="py-2 px-3 text-right tabular-nums font-semibold">
                    {formatNum(d.food_cost_pct, 1)}%
                  </td>
                  <td className="py-2 pl-3 text-right">
                    {d.is_high_food_cost ? (
                      <Badge tone="amber">High cost</Badge>
                    ) : (
                      <Badge tone="success">Healthy</Badge>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
