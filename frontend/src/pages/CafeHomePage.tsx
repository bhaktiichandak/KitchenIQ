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
import {
  type CafeActionsResponse,
  type CafeLiveResponse,
  type ExpiryOfferRow,
  type ExpiryOffersResponse,
  type ShortageActionRow,
  createEmailDraft,
  decideExpiryOffer,
  formatInr,
  formatNum,
  getCafeActions,
  getCafeLive,
  getExpiryOffers,
  uploadCafeCsv,
} from "../api";

export default function CafeHomePage() {
  const [outletId, setOutletId] = useState("OUT01");
  const [mode, setMode] = useState<"synthetic" | "uploaded">("synthetic");
  const [data, setData] = useState<CafeLiveResponse | null>(null);
  const [expiry, setExpiry] = useState<ExpiryOffersResponse | null>(null);
  const [actions, setActions] = useState<CafeActionsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploadMsg, setUploadMsg] = useState<string | null>(null);
  const [uploadErr, setUploadErr] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [activeOffer, setActiveOffer] = useState<{ row: ExpiryOfferRow; action: "approve" | "reject" } | null>(null);
  const [offerActor, setOfferActor] = useState("");
  const [offerReason, setOfferReason] = useState("");
  const [offerMsg, setOfferMsg] = useState<string | null>(null);
  const [offerErr, setOfferErr] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [actionErr, setActionErr] = useState<string | null>(null);

  async function handleDraftEmail(row: ShortageActionRow) {
    setActionMsg(null);
    setActionErr(null);
    try {
      const draft = await createEmailDraft({
        outlet_id: outletId,
        ingredient_id: row.ingredient_id,
        ingredient_name: row.ingredient_name,
        supplier_id: row.supplier_id,
        supplier_name: row.supplier_name,
        quantity: row.suggested_order_qty,
        unit: row.unit,
        unit_price: row.unit_price_inr,
        expected_arrival_date: row.expected_arrival_date,
        created_by: "cafe_home_action",
        is_demo: true,
        note: "Drafted from Cafe Home Today's Actions (dry-run preview until SMTP configured)",
      });
      setActionMsg(
        `Drafted ${draft.draft_id} (${draft.quantity} ${draft.unit} ${draft.ingredient_name} → ${draft.supplier_name}). ` +
        `On-order updated immediately; review, approve, or preview dry-run email in Stock Ledger. Supplier replies are not read automatically.`
      );
      setReloadTick((t) => t + 1);
    } catch (ex) {
      setActionErr(String(ex));
    }
  }

  async function handleOfferDecision(e: React.FormEvent) {
    e.preventDefault();
    if (!activeOffer) return;
    setOfferMsg(null);
    setOfferErr(null);
    try {
      await decideExpiryOffer(activeOffer.row.offer_id, activeOffer.action, offerActor.trim(), offerReason.trim());
      setOfferMsg(`Recorded simulated ${activeOffer.action} for ${activeOffer.row.ingredient_name} (nothing published automatically).`);
      setActiveOffer(null);
      setOfferActor("");
      setOfferReason("");
      setReloadTick((t) => t + 1);
    } catch (err) {
      setOfferErr(String(err));
    }
  }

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
    Promise.all([getCafeLive(outletId, mode), getExpiryOffers(outletId, mode), getCafeActions(outletId, mode)])
      .then(([res, expRes, actRes]) => {
        if (!cancelled) {
          setData(res);
          setExpiry(expRes);
          setActions(actRes);
        }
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
              actions?.ledger_initialized ? (
                <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-4 text-xs text-indigo-900 space-y-1">
                  <div className="font-semibold">Using Stock Ledger (Estimated stock)</div>
                  <div>
                    No standalone stock CSV uploaded — live FEFO ledger batches are active ({actions.actions_to_order.length} order trigger(s) in <strong>Today's Actions</strong> below).
                  </div>
                  <div className="text-indigo-800/80">(Historical Dec 2025 simulated stock is intentionally NOT shown as live 2026 stock.)</div>
                </div>
              ) : (
                <div className="rounded-lg border border-dashed border-amber-400 bg-amber-50 p-4 text-xs text-amber-900 space-y-1">
                  <div className="font-semibold">Stock data required</div>
                  <div>{data.ingredient_shortages.message}</div>
                  <div className="text-amber-800/80">(Historical Dec 2025 simulated stock is intentionally NOT shown as live 2026 stock.)</div>
                </div>
              )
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

      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Today's Actions — Shortage Risk (Estimated stock • baseline_sS)</h2>
            <p className="text-[11px] text-slate-500">
              {actions?.ordering_rule ?? "Reuses exact frozen baseline_sS rule; subtracts open draft+approved+sent orders."}
            </p>
          </div>
          {actions?.ledger_initialized && (
            <span className="text-[11px] px-2.5 py-0.5 rounded-full bg-red-100 text-red-800 font-medium">
              {actions.actions_to_order.length} order trigger(s)
            </span>
          )}
        </div>
        {actionMsg && <div className="p-2.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs">{actionMsg}</div>}
        {actionErr && <div className="p-2.5 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{actionErr}</div>}
        {!actions?.ledger_initialized ? (
          <div className="text-xs text-amber-900 bg-amber-50 border border-dashed border-amber-300 rounded-lg p-3">
            {actions?.message ?? "Load opening count in Stock Ledger to view today's shortage actions."}
          </div>
        ) : actions.actions_to_order.length === 0 ? (
          <div className="text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-lg p-3">
            All ingredients are above their baseline_sS reorder point (estimated stock + on-order).
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-1.5 pr-2">Ingredient</th>
                  <th className="py-1.5 px-2">Risk</th>
                  <th className="py-1.5 px-2 text-right">Est. Stock</th>
                  <th className="py-1.5 px-2 text-right">On Order</th>
                  <th className="py-1.5 px-2 text-right">Reorder Pt (s)</th>
                  <th className="py-1.5 px-2 text-right">Cover</th>
                  <th className="py-1.5 px-2 text-right">Suggested PO</th>
                  <th className="py-1.5 pl-2">Supplier (ETA)</th>
                  <th className="py-1.5 pl-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {actions.actions_to_order.slice(0, 8).map((a) => (
                  <tr key={a.ingredient_id} className="hover:bg-slate-50">
                    <td className="py-1.5 pr-2 font-medium">{a.ingredient_name} <span className="text-slate-400">({a.ingredient_id})</span></td>
                    <td className="py-1.5 px-2">
                      <span className={`px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase ${a.risk_class === "critical" ? "bg-red-100 text-red-800" : "bg-orange-100 text-orange-800"}`}>{a.risk_class}</span>
                    </td>
                    <td className="py-1.5 px-2 text-right tabular-nums">{formatNum(a.estimated_stock_qty)} {a.unit}</td>
                    <td className="py-1.5 px-2 text-right tabular-nums">{formatNum(a.on_order_qty)} {a.unit}</td>
                    <td className="py-1.5 px-2 text-right tabular-nums">{formatNum(a.reorder_point_s)}</td>
                    <td className="py-1.5 px-2 text-right tabular-nums">{formatNum(a.days_of_cover, 1)}d</td>
                    <td className="py-1.5 px-2 text-right tabular-nums font-semibold">{formatNum(a.suggested_order_qty)} {a.unit} ({formatInr(a.estimated_po_cost_inr)})</td>
                    <td className="py-1.5 pl-2 text-slate-600">{a.supplier_name} ({a.expected_arrival_date})</td>
                    <td className="py-1.5 pl-2 text-right">
                      <button
                        onClick={() => handleDraftEmail(a)}
                        className="px-2.5 py-1 rounded bg-indigo-600 hover:bg-indigo-700 text-white text-[11px] font-medium whitespace-nowrap cursor-pointer"
                      >
                        Draft Email
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Expiry Offers (within 3 days • fixed 15% policy discount)</h2>
            <p className="text-[11px] text-slate-500">
              FEFO batch allocation • Assumed +{expiry?.uplift_assumption_pct ?? 30}% sales uplift (synthetic assumption) • Net benefit excludes sunk expiring ingredient cost • Nothing is published automatically.
            </p>
          </div>
          {expiry && expiry.expired_excluded_count > 0 && (
            <span className="text-[11px] px-2.5 py-1 rounded-full bg-red-100 text-red-800 font-medium border border-red-200">
              {expiry.expired_excluded_count} expired batch(es) excluded — never use
            </span>
          )}
        </div>

        {expiry?.auth_warning && (
          <div className="rounded-md bg-amber-50 border border-amber-200 px-3 py-1.5 text-[11px] text-amber-900">
            {expiry.auth_warning}
          </div>
        )}
        {offerMsg && <div className="rounded-md bg-emerald-50 border border-emerald-200 px-3 py-1.5 text-xs text-emerald-800">{offerMsg}</div>}
        {offerErr && <div className="rounded-md bg-red-50 border border-red-200 px-3 py-1.5 text-xs text-red-800">{offerErr}</div>}

        {activeOffer && (
          <form onSubmit={handleOfferDecision} className="rounded-lg border-2 border-indigo-500 bg-indigo-50/40 p-3 space-y-2 text-xs">
            <div className="font-semibold">
              {activeOffer.action === "approve" ? "Approve" : "Reject"} {activeOffer.row.ingredient_name} ({activeOffer.row.action_type})
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              <input required value={offerActor} onChange={(e) => setOfferActor(e.target.value)} placeholder="Manager name (NOT authenticated)" className="border border-slate-300 bg-white rounded px-2.5 py-1.5" />
              <input required value={offerReason} onChange={(e) => setOfferReason(e.target.value)} placeholder="Reason (required)" className="border border-slate-300 bg-white rounded px-2.5 py-1.5" />
            </div>
            <div className="flex gap-2">
              <button type="submit" className={`px-3 py-1 rounded text-white font-medium cursor-pointer ${activeOffer.action === "approve" ? "bg-emerald-600" : "bg-red-600"}`}>
                Confirm {activeOffer.action}
              </button>
              <button type="button" onClick={() => setActiveOffer(null)} className="px-3 py-1 rounded border border-slate-300 bg-white cursor-pointer">Cancel</button>
            </div>
          </form>
        )}

        {!expiry?.stock_available ? (
          <div className="text-xs text-amber-900 bg-amber-50 border border-dashed border-amber-300 rounded-lg p-3">
            {expiry?.message ?? "Upload a current stock CSV to see Expiry Offers."} (Demo file available at <code className="font-mono text-[11px]">data/examples/sample_current_stock_demo.csv</code>.)
          </div>
        ) : expiry.offers.length === 0 ? (
          <div className="text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-lg p-3 font-medium">
            No offer needed: near-expiry stock should be used by forecast demand
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {expiry.offers.map((o) => {
              const badgeCls =
                o.action_type === "offer"
                  ? "bg-emerald-100 text-emerald-800"
                  : o.action_type === "use_first"
                  ? "bg-orange-100 text-orange-800"
                  : "bg-slate-100 text-slate-700";
              return (
                <div key={o.offer_id} className="rounded-lg border border-slate-200 p-3 text-xs space-y-2 flex flex-col justify-between bg-slate-50/50">
                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">{o.ingredient_name} ({o.ingredient_id})</span>
                      <span className={`px-2 py-0.5 rounded-full font-medium text-[10px] uppercase ${badgeCls}`}>{o.action_type}</span>
                    </div>
                    <div className="text-slate-600">
                      Days left: <span className="font-semibold">{o.days_left}d</span> ({o.expiry_date}) • Leftover: <span className="font-semibold">{formatNum(o.leftover_qty)} {o.unit}</span>
                    </div>
                    <div className="text-slate-700">
                      Dish: <span className="font-medium">{o.dish_name}</span> • Discount: <span className="font-semibold">{o.action_type === "offer" ? `${o.discount_pct}%` : "None"}</span>
                    </div>
                    <div className="text-slate-600">
                      Extra plates (cap +30%): <span className="font-semibold">{Math.round(o.extra_plates_needed)}</span> • Still left: <span className="font-semibold">{formatNum(o.remaining_leftover_qty)} {o.unit}</span>
                    </div>
                    <div className="text-slate-700">
                      Break-even uplift: <span className="font-semibold">{o.breakeven_uplift_pct !== null ? `${formatNum(o.breakeven_uplift_pct, 1)}%` : "N/A"}</span> • Offer clears only <span className="font-semibold">{formatNum(o.leftover_cleared_pct, 1)}%</span> of leftover
                    </div>
                    {o.low_clearance_warning && (
                      <div className="text-[11px] font-medium text-amber-900 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                        Reduce next order or check transfer
                      </div>
                    )}
                    <div className={`font-semibold ${o.estimated_rupees_saved_inr > 0 ? "text-emerald-700" : "text-slate-700"}`}>
                      Est. net benefit: {formatInr(o.estimated_rupees_saved_inr)}
                    </div>
                    <div className="text-[10px] font-mono bg-white border border-slate-200 rounded px-2 py-1 text-slate-700">
                      {o.arithmetic_breakdown}
                    </div>
                    <div className="text-[11px] text-slate-500">{o.reason}</div>
                    <div className="text-[10px] text-amber-800">{o.uplift_assumption_note}</div>
                  </div>
                  <div className="pt-2 border-t border-slate-200 flex items-center justify-between gap-2">
                    <span className="text-[11px] font-medium text-slate-600">Status: {o.status}</span>
                    {o.status === "proposed" ? (
                      <div className="flex gap-1.5">
                        <button onClick={() => setActiveOffer({ row: o, action: "approve" })} className="px-2 py-1 rounded bg-emerald-600 text-white cursor-pointer">Approve</button>
                        <button onClick={() => setActiveOffer({ row: o, action: "reject" })} className="px-2 py-1 rounded bg-red-600 text-white cursor-pointer">Reject</button>
                      </div>
                    ) : (
                      <span className="text-[10px] text-slate-500">by {o.decided_by}</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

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
