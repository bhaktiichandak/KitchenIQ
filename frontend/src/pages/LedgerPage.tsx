import { useCallback, useEffect, useState } from "react";
import {
  type LedgerResponse,
  type SupplierEmailDraft,
  decideEmailDraft,
  editEmailDraft,
  formatInr,
  formatNum,
  getLedger,
  postLedgerEvent,
  receiveEmailPo,
  seedDemoLedger,
  sendEmailDraft,
} from "../api";

export default function LedgerPage() {
  const [outletId, setOutletId] = useState("OUT01");
  const [reconcileIng, setReconcileIng] = useState("ING017");
  const [data, setData] = useState<LedgerResponse | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [eventType, setEventType] = useState<"opening_count" | "delivery" | "waste" | "physical_count_correction">("physical_count_correction");
  const [eventDate, setEventDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [ingId, setIngId] = useState("ING017");
  const [qty, setQty] = useState("");
  const [expiryDate, setExpiryDate] = useState("");
  const [note, setNote] = useState("");

  // Email draft actions state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editSubject, setEditSubject] = useState("");
  const [editBody, setEditBody] = useState("");
  const [actorName, setActorName] = useState("Cafe Manager");
  const [reasonText, setReasonText] = useState("Verified shortage against baseline_sS");
  const [recvDraftId, setRecvDraftId] = useState<string | null>(null);
  const [recvExpiry, setRecvExpiry] = useState(() => {
    const d = new Date();
    d.setDate(d.getDate() + 5);
    return d.toISOString().slice(0, 10);
  });
  const [lastPreview, setLastPreview] = useState<Record<string, unknown> | null>(null);

  const load = useCallback(() => {
    setErr(null);
    getLedger(outletId, reconcileIng)
      .then(setData)
      .catch((e) => setErr(String(e)));
  }, [outletId, reconcileIng]);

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
        actor: actorName || "manager",
      });
      setMsg(`Recorded ${eventType} for ${ingId} (${qty}).`);
      setQty("");
      setNote("");
      load();
    } catch (ex) {
      setErr(String(ex));
    }
  }

  function startEdit(d: SupplierEmailDraft) {
    setEditingId(d.draft_id);
    setEditSubject(d.subject);
    setEditBody(d.body);
  }

  async function saveEdit(draftId: string) {
    setErr(null);
    setMsg(null);
    try {
      await editEmailDraft(draftId, {
        subject: editSubject,
        body: editBody,
        actor: actorName || "Cafe Manager",
      });
      setEditingId(null);
      setMsg(`Updated wording for draft ${draftId}.`);
      load();
    } catch (ex) {
      setErr(String(ex));
    }
  }

  async function handleDecide(draftId: string, action: "approve" | "reject") {
    setErr(null);
    setMsg(null);
    try {
      await decideEmailDraft(draftId, action, actorName || "Cafe Manager", reasonText || `${action}d in UI`);
      setMsg(`Draft ${draftId} ${action}d by ${actorName}.`);
      load();
    } catch (ex) {
      setErr(String(ex));
    }
  }

  async function handleSend(draftId: string) {
    setErr(null);
    setMsg(null);
    try {
      const res = await sendEmailDraft(draftId, actorName || "Cafe Manager", reasonText || "Preview / test send");
      setLastPreview(res);
      setMsg(String(res.notice ?? "Preview generated."));
      load();
    } catch (ex) {
      setErr(String(ex));
    }
  }

  async function handleReceive(draftId: string) {
    setErr(null);
    setMsg(null);
    try {
      const todayStr = new Date().toISOString().slice(0, 10);
      await receiveEmailPo(draftId, {
        delivery_date: todayStr,
        expiry_date: recvExpiry,
        actor: actorName || "Cafe Manager",
        reason: "Delivery verified and added to FEFO ledger",
      });
      setRecvDraftId(null);
      setMsg(`Delivery recorded for ${draftId} (expiry ${recvExpiry}); physical stock updated.`);
      load();
    } catch (ex) {
      setErr(String(ex));
    }
  }

  const rec = data?.worked_example_reconciliation ?? null;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight flex items-center gap-2">
            Stock Ledger &amp; Supplier Emails
            <span className="text-xs px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800 font-medium">
              Estimated stock (FEFO batches)
            </span>
          </h1>
          <p className="text-xs text-slate-600 mt-1">
            Opening count + deliveries − (sales × recipes) − waste = <strong>Estimated stock</strong>. Demo seeds <strong>3 days before today</strong> so automatic sales depletion appears immediately.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <select value={outletId} onChange={(e) => setOutletId(e.target.value)} className="bg-white border border-slate-300 rounded-md px-2.5 py-1.5 font-medium">
            {["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"].map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
          <button onClick={handleSeed} className="px-3 py-1.5 rounded-md bg-amber-500 hover:bg-amber-600 text-white font-medium cursor-pointer">
            Load DEMO Opening Count (3d ago)
          </button>
        </div>
      </header>

      {msg && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs">{msg}</div>}
      {err && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{err}</div>}

      {rec && (
        <section className="bg-indigo-50/70 rounded-xl border border-indigo-200 p-4 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-indigo-950">
                Worked Reconciliation: {rec.ingredient_name} ({rec.ingredient_id})
              </h2>
              <p className="text-xs font-mono text-indigo-900 mt-0.5">{rec.formula_text}</p>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <span className="text-indigo-800">Inspect:</span>
              <select
                value={reconcileIng}
                onChange={(e) => setReconcileIng(e.target.value)}
                className="bg-white border border-indigo-300 rounded px-2 py-1 text-xs"
              >
                {(data?.balances ?? []).map((b) => (
                  <option key={b.ingredient_id} value={b.ingredient_id}>
                    {b.ingredient_name} ({b.ingredient_id})
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="grid grid-cols-2 md:grid-cols-6 gap-2 text-xs">
            <div className="bg-white rounded-lg border border-indigo-100 p-2">
              <div className="text-slate-500 text-[11px]">Opening (usable)</div>
              <div className="font-semibold tabular-nums">{formatNum(rec.opening_qty)} {rec.unit}</div>
            </div>
            <div className="bg-white rounded-lg border border-indigo-100 p-2">
              <div className="text-slate-500 text-[11px]">+ Deliveries</div>
              <div className="font-semibold tabular-nums">{formatNum(rec.delivery_qty)} {rec.unit}</div>
            </div>
            <div className="bg-white rounded-lg border border-indigo-100 p-2">
              <div className="text-slate-500 text-[11px]">− Sales × recipe</div>
              <div className="font-semibold tabular-nums text-amber-800">{formatNum(rec.sales_depletion_qty)} {rec.unit}</div>
            </div>
            <div className="bg-white rounded-lg border border-indigo-100 p-2">
              <div className="text-slate-500 text-[11px]">− Waste</div>
              <div className="font-semibold tabular-nums text-red-700">{formatNum(rec.waste_qty)} {rec.unit}</div>
            </div>
            <div className="bg-white rounded-lg border border-indigo-100 p-2">
              <div className="text-slate-500 text-[11px]">± Count Adj</div>
              <div className="font-semibold tabular-nums">{formatNum(rec.physical_adjustment_qty)} {rec.unit}</div>
            </div>
            <div className="bg-indigo-600 text-white rounded-lg p-2">
              <div className="text-indigo-100 text-[11px]">= Estimated Stock</div>
              <div className="font-bold tabular-nums">{formatNum(rec.estimated_stock_qty)} {rec.unit}</div>
            </div>
          </div>
          {rec.sales_depletion_by_date.length > 0 && (
            <div className="text-[11px] text-indigo-900/90 flex flex-wrap gap-2 pt-1">
              <span className="font-semibold">Auto-depleted sales days:</span>
              {rec.sales_depletion_by_date.map((s) => (
                <span key={s.date} className="bg-white border border-indigo-200 rounded px-2 py-0.5 tabular-nums">
                  {s.date}: −{formatNum(s.qty)} {rec.unit}
                </span>
              ))}
              <span className="text-indigo-700">(identity diff: {rec.identity_check_diff.toFixed(4)})</span>
            </div>
          )}
        </section>
      )}

      {/* Step 3: Supplier Email Drafts & Dry-Run Preview */}
      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">Supplier PO Email Drafts ({data?.email_drafts.length ?? 0})</h2>
            <p className="text-[11px] text-slate-600">
              Lifecycle: <span className="font-mono">draft → approved → sent (dry-run preview until SMTP configured) → received</span>. Physical stock is added <strong>only</strong> when delivery is recorded.
            </p>
          </div>
          <span className={`text-[11px] px-2.5 py-0.5 rounded-full font-medium ${data?.smtp_status.smtp_configured ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-900"}`}>
            {data?.smtp_status.smtp_configured ? "SMTP test mode configured" : "Dry-run preview mode (no SMTP)"}
          </span>
        </div>

        <div className="rounded-lg border border-amber-300 bg-amber-50 p-2.5 text-[11px] text-amber-900">
          <strong>{data?.smtp_status.notice ?? "Dry-run preview only until SMTP settings are added in .env."}</strong>{" "}
          Simulated approval: typed name is not authenticated. <strong>{data?.supplier_replies_notice ?? "Supplier replies are not read automatically."}</strong>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
          <label className="flex items-center gap-2">
            <span className="text-slate-600 whitespace-nowrap font-medium">Actor name:</span>
            <input value={actorName} onChange={(e) => setActorName(e.target.value)} className="flex-1 border border-slate-300 rounded px-2 py-1" />
          </label>
          <label className="flex items-center gap-2">
            <span className="text-slate-600 whitespace-nowrap font-medium">Reason:</span>
            <input value={reasonText} onChange={(e) => setReasonText(e.target.value)} className="flex-1 border border-slate-300 rounded px-2 py-1" />
          </label>
        </div>

        {!data?.email_drafts.length ? (
          <div className="text-xs text-slate-500 border border-dashed border-slate-300 rounded-lg p-3">
            No supplier email drafts yet. Click <strong>Draft Email</strong> on any trigger row in <strong>Cafe Home → Today's Actions</strong>.
          </div>
        ) : (
          <div className="space-y-3">
            {data.email_drafts.map((d) => (
              <div key={d.draft_id} className="border border-slate-200 rounded-lg p-3 space-y-2 text-xs bg-slate-50/40">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-semibold text-slate-900">{d.ingredient_name} ({d.ingredient_id})</span>{" "}
                    <span className="text-slate-500">• {d.po_id} • {d.supplier_name}</span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold tabular-nums">{formatNum(d.quantity)} {d.unit} ({formatInr(d.total_cost)})</span>
                    <span className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${
                      d.status === "approved" ? "bg-emerald-100 text-emerald-800" :
                      d.status === "sent" ? "bg-indigo-100 text-indigo-800" :
                      d.status === "received" ? "bg-slate-200 text-slate-800" :
                      d.status === "rejected" ? "bg-red-100 text-red-800" :
                      "bg-amber-100 text-amber-900"
                    }`}>{d.status}</span>
                    <span className="px-2 py-0.5 rounded bg-white border border-slate-200 text-[10px] font-mono">{d.send_mode}</span>
                  </div>
                </div>

                {editingId === d.draft_id ? (
                  <div className="space-y-2">
                    <input value={editSubject} onChange={(e) => setEditSubject(e.target.value)} className="w-full border border-slate-300 rounded px-2 py-1 text-xs font-medium bg-white" />
                    <textarea value={editBody} onChange={(e) => setEditBody(e.target.value)} rows={6} className="w-full border border-slate-300 rounded px-2 py-1 text-xs font-mono bg-white" />
                    <div className="flex gap-2">
                      <button onClick={() => saveEdit(d.draft_id)} className="px-3 py-1 rounded bg-indigo-600 text-white font-medium cursor-pointer">Save Wording</button>
                      <button onClick={() => setEditingId(null)} className="px-3 py-1 rounded bg-slate-200 text-slate-800 cursor-pointer">Cancel</button>
                    </div>
                  </div>
                ) : (
                  <div className="bg-white border border-slate-200 rounded p-2.5 space-y-1">
                    <div className="text-[11px] text-slate-500">To: <span className="font-mono">{d.to_email}</span> • ETA: <span className="font-mono">{d.expected_arrival_date}</span></div>
                    <div className="font-semibold text-slate-800">{d.subject}</div>
                    <pre className="whitespace-pre-wrap font-mono text-[11px] text-slate-700 leading-relaxed max-h-40 overflow-y-auto">{d.body}</pre>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2">
                  {d.status === "draft" && (
                    <>
                      <button onClick={() => startEdit(d)} className="px-2.5 py-1 rounded bg-white border border-slate-300 hover:bg-slate-100 font-medium cursor-pointer">Edit</button>
                      <button onClick={() => handleDecide(d.draft_id, "approve")} className="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-700 text-white font-medium cursor-pointer">Approve</button>
                      <button onClick={() => handleDecide(d.draft_id, "reject")} className="px-2.5 py-1 rounded bg-red-600 hover:bg-red-700 text-white font-medium cursor-pointer">Reject</button>
                    </>
                  )}
                  {d.status === "approved" && (
                    <button onClick={() => handleSend(d.draft_id)} className="px-2.5 py-1 rounded bg-indigo-600 hover:bg-indigo-700 text-white font-medium cursor-pointer">
                      {data?.smtp_status.smtp_configured ? "Send Test Email (once)" : "Preview Dry-Run Email (No Send)"}
                    </button>
                  )}
                  {(d.status === "approved" || d.status === "sent") && (
                    recvDraftId === d.draft_id ? (
                      <div className="flex items-center gap-1.5">
                        <span className="text-[11px] text-slate-600">Expiry:</span>
                        <input type="date" value={recvExpiry} onChange={(e) => setRecvExpiry(e.target.value)} className="border border-slate-300 rounded px-1.5 py-0.5 text-[11px] bg-white" />
                        <button onClick={() => handleReceive(d.draft_id)} className="px-2.5 py-1 rounded bg-slate-900 text-white font-medium cursor-pointer">Confirm Delivery</button>
                        <button onClick={() => setRecvDraftId(null)} className="px-2 py-1 rounded bg-slate-200 cursor-pointer">Cancel</button>
                      </div>
                    ) : (
                      <button onClick={() => setRecvDraftId(d.draft_id)} className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-900 text-white font-medium cursor-pointer">
                        Mark Delivery Received
                      </button>
                    )
                  )}
                  {d.decided_by && (
                    <span className="text-[11px] text-slate-500">Decided by {d.decided_by}: “{d.decided_reason}”</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {lastPreview && (
          <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-3 text-xs space-y-1">
            <div className="font-semibold text-indigo-950">
              {Boolean(lastPreview.dry_run) ? "DRY-RUN PREVIEW (No Email Sent)" : "TEST EMAIL SENT"}
            </div>
            <div className="text-indigo-900">{String(lastPreview.notice ?? "")}</div>
          </div>
        )}

        {data && data.email_audit_log.length > 0 && (
          <div className="pt-2 border-t border-slate-200">
            <div className="text-xs font-semibold text-slate-700 mb-1">Email &amp; PO Audit Log ({data.email_audit_log.length})</div>
            <div className="max-h-36 overflow-y-auto">
              <table className="w-full text-[11px]">
                <thead className="text-left text-slate-500 border-b border-slate-200">
                  <tr>
                    <th className="py-1 pr-2">Action</th>
                    <th className="py-1 pr-2">Draft / PO</th>
                    <th className="py-1 pr-2">Actor</th>
                    <th className="py-1 pr-2">Reason</th>
                    <th className="py-1">Time (UTC)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.email_audit_log.slice(0, 12).map((a) => (
                    <tr key={a.audit_id}>
                      <td className="py-1 pr-2 font-mono font-semibold">{a.action}</td>
                      <td className="py-1 pr-2 font-mono">{a.po_id}</td>
                      <td className="py-1 pr-2">{a.actor} ({a.actor_type})</td>
                      <td className="py-1 pr-2 text-slate-600">{a.reason}</td>
                      <td className="py-1 font-mono text-slate-500">{a.timestamp_utc.slice(0, 19)}Z</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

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
          <input required value={ingId} onChange={(e) => setIngId(e.target.value)} placeholder="ING017" className="mt-1 w-full border border-slate-300 rounded px-2 py-1.5" />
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
          No opening count recorded for {outletId}. Click <strong>Load DEMO Opening Count (3d ago)</strong> above (synthetic demo with 3 days of automatic sales depletion, 4 near-shortage items, 1 demo waste event, 1 near-expiry surplus Cream batch, and 1 expired batch).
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
          <h2 className="text-sm font-semibold mb-2">
            Recent Ledger Events ({data.events.length})
            {data.applied_sales_depletions.length > 0 && (
              <span className="ml-2 text-xs font-normal text-emerald-700">
                • Sales depleted once for: {data.applied_sales_depletions.map((s) => `${s.sale_date} (${formatNum(s.total_depleted_qty, 1)} u)`).join(", ")}
              </span>
            )}
          </h2>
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
              {data.events.slice(0, 20).map((ev) => (
                <tr key={ev.event_id} className={ev.event_type === "sales_depletion" ? "bg-amber-50/40" : ev.event_type === "waste" ? "bg-red-50/40" : ""}>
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
