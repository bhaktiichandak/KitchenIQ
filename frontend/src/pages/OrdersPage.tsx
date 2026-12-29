import { useCallback, useEffect, useState } from "react";
import {
  type CafeActionsResponse,
  type LedgerResponse,
  type ShortageActionRow,
  type SupplierEmailDraft,
  type UserRole,
  checkSmtpConfig,
  createEmailDraft,
  createEmailDraftAgent,
  decideEmailDraft,
  editEmailDraft,
  formatInr,
  formatNum,
  getCafeActions,
  getLedger,
  receiveEmailPo,
  seedDemoLedger,
  sendEmailDraft,
  updateEmailDraftQuantity,
} from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { useToast } from "../components/ui/Toast";
import ConfidenceStrip from "../components/ConfidenceStrip";
import {
  TOOLTIPS,
  formatShortDate,
  friendlyError,
  orderStatusLabel,
  riskLabel,
} from "../lib/labels";
import type { Screen } from "../App";

type OrderFilter = "all" | "to_draft" | "draft" | "approved" | "sent" | "done";

interface OrdersPageProps {
  outletId: string;
  mode: "synthetic" | "uploaded";
  userRole: UserRole;
  refreshTick: number;
  onDataChanged: () => void;
  onNavigate: (s: Screen) => void;
}

export default function OrdersPage({
  outletId,
  mode,
  userRole,
  refreshTick,
  onDataChanged,
}: OrdersPageProps) {
  const canManage = userRole === "owner" || userRole === "manager";
  const isOwner = userRole === "owner";
  const { showToast } = useToast();
  const [ledger, setLedger] = useState<LedgerResponse | null>(null);
  const [actions, setActions] = useState<CafeActionsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState<OrderFilter>("all");
  const [seeding, setSeeding] = useState(false);

  // Edit wording
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editSubject, setEditSubject] = useState("");
  const [editBody, setEditBody] = useState("");

  // Edit quantity (server-validated MOQ / pack size / max capacity)
  const [qtyEditId, setQtyEditId] = useState<string | null>(null);
  const [qtyEditVal, setQtyEditVal] = useState("");
  const [qtyEditReason, setQtyEditReason] = useState("Adjusted order quantity");

  // Approve / reject inline confirmation
  const [deciding, setDeciding] = useState<{ draft: SupplierEmailDraft; action: "approve" | "reject" } | null>(null);
  const [reasonText, setReasonText] = useState("Reviewed and confirmed");

  // Receive delivery
  const [receivingId, setReceivingId] = useState<string | null>(null);
  const [recvExpiry, setRecvExpiry] = useState(() => {
    const d = new Date();
    d.setDate(d.getDate() + 5);
    return d.toISOString().slice(0, 10);
  });

  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [expandedEmailId, setExpandedEmailId] = useState<string | null>(null);
  const [expandedTraceId, setExpandedTraceId] = useState<string | null>(null);
  const [testRecipientMap, setTestRecipientMap] = useState<Record<string, string>>({});
  const [smtpCheckMsg, setSmtpCheckMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [checkingSmtp, setCheckingSmtp] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [ledRes, actRes] = await Promise.all([
        getLedger(outletId),
        getCafeActions(outletId, mode),
      ]);
      setLedger(ledRes);
      setActions(actRes);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setLoading(false);
    }
  }, [outletId, mode]);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load, refreshTick]);

  async function handleSeed() {
    setSeeding(true);
    try {
      await seedDemoLedger(outletId);
      showToast("Demo stock loaded (3 days of sample sales applied).");
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setSeeding(false);
    }
  }

  async function handleDraft(row: ShortageActionRow) {
    setBusyKey(`draft-${row.ingredient_id}`);
    try {
      await createEmailDraft({
        outlet_id: outletId,
        ingredient_id: row.ingredient_id,
        ingredient_name: row.ingredient_name,
        supplier_id: row.supplier_id,
        supplier_name: row.supplier_name,
        quantity: row.suggested_order_qty,
        unit: row.unit,
        unit_price: row.unit_price_inr,
        expected_arrival_date: row.expected_arrival_date,
        is_demo: true,
        note: "Drafted from Orders screen",
      });
      showToast(`Draft order created for ${row.ingredient_name}.`);
      onDataChanged();
    } catch (err) {
      const msg = friendlyError(err);
      if (/open po|already exists|duplicate|409/i.test(msg)) {
        showToast(`An order for ${row.ingredient_name} is already open.`, "info");
      } else {
        showToast(msg, "error");
      }
    } finally {
      setBusyKey(null);
    }
  }

  async function handleSaveEdit(draftId: string) {
    setBusyKey(`edit-${draftId}`);
    try {
      await editEmailDraft(draftId, {
        subject: editSubject,
        body: editBody,
        reason: "Updated email wording",
      });
      setEditingId(null);
      showToast("Order email wording saved.");
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleSaveQty(draftId: string) {
    setBusyKey(`qty-${draftId}`);
    try {
      const updated = await updateEmailDraftQuantity(draftId, {
        quantity: Number(qtyEditVal),
        reason: qtyEditReason.trim() || "Adjusted order quantity",
      });
      setQtyEditId(null);
      showToast(`Order updated to ${formatNum(updated.quantity)} ${updated.unit} (${formatInr(updated.total_cost)}).`);
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleConfirmDecision(e: React.FormEvent) {
    e.preventDefault();
    if (!deciding) return;
    setBusyKey(`decide-${deciding.draft.draft_id}`);
    try {
      await decideEmailDraft(
        deciding.draft.draft_id,
        deciding.action,
        reasonText.trim() || `${deciding.action === "approve" ? "Approved" : "Rejected"} by manager`
      );
      showToast(
        deciding.action === "approve"
          ? `Order approved for ${deciding.draft.ingredient_name}.`
          : `Order rejected for ${deciding.draft.ingredient_name}. Stock alert is open again.`
      );
      setDeciding(null);
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleDraftAgent(row: ShortageActionRow) {
    setBusyKey(`agent-${row.ingredient_id}`);
    try {
      const created = await createEmailDraftAgent({
        outlet_id: outletId,
        mode,
        ingredient_id: row.ingredient_id,
        ingredient_name: row.ingredient_name,
        supplier_id: row.supplier_id,
        supplier_name: row.supplier_name,
        quantity: row.suggested_order_qty,
        unit: row.unit,
        unit_price: row.unit_price_inr,
        expected_arrival_date: row.expected_arrival_date,
        is_demo: true,
        note: `AI-agent draft (${row.risk_class})`,
      });
      setExpandedTraceId(created.draft_id);
      setExpandedEmailId(created.draft_id);
      showToast(`AI agent drafted order email for ${row.ingredient_name} — please review & approve.`);
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleVerifySmtp() {
    setCheckingSmtp(true);
    setSmtpCheckMsg(null);
    try {
      const res = await checkSmtpConfig();
      setSmtpCheckMsg({ ok: res.ok, text: res.message });
    } catch (err) {
      setSmtpCheckMsg({ ok: false, text: friendlyError(err) });
    } finally {
      setCheckingSmtp(false);
    }
  }

  async function handleSend(draft: SupplierEmailDraft) {
    setBusyKey(`send-${draft.draft_id}`);
    try {
      const overrideEmail = (
        testRecipientMap[draft.draft_id] ?? ledger?.smtp_status?.test_recipient ?? ""
      ).trim();
      const res = await sendEmailDraft(
        draft.draft_id,
        "Preview / send from Orders",
        overrideEmail || undefined
      );
      if (Boolean(res.dry_run)) {
        showToast(
          `Email preview ready${overrideEmail ? ` for ${overrideEmail}` : ""} — configure .env SMTP to send live.`,
          "info"
        );
      } else {
        showToast(`Test email sent to ${String(res.to ?? overrideEmail)}!`);
      }
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleReceive(draft: SupplierEmailDraft) {
    setBusyKey(`recv-${draft.draft_id}`);
    try {
      await receiveEmailPo(draft.draft_id, {
        delivery_date: new Date().toISOString().slice(0, 10),
        expiry_date: recvExpiry,
        reason: "Delivery received and added to stock",
      });
      setReceivingId(null);
      showToast(`Delivery recorded for ${draft.ingredient_name} — stock updated.`);
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyKey(null);
    }
  }

  if (error) {
    return (
      <EmptyState
        tone="danger"
        title="Couldn't load orders"
        description={error}
        action={<Button onClick={() => { setLoading(true); void load(); }}>Try again</Button>}
      />
    );
  }

  if (loading || !ledger || !actions) {
    return <div className="py-12 text-center text-sm text-slate-500">Loading orders…</div>;
  }

  const toDraft = actions.ledger_initialized ? actions.actions_to_order : [];
  const drafts = ledger.email_drafts;
  const waitingDrafts = drafts.filter((d) => d.status === "draft");
  const approvedDrafts = drafts.filter((d) => d.status === "approved");
  const sentDrafts = drafts.filter((d) => d.status === "sent");
  const doneDrafts = drafts.filter((d) => d.status === "received" || d.status === "rejected");

  const filterOptions: { id: OrderFilter; label: string; count: number }[] = [
    { id: "all", label: "All", count: toDraft.length + drafts.length },
    { id: "to_draft", label: "Needs draft", count: toDraft.length },
    { id: "draft", label: "Waiting approval", count: waitingDrafts.length },
    { id: "approved", label: "Ready to send", count: approvedDrafts.length },
    { id: "sent", label: "On the way", count: sentDrafts.length },
    { id: "done", label: "Done", count: doneDrafts.length },
  ];

  const showToDraft = (filter === "all" || filter === "to_draft") && toDraft.length > 0;
  const visibleDrafts = drafts.filter((d) => {
    if (filter === "all") return true;
    if (filter === "draft") return d.status === "draft";
    if (filter === "approved") return d.status === "approved";
    if (filter === "sent") return d.status === "sent";
    if (filter === "done") return d.status === "received" || d.status === "rejected";
    return false;
  });

  const smtpConfigured = ledger.smtp_status.smtp_configured;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Orders</h1>
          <div className="mt-1"><ConfidenceStrip outletId={outletId} mode={mode} /></div>
          <p className="text-sm text-slate-600 mt-0.5 flex flex-wrap items-center gap-1.5">
            <span>Draft with Agentic AI, approve, send to your test email, and receive deliveries.</span>
            <Badge tone={smtpConfigured ? "success" : "amber"}>
              <span>
                {smtpConfigured
                  ? `Live test mode → ${ledger.smtp_status.test_recipient}`
                  : "Preview mode (.env SMTP not set)"}
              </span>
              <InfoTooltip text={TOOLTIPS.previewMode} label="About email sending" />
            </Badge>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isOwner && (
            <Button size="sm" variant="secondary" onClick={() => void handleVerifySmtp()} disabled={checkingSmtp}>
              {checkingSmtp ? "Checking SMTP…" : "Check SMTP login"}
            </Button>
          )}
          {!ledger.has_stock_data && isOwner && (
            <Button onClick={handleSeed} disabled={seeding}>
              {seeding ? "Loading…" : "Load demo data"}
            </Button>
          )}
        </div>
      </header>

      {actions.stale_data?.is_stale && (
        <div
          data-testid="stale-data-banner"
          className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-950"
        >
          <strong>Stale data:</strong> {actions.stale_data.stale_message}
        </div>
      )}

      {smtpCheckMsg && (
        <div
          className={`rounded-xl border px-3.5 py-2.5 text-xs ${
            smtpCheckMsg.ok
              ? "bg-emerald-50 border-emerald-200 text-emerald-900"
              : "bg-amber-50 border-amber-200 text-amber-950"
          }`}
        >
          {smtpCheckMsg.text}
        </div>
      )}

      {!smtpConfigured && (
        <Collapsible
          title="How to send real test emails to your own inbox (.env setup)"
          subtitle="Never paste your password in chat or the browser"
        >
          <ol className="list-decimal pl-5 mt-2 space-y-1 text-xs text-slate-700">
            <li>Copy <code className="font-mono">.env.example</code> to <code className="font-mono">.env</code> in the project root (already gitignored).</li>
            <li>For Gmail, enable 2-Step Verification and create a 16-char <strong>App Password</strong>.</li>
            <li>Fill <code className="font-mono">KITCHENIQ_SMTP_HOST=smtp.gmail.com</code>, <code className="font-mono">KITCHENIQ_SMTP_USER</code>, <code className="font-mono">KITCHENIQ_SMTP_PASS</code>, and <code className="font-mono">KITCHENIQ_TEST_EMAIL_TO</code>, then restart the backend.</li>
            <li>Optional live LLM wording: set <code className="font-mono">KITCHENIQ_LLM_PROVIDER=gemini</code> (or <code className="font-mono">openai</code>) and <code className="font-mono">KITCHENIQ_LLM_API_KEY</code>.</li>
          </ol>
        </Collapsible>
      )}

      {!ledger.has_stock_data ? (
        <EmptyState
          tone="amber"
          title="Load stock data to see what needs ordering"
          description={
            isOwner
              ? "Once stock is loaded, low-stock ingredients will appear here with suggested order quantities and draft emails."
              : "Ask the owner to load opening stock data for this outlet."
          }
          action={
            isOwner ? (
              <Button onClick={handleSeed} disabled={seeding}>
                {seeding ? "Loading…" : "Load demo data"}
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          {/* Filter Pills */}
          <div className="flex flex-wrap gap-1.5">
            {filterOptions.map((opt) => {
              const active = filter === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setFilter(opt.id)}
                  className={`px-3 py-1.5 rounded-full text-xs font-medium border transition cursor-pointer ${
                    active
                      ? "bg-slate-900 text-white border-slate-900"
                      : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
                  }`}
                >
                  {opt.label}{" "}
                  <span className={`ml-1 tabular-nums ${active ? "text-slate-300" : "text-slate-400"}`}>
                    {opt.count}
                  </span>
                </button>
              );
            })}
          </div>

          {/* Approve / Reject Confirmation Panel */}
          {deciding && (
            <form
              onSubmit={handleConfirmDecision}
              className="rounded-xl border-2 border-indigo-500 bg-indigo-50/60 p-4 space-y-3"
            >
              <div className="text-sm font-semibold text-slate-900">
                {deciding.action === "approve" ? "Approve order" : "Reject order"}: {deciding.draft.ingredient_name} (
                {formatNum(deciding.draft.quantity)} {deciding.draft.unit} · {formatInr(deciding.draft.total_cost)})
              </div>
              <label className="block text-xs">
                <span className="font-medium text-slate-700">Short reason (recorded under your signed-in account)</span>
                <input
                  required
                  value={reasonText}
                  onChange={(e) => setReasonText(e.target.value)}
                  className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm"
                />
              </label>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="submit"
                  variant={deciding.action === "approve" ? "success" : "danger"}
                  disabled={busyKey === `decide-${deciding.draft.draft_id}`}
                >
                  {deciding.action === "approve" ? "Confirm approve" : "Confirm reject"}
                </Button>
                <Button variant="secondary" onClick={() => setDeciding(null)}>
                  Cancel
                </Button>
              </div>
            </form>
          )}

          {/* Items Needing a Draft */}
          {showToDraft && (
            <section className="space-y-2.5">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
                Needs a draft ({toDraft.length})
                <InfoTooltip text={TOOLTIPS.reorderRule} label="How items are flagged" />
              </h2>
              <div className="space-y-2.5">
                {toDraft.map((row) => {
                  const risk = riskLabel(row.risk_class);
                  return (
                    <div
                      key={row.ingredient_id}
                      className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
                    >
                      <div className="space-y-1 min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-semibold text-slate-900">{row.ingredient_name}</span>
                          <Badge tone={risk.tone}>{risk.label}</Badge>
                          <span className="text-xs text-slate-500">
                            ~{formatNum(row.days_of_cover, 1)} days left
                          </span>
                        </div>
                        <p className="text-xs text-slate-600">
                          On hand: <span className="tabular-nums font-medium">{formatNum(row.estimated_stock_qty)} {row.unit}</span>
                          {" · "}On order: <span className="tabular-nums">{formatNum(row.on_order_qty)} {row.unit}</span>
                          {" · "}Order{" "}
                          <strong className="text-slate-900 tabular-nums">
                            {formatNum(row.suggested_order_qty)} {row.unit} ({formatInr(row.estimated_po_cost_inr)})
                          </strong>{" "}
                          from {row.supplier_name}, arrives {formatShortDate(row.expected_arrival_date)}
                        </p>
                      </div>
                      {canManage && (
                        <div className="flex flex-wrap gap-2 sm:shrink-0 w-full sm:w-auto">
                          <Button
                            onClick={() => void handleDraftAgent(row)}
                            disabled={busyKey === `agent-${row.ingredient_id}` || busyKey === `draft-${row.ingredient_id}`}
                            className="flex-1 sm:flex-initial"
                          >
                            {busyKey === `agent-${row.ingredient_id}` ? "Agent drafting…" : "AI Draft Email"}
                          </Button>
                          <Button
                            variant="secondary"
                            onClick={() => handleDraft(row)}
                            disabled={busyKey === `draft-${row.ingredient_id}` || busyKey === `agent-${row.ingredient_id}`}
                            className="flex-1 sm:flex-initial"
                          >
                            {busyKey === `draft-${row.ingredient_id}` ? "Drafting…" : "Quick draft"}
                          </Button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {/* Supplier Order Drafts */}
          {visibleDrafts.length > 0 && (
            <section className="space-y-2.5">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                Supplier orders ({visibleDrafts.length})
              </h2>
              <div className="space-y-3">
                {visibleDrafts.map((d) => {
                  const st = orderStatusLabel(d.status, d.send_mode);
                  const isEditing = editingId === d.draft_id;
                  const isExpanded = expandedEmailId === d.draft_id;

                  return (
                    <div
                      key={d.draft_id}
                      className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-3"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="space-y-0.5 min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {d.ingredient_name} — {formatNum(d.quantity)} {d.unit}
                            </span>
                            <Badge tone={st.tone}>{st.label}</Badge>
                          </div>
                          <div className="text-xs text-slate-600">
                            {d.supplier_name} ·{" "}
                            <span className="font-semibold tabular-nums text-slate-900">
                              {formatInr(d.total_cost)}
                            </span>{" "}
                            · Arrives {formatShortDate(d.expected_arrival_date)}
                          </div>
                        </div>
                      </div>

                      {isEditing ? (
                        <div className="space-y-2">
                          <label className="block text-xs">
                            <span className="font-medium text-slate-600">Email subject</span>
                            <input
                              value={editSubject}
                              onChange={(e) => setEditSubject(e.target.value)}
                              className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs font-medium"
                            />
                          </label>
                          <label className="block text-xs">
                            <span className="font-medium text-slate-600">Email message</span>
                            <textarea
                              value={editBody}
                              onChange={(e) => setEditBody(e.target.value)}
                              rows={6}
                              className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs leading-relaxed"
                            />
                          </label>
                          <div className="flex flex-wrap gap-2">
                            <Button
                              size="sm"
                              onClick={() => handleSaveEdit(d.draft_id)}
                              disabled={busyKey === `edit-${d.draft_id}`}
                            >
                              Save changes
                            </Button>
                            <Button size="sm" variant="secondary" onClick={() => setEditingId(null)}>
                              Cancel
                            </Button>
                          </div>
                        </div>
                      ) : (
                        <div className="space-y-2">
                          <div className="flex flex-wrap items-center gap-3">
                            <button
                              type="button"
                              onClick={() => setExpandedEmailId(isExpanded ? null : d.draft_id)}
                              className="text-xs font-medium text-indigo-700 hover:underline cursor-pointer"
                            >
                              {isExpanded ? "Hide email text ▾" : "View email text ▸"}
                            </button>
                            {d.agent_trace && d.agent_trace.length > 0 && (
                              <button
                                type="button"
                                onClick={() => setExpandedTraceId(expandedTraceId === d.draft_id ? null : d.draft_id)}
                                className="inline-flex items-center gap-1 text-xs font-medium text-emerald-700 hover:underline cursor-pointer"
                              >
                                <Badge tone="success">AI Agent · {d.agent_trace.length} steps</Badge>
                                <span>{expandedTraceId === d.draft_id ? "Hide trace ▾" : "View trace ▸"}</span>
                              </button>
                            )}
                          </div>
                          {expandedTraceId === d.draft_id && d.agent_trace && (
                            <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 p-3 space-y-1.5 text-xs">
                              <div className="font-semibold text-emerald-950">
                                Agentic AI Reasoning Trace (draft-only — human approval required)
                              </div>
                              <ol className="space-y-1">
                                {d.agent_trace.map((st) => (
                                  <li key={st.step} className="flex flex-wrap items-start gap-1.5 text-emerald-950">
                                    <Badge tone={st.status === "ok" ? "success" : "amber"}>
                                      {st.step}. {st.tool}
                                    </Badge>
                                    <span className="text-[11px] text-slate-700">{st.summary}</span>
                                  </li>
                                ))}
                              </ol>
                            </div>
                          )}
                          {isExpanded && (
                            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-1.5 text-xs">
                              <div className="text-slate-500">To: {d.to_email}</div>
                              <div className="font-semibold text-slate-900">{d.subject}</div>
                              <pre className="whitespace-pre-wrap font-sans text-slate-700 leading-relaxed max-h-48 overflow-y-auto">
                                {d.body}
                              </pre>
                            </div>
                          )}
                        </div>
                      )}

                      {qtyEditId === d.draft_id && (
                        <form
                          onSubmit={(e) => {
                            e.preventDefault();
                            void handleSaveQty(d.draft_id);
                          }}
                          className="rounded-lg bg-indigo-50 border border-indigo-200 p-3 flex flex-wrap items-end gap-2 text-xs"
                        >
                          <label className="block">
                            <span className="font-medium text-indigo-950">New quantity ({d.unit})</span>
                            <input
                              type="number"
                              step="0.01"
                              min="0.01"
                              required
                              value={qtyEditVal}
                              onChange={(e) => setQtyEditVal(e.target.value)}
                              className="mt-1 block w-28 bg-white border border-indigo-300 rounded px-2.5 py-1.5 text-xs"
                            />
                          </label>
                          <label className="block flex-1 min-w-[150px]">
                            <span className="font-medium text-indigo-950">Reason</span>
                            <input
                              value={qtyEditReason}
                              onChange={(e) => setQtyEditReason(e.target.value)}
                              className="mt-1 block w-full bg-white border border-indigo-300 rounded px-2.5 py-1.5 text-xs"
                            />
                          </label>
                          <Button size="sm" type="submit" disabled={busyKey === `qty-${d.draft_id}`}>
                            Save qty
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setQtyEditId(null)}>
                            Cancel
                          </Button>
                        </form>
                      )}

                      <div className="flex flex-wrap items-center gap-2 pt-1">
                        {d.status === "draft" && !isEditing && canManage && (
                          <>
                            <Button
                              size="sm"
                              variant="success"
                              onClick={() => {
                                setReasonText("Verified low stock");
                                setDeciding({ draft: d, action: "approve" });
                              }}
                            >
                              Approve
                            </Button>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                setQtyEditId(d.draft_id);
                                setQtyEditVal(String(d.quantity));
                                setEditingId(null);
                              }}
                            >
                              Edit qty
                            </Button>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                setEditingId(d.draft_id);
                                setEditSubject(d.subject);
                                setEditBody(d.body);
                                setQtyEditId(null);
                              }}
                            >
                              Edit wording
                            </Button>
                            <Button
                              size="sm"
                              variant="danger"
                              onClick={() => {
                                setReasonText("Not needed right now");
                                setDeciding({ draft: d, action: "reject" });
                              }}
                            >
                              Reject
                            </Button>
                          </>
                        )}

                        {d.status === "approved" && canManage && (
                          <div className="flex flex-wrap items-center gap-2">
                            <input
                              type="email"
                              aria-label="Test recipient email"
                              placeholder={ledger.smtp_status.test_recipient || "your-email@example.com"}
                              value={testRecipientMap[d.draft_id] ?? ledger.smtp_status.test_recipient ?? ""}
                              onChange={(e) =>
                                setTestRecipientMap((prev) => ({ ...prev, [d.draft_id]: e.target.value }))
                              }
                              className="w-56 bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs"
                            />
                            <Button
                              size="sm"
                              onClick={() => handleSend(d)}
                              disabled={busyKey === `send-${d.draft_id}`}
                            >
                              {busyKey === `send-${d.draft_id}`
                                ? "Sending…"
                                : smtpConfigured
                                  ? "Send test email"
                                  : "Preview email"}
                            </Button>
                          </div>
                        )}

                        {(d.status === "approved" || d.status === "sent") &&
                          (receivingId === d.draft_id ? (
                            <div className="flex flex-wrap items-center gap-2 bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5 text-xs">
                              <span className="text-slate-600">Batch expiry:</span>
                              <input
                                type="date"
                                value={recvExpiry}
                                onChange={(e) => setRecvExpiry(e.target.value)}
                                className="border border-slate-300 rounded px-2 py-1 bg-white"
                              />
                              <Button
                                size="sm"
                                onClick={() => handleReceive(d)}
                                disabled={busyKey === `recv-${d.draft_id}`}
                              >
                                Confirm received
                              </Button>
                              <Button size="sm" variant="ghost" onClick={() => setReceivingId(null)}>
                                Cancel
                              </Button>
                            </div>
                          ) : (
                            <Button size="sm" variant="secondary" onClick={() => setReceivingId(d.draft_id)}>
                              Mark received
                            </Button>
                          ))}

                        {d.decided_by && (
                          <span className="text-[11px] text-slate-500 ml-auto">
                            {d.status === "rejected" ? "Rejected" : "Approved"} by {d.decided_by}
                          </span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {!showToDraft && visibleDrafts.length === 0 && (
            <EmptyState
              tone={filter === "to_draft" || filter === "all" ? "success" : "neutral"}
              title={
                filter === "to_draft"
                  ? "Nothing needs ordering right now"
                  : filter === "draft"
                  ? "No orders waiting for approval"
                  : filter === "all"
                  ? "No orders yet"
                  : "No orders in this view"
              }
              description={
                filter === "all"
                  ? "Stock looks healthy today. Low-stock alerts and draft emails will show up here."
                  : "Try switching filters above to see other orders."
              }
              action={
                filter !== "all" ? (
                  <Button variant="secondary" size="sm" onClick={() => setFilter("all")}>
                    Show all
                  </Button>
                ) : undefined
              }
            />
          )}

          {ledger.email_audit_log.length > 0 && (
            <Collapsible
              title="Order history"
              subtitle={`${ledger.email_audit_log.length} recorded actions`}
            >
              <div className="overflow-x-auto mt-2">
                <table className="w-full text-xs">
                  <thead className="text-left text-slate-500 border-b border-slate-200">
                    <tr>
                      <th className="py-2 pr-3">Action</th>
                      <th className="py-2 pr-3">Order</th>
                      <th className="py-2 pr-3">By</th>
                      <th className="py-2 pr-3">Reason</th>
                      <th className="py-2">Time</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {ledger.email_audit_log.slice(0, 20).map((a) => (
                      <tr key={a.audit_id}>
                        <td className="py-2 pr-3 font-medium capitalize">{a.action.replace(/_/g, " ")}</td>
                        <td className="py-2 pr-3 text-slate-600">{a.po_id}</td>
                        <td className="py-2 pr-3">{a.actor}</td>
                        <td className="py-2 pr-3 text-slate-600">{a.reason}</td>
                        <td className="py-2 tabular-nums text-slate-500 whitespace-nowrap">
                          {a.timestamp_utc.slice(0, 16).replace("T", " ")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Collapsible>
          )}
        </>
      )}
    </div>
  );
}
