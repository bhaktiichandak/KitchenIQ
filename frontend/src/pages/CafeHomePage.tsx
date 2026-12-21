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
import { type CafeLiveResponse, formatInr, formatNum, getCafeLive, uploadCafeCsv } from "../api";

export default function CafeHomePage() {
  const [outletId, setOutletId] = useState("OUT01");
  const [mode, setMode] = useState<"synthetic" | "uploaded">("synthetic");
  const [data, setData] = useState<CafeLiveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploadMsg, setUploadMsg] = useState<string | null>(null);
  const [uploadErr, setUploadErr] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);

  async function handleFileUpload(kind: "sales" | "stock" | "calendar", file: File | null) {
    if (!file) return;
    setUploadMsg(null);
    setUploadErr(null);
    try {
      const text = await file.text();
      const res = await uploadCafeCsv(kind, file.name, text);
      setUploadMsg(`${kind.toUpperCase()} upload OK: ${String(res.rows_saved ?? 0)} rows saved.`);
      if (kind === "sales") setMode("uploaded");
      setReloadTick((t) => t + 1);
    } catch (err) {
      setUploadErr(`${kind.toUpperCase()} upload failed: ${String(err)}`);
    }
  }

  useEffect(() => {
    let cancelled = false;
    setError(null);
    getCafeLive(outletId, mode)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [outletId, mode, reloadTick]);

  if (error) return <div className="p-4 rounded-lg bg-red-50 border border-red-200 text-red-800 text-sm">Error: {error}</div>;
  if (!data) return <div className="text-sm text-slate-500">Loading today's forecast from API…</div>;

  const isLiveWeather = data.meta.weather.is_live_weather;
  const chartData = data.seven_day_series.map((d) => ({
    date: d.date.slice(5),
    "Low (P10)": d.units_p10,
    "Likely (P50)": d.units_p50,
    "High (P90)": d.units_p90,
  }));

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight flex flex-wrap items-center gap-2">
            Today's Cafe Forecast — {data.meta.today}
            <span className={`text-[11px] px-2 py-0.5 rounded-full font-medium ${data.meta.source.is_synthetic ? "bg-amber-100 text-amber-900 border border-amber-300" : "bg-emerald-100 text-emerald-900 border border-emerald-300"}`}>
              {data.meta.source.is_synthetic ? "SYNTHETIC 2026 CONTINUATION" : "UPLOADED SALES"}
            </span>
            <span className={`text-[11px] px-2 py-0.5 rounded-full font-medium ${isLiveWeather ? "bg-sky-100 text-sky-900 border border-sky-300" : "bg-orange-100 text-orange-900 border border-orange-300"}`}>
              {isLiveWeather ? `LIVE WEATHER (${data.meta.weather.weather_source})` : "HISTORICAL WEATHER FALLBACK"}
            </span>
          </h1>
          <p className="text-xs text-slate-600 mt-1">
            History through <span className="font-semibold">{data.meta.max_sales_date}</span> ({data.meta.source.data_source}) • {data.meta.weather.location} • Future promos/events default to None unless optional calendar CSV provided.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="bg-white border border-slate-300 rounded-md px-2.5 py-1.5 font-medium">
            {data.outlets.map((o) => (
              <option key={o.outlet_id} value={o.outlet_id}>{o.outlet_id} — {o.outlet_name}</option>
            ))}
          </select>
          {data.uploaded_forecast_available && (
            <div className="flex bg-white border border-slate-300 rounded-md p-0.5">
              {(["synthetic", "uploaded"] as const).map((m) => (
                <button
                  key={m}
                  onClick={() => setMode(m)}
                  className={`px-2 py-1 rounded text-[11px] font-medium cursor-pointer ${mode === m ? "bg-slate-900 text-white" : "text-slate-700"}`}
                >
                  {m}
                </button>
              ))}
            </div>
          )}
        </div>
      </header>

      {data.meta.is_stale && (
        <div className="rounded-lg border-2 border-red-400 bg-red-50 px-4 py-2.5 text-sm font-semibold text-red-900">
          {data.meta.stale_message} (last sales date: {data.meta.max_sales_date})
        </div>
      )}

      <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-sm">
        <div className="flex flex-wrap items-center gap-4 text-xs">
          <span className="font-semibold text-slate-800">Upload CSVs:</span>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <span className="px-2.5 py-1 rounded border border-slate-300 bg-slate-50 hover:bg-slate-100 font-medium">Sales CSV</span>
            <input type="file" accept=".csv" className="hidden" onChange={(e) => handleFileUpload("sales", e.target.files?.[0] ?? null)} />
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <span className="px-2.5 py-1 rounded border border-slate-300 bg-slate-50 hover:bg-slate-100 font-medium">Current Stock CSV</span>
            <input type="file" accept=".csv" className="hidden" onChange={(e) => handleFileUpload("stock", e.target.files?.[0] ?? null)} />
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <span className="px-2.5 py-1 rounded border border-slate-300 bg-slate-50 hover:bg-slate-100 font-medium">Optional Events/Promos CSV</span>
            <input type="file" accept=".csv" className="hidden" onChange={(e) => handleFileUpload("calendar", e.target.files?.[0] ?? null)} />
          </label>
          <span className="text-[11px] text-slate-500">Sales added to history (kept separate from synthetic); stock unlocks shortages.</span>
        </div>
        {uploadMsg && <div className="mt-2 text-xs text-emerald-700 font-medium">{uploadMsg}</div>}
        {uploadErr && <div className="mt-2 text-xs text-red-700 font-medium">{uploadErr}</div>}
      </section>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="bg-white rounded-xl border border-indigo-200 p-4 shadow-sm">
          <div className="text-xs text-slate-500 font-medium">Predicted Revenue Today (Likely P50)</div>
          <div className="text-2xl font-bold mt-1 tabular-nums text-slate-900">{formatInr(data.today_totals.revenue_p50_inr)}</div>
          <div className="text-xs text-slate-600 mt-1 tabular-nums">
            Range: {formatInr(data.today_totals.revenue_p10_inr)} – {formatInr(data.today_totals.revenue_p90_inr)}
          </div>
          <div className="text-[11px] text-slate-400 mt-1">{data.today_totals.range_note}</div>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="text-xs text-slate-500 font-medium">Predicted Plates Today (Likely P50)</div>
          <div className="text-2xl font-bold mt-1 tabular-nums">{formatNum(data.today_totals.units_p50, 1)}</div>
          <div className="text-xs text-slate-600 mt-1 tabular-nums">
            Range: {formatNum(data.today_totals.units_p10, 1)} – {formatNum(data.today_totals.units_p90, 1)} plates
          </div>
          <div className="text-[11px] text-slate-400 mt-1">Using regular menu price (no assumed future promo discounts)</div>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="text-xs text-slate-500 font-medium">Today's Weather & Source</div>
          <div className="text-2xl font-bold mt-1">
            {data.seven_day_series[0]?.weather_condition ?? "—"} ({data.seven_day_series[0]?.temperature_c ?? "—"}°C)
          </div>
          <div className="text-xs text-slate-600 mt-1">
            Rainfall: {data.seven_day_series[0]?.rainfall_mm ?? 0} mm • {data.meta.weather.api_provider ?? data.meta.weather.note}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <h2 className="text-sm font-semibold mb-1">Next 7 Days + Today — Predicted Plates</h2>
          <p className="text-xs text-slate-500 mb-3">Recursive LightGBM forecast ({data.meta.today} to {data.seven_day_series[data.seven_day_series.length - 1]?.date})</p>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="Low (P10)" fill="#cbd5e1" radius={[2, 2, 0, 0]} />
                <Bar dataKey="Likely (P50)" fill="#0f172a" radius={[2, 2, 0, 0]} />
                <Bar dataKey="High (P90)" fill="#6366f1" radius={[2, 2, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm flex flex-col justify-between">
          <div>
            <h2 className="text-sm font-semibold mb-2">Ingredient Shortages (Today)</h2>
            {!data.ingredient_shortages.stock_available ? (
              <div className="rounded-lg border border-dashed border-amber-400 bg-amber-50 p-4 text-xs text-amber-900 space-y-1">
                <div className="font-semibold">Stock data required</div>
                <div>{data.ingredient_shortages.message}</div>
                <div className="text-amber-800/80">(Historical Dec 2025 simulated stock is intentionally NOT shown as live 2026 stock.)</div>
              </div>
            ) : (
              <div className="overflow-x-auto max-h-56">
                <table className="w-full text-xs">
                  <thead className="text-left text-slate-500 border-b border-slate-200">
                    <tr><th className="py-1">Ingredient</th><th className="py-1 text-right">Need (P50)</th><th className="py-1 text-right">Stock</th><th className="py-1 text-right">Gap</th></tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {data.ingredient_shortages.rows.slice(0, 12).map((r) => (
                      <tr key={r.ingredient_id} className={r.is_short ? "bg-red-50/70" : ""}>
                        <td className="py-1">{r.ingredient_name}</td>
                        <td className="py-1 text-right tabular-nums">{formatNum(r.need_p50)} {r.unit}</td>
                        <td className="py-1 text-right tabular-nums">{formatNum(r.stock_qty)} {r.unit}</td>
                        <td className={`py-1 text-right tabular-nums font-semibold ${r.is_short ? "text-red-700" : "text-emerald-700"}`}>{formatNum(r.gap_qty)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {data.backtest_2026 && (
            <div className="mt-4 pt-3 border-t border-slate-200 text-xs space-y-1">
              <div className="font-semibold text-slate-800">
                2026 Backtest vs "Same Weekday Last Week" ({data.backtest_2026.n_origins} weekly origins)
              </div>
              <div className="text-slate-600">
                Avg dish demand: <span className="font-semibold">{data.backtest_2026.mean_actual_units}</span> plates/day •{" "}
                LightGBM: MAE <span className="font-semibold">{data.backtest_2026.lightgbm_p50.MAE}</span>, WAPE{" "}
                <span className="font-semibold">{data.backtest_2026.lightgbm_p50.WAPE_pct}%</span>, bias{" "}
                {data.backtest_2026.lightgbm_p50.bias_pred_minus_act}, P10–P90 caught real sales{" "}
                <span className="font-semibold">{data.backtest_2026.lightgbm_p50.p10_p90_coverage_pct}%</span> of the time.
              </div>
              <div className="text-slate-600">
                Same weekday last week (lag_7): MAE <span className="font-semibold">{data.backtest_2026.same_weekday_last_week_lag7.MAE}</span>, WAPE{" "}
                <span className="font-semibold">{data.backtest_2026.same_weekday_last_week_lag7.WAPE_pct}%</span>, bias{" "}
                {data.backtest_2026.same_weekday_last_week_lag7.bias_pred_minus_act} → Winner:{" "}
                <span className="font-semibold text-slate-900">{data.backtest_2026.winner_by_wape}</span>
              </div>
              <div className="text-[11px] text-amber-800">{data.backtest_2026.disclaimer}</div>
            </div>
          )}
        </section>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm overflow-x-auto">
          <h2 className="text-sm font-semibold mb-2">Today's Dishes — Predicted Units & Revenue ({data.outlet_id})</h2>
          <table className="w-full text-xs">
            <thead className="text-left text-slate-500 border-b border-slate-200">
              <tr>
                <th className="py-1.5 pr-2">Dish</th>
                <th className="py-1.5 px-2 text-right">Low</th>
                <th className="py-1.5 px-2 text-right">Likely</th>
                <th className="py-1.5 px-2 text-right">High</th>
                <th className="py-1.5 pl-2 text-right">Est. Revenue</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.today_dishes.map((d) => (
                <tr key={d.menu_item_id} className="hover:bg-slate-50">
                  <td className="py-1.5 pr-2 font-medium">{d.menu_item_name} <span className="text-slate-400">({d.menu_item_id})</span></td>
                  <td className="py-1.5 px-2 text-right tabular-nums text-slate-500">{formatNum(d.p10, 1)}</td>
                  <td className="py-1.5 px-2 text-right tabular-nums font-semibold">{formatNum(d.p50, 1)}</td>
                  <td className="py-1.5 px-2 text-right tabular-nums text-slate-500">{formatNum(d.p90, 1)}</td>
                  <td className="py-1.5 pl-2 text-right tabular-nums">{formatInr(d.revenue_p50_inr)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm overflow-x-auto">
          <h2 className="text-sm font-semibold mb-1">Today's Prep List — Ingredient Quantities</h2>
          <p className="text-[11px] text-slate-500 mb-2">{data.prep_list.note}</p>
          <table className="w-full text-xs">
            <thead className="text-left text-slate-500 border-b border-slate-200">
              <tr>
                <th className="py-1.5 pr-2">Ingredient</th>
                <th className="py-1.5 px-2 text-right">Likely Need (P50)</th>
                <th className="py-1.5 pl-2 text-right">High Need (P90)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.prep_list.ingredients.map((ing) => (
                <tr key={ing.ingredient_id} className="hover:bg-slate-50">
                  <td className="py-1.5 pr-2 font-medium">{ing.ingredient_name} <span className="text-slate-400">({ing.ingredient_id})</span></td>
                  <td className="py-1.5 px-2 text-right tabular-nums font-semibold">{formatNum(ing.need_p50)} {ing.unit}</td>
                  <td className="py-1.5 pl-2 text-right tabular-nums text-slate-500">{formatNum(ing.need_p90)} {ing.unit}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
}
