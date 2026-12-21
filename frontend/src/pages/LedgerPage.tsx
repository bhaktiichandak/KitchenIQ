import { useCallback, useEffect, useState } from "react";
import { type LedgerResponse, formatNum, getLedger, postLedgerEvent, seedDemoLedger } from "../api";

export default function LedgerPage() {
  const [outletId, setOutletId] = useState("OUT01");
  const [data, setData] = useState<LedgerResponse | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [eventType, setEventType] = useState<"opening_count" | "delivery" | "waste" | "physical_count_correction">("physical_count_correction");
  const [eventDate, setEventDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [ingId, setIngId] = useState("ING006");
  const [qty, setQty] = useState("");
  const [expiryDate, setExpiryDate] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    setErr(null);
    getLedger(outletId)
      .then(setData)
      .catch((e) => setErr(String(e)));
  }, [outletId]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleSeed() {
    setMsg(null);
    setErr(null);
    try {
      const res = await seedDemoLedger(outletId);
      setMsg(String(res.note ?? res.message ?? "Demo opening count loaded."));
      load();
    } catch (e) {
      setErr(String(e));
    }
  }

  async function handleEvent(e: React.FormEvent) {
    e.preventDefault();
    setMsg(null);
    setErr(null);
    try {
      await postLedgerEvent({
        event_type: eventType,
        event_date: eventDate,
        outlet_id: outletId,
        ingredient_id: ingId,
        qty: Number(qty),
        expiry_date: expiryDate || null,
        note,
        actor: "manager",
      });
      setMsg(`Recorded ${eventType} for ${ingId} (${qty}).`);
      setQty("");
      setNote("");
      load();
    } catch (ex) {
      setErr(String(ex));
    }
  }

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight flex items-center gap-2">
            Stock Ledger
            <span className="text-xs px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800 font-medium">
              Estimated stock (FEFO batches)
            </span>
          </h1>
          <p className="text-xs text-slate-600 mt-1">
            Opening count + deliveries − (sales × recipes) − waste = <strong>Estimated stock</strong>. Sales deplete automatically once per date. Physical count corrections log variance.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="bg-white border border-slate-300 rounded-md px-2.5 py-1.5 font-medium">
            {["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"].map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
          <button onClick={handleSeed} className="px-3 py-1.5 rounded-md bg-amber-500 hover:bg-amber-600 text-white font-medium cursor-pointer">
            Load DEMO Opening Count
          </button>
        </div>
      </header>

      {msg && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs">{msg}</div>}
      {err && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{err}</div>}

      <form onSubmit={handleEvent} className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm grid grid-cols-1 md:grid-cols-6 gap-2.5 text-xs items-end">
        <label className="block">
          <span className="text-slate-600 font-medium">Event</span>
          <select value={eventType} onChange={(e) => setEventType(e.target.value as typeof eventType)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1.5">
            <option value="physical_count_correction">Physical count</option>
            <option value="opening_count">Opening count</option>
            <option value="delivery">Delivery received</option>
            <option value="waste">Waste</option>
          </select>
        </label>
        <label className="block">
          <span className="text-slate-600 font-medium">Date</span>
          <input type="date" required value={eventDate} onChange={(e) => setEventDate(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1.5" />
        </label>
        <label className="block">
          <span className="text-slate-600 font-medium">Ingredient</span>
          <input required value={ingId} onChange={(e) => setIngId(e.target.value)} placeholder="ING006" className="mt-1 w-full border border-slate-300 rounded px-2 py-1.5" />
        </label>
        <label className="block">
          <span className="text-slate-600 font-medium">Qty</span>
          <input type="number" step="0.01" min="0" required value={qty} onChange={(e) => setQty(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1.5" />
        </label>
        <label className="block">
          <span className="text-slate-600 font-medium">Expiry (for add)</span>
          <input type="date" value={expiryDate} onChange={(e) => setExpiryDate(e.target.value)} className="mt-1 w-full border border-slate-300 rounded px-2 py-1.5" />
        </label>
        <button type="submit" className="px-3 py-1.5 rounded-md bg-indigo-600 hover:bg-indigo-700 text-white font-medium cursor-pointer">
          Record Event
        </button>
      </form>

      {!data?.has_stock_data ? (
        <div className="rounded-xl border border-dashed border-amber-400 bg-amber-50 p-5 text-sm text-amber-900">
          No opening count recorded for {outletId}. Click <strong>Load DEMO Opening Count</strong> above (synthetic demo with 4 near-shortage items, 1 near-expiry surplus Cream batch, and 1 expired batch) or record your own opening count.
        </div>
      ) : (
        <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
              <tr className="text-left">
                <th className="px-3 py-2">Ingredient</th>
                <th className="px-3 py-2 text-right">Estimated Stock</th>
                <th className="px-3 py-2 text-right">On Order</th>
                <th className="px-3 py-2 text-right">Inv Position</th>
                <th className="px-3 py-2 text-right">Expired Excl.</th>
                <th className="px-3 py-2">Earliest Expiry</th>
                <th className="px-3 py-2">Last Count / Variance</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.balances.map((b) => (
                <tr key={b.ingredient_id} className="hover:bg-slate-50">
                  <td className="px-3 py-1.5 font-medium">{b.ingredient_name} <span className="text-slate-400">({b.ingredient_id})</span></td>
                  <td className="px-3 py-1.5 text-right tabular-nums font-semibold">{formatNum(b.estimated_stock_qty)} {b.unit}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums">{formatNum(b.on_order_qty)} {b.unit}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums">{formatNum(b.inventory_position_qty)} {b.unit}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums text-red-700">{b.expired_qty_excluded > 0 ? `${formatNum(b.expired_qty_excluded)} ${b.unit}` : "—"}</td>
                  <td className="px-3 py-1.5 tabular-nums">{b.earliest_expiry_date ?? "—"}</td>
                  <td className="px-3 py-1.5 tabular-nums text-slate-600">
                    {b.last_physical_count_date ? `${b.last_physical_count_date} (Δ ${formatNum(b.last_physical_variance_qty)})` : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && data.events.length > 0 && (
        <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm overflow-x-auto">
          <h2 className="text-sm font-semibold mb-2">Recent Ledger Events ({data.events.length})</h2>
          <table className="w-full text-xs">
            <thead className="text-left text-slate-500 border-b border-slate-200">
              <tr>
                <th className="py-1 pr-3">Date</th>
                <th className="py-1 pr-3">Type</th>
                <th className="py-1 pr-3">Ingredient</th>
                <th className="py-1 pr-3 text-right">Delta</th>
                <th className="py-1 pr-3">Actor</th>
                <th className="py-1">Note</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.events.slice(0, 15).map((ev) => (
                <tr key={ev.event_id}>
                  <td className="py-1 pr-3 tabular-nums">{ev.event_date}</td>
                  <td className="py-1 pr-3 font-medium">{ev.event_type}</td>
                  <td className="py-1 pr-3">{ev.ingredient_id}</td>
                  <td className="py-1 pr-3 text-right tabular-nums">{formatNum(ev.qty_delta)} {ev.unit}</td>
                  <td className="py-1 pr-3">{ev.actor}</td>
                  <td className="py-1 text-slate-500">{ev.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
