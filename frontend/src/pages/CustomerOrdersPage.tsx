import { useCallback, useEffect, useState } from "react";
import {
  type CustomerOrderStatus,
  type ManagerCustomerOrder,
  type ManagerCustomerOrdersResponse,
  type PaymentMethod,
  billCafeCustomerOrder,
  formatInr,
  getCafeCustomerOrders,
  updateCafeCustomerOrderStatus,
} from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { EmptyState } from "../components/ui/EmptyState";
import { useToast } from "../components/ui/Toast";
import { friendlyError } from "../lib/labels";

const STATUS_FILTERS: { id: "all" | CustomerOrderStatus; label: string }[] = [
  { id: "all", label: "All" },
  { id: "placed", label: "Placed" },
  { id: "preparing", label: "Preparing" },
  { id: "ready", label: "Ready" },
  { id: "served", label: "Served" },
  { id: "billed", label: "Billed" },
  { id: "cancelled", label: "Cancelled" },
];

function statusTone(status: CustomerOrderStatus): "neutral" | "amber" | "success" | "danger" | "info" {
  switch (status) {
    case "placed":
      return "amber";
    case "preparing":
      return "info";
    case "ready":
      return "success";
    case "served":
      return "info";
    case "billed":
      return "success";
    case "cancelled":
      return "danger";
    default:
      return "neutral";
  }
}

function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

export default function CustomerOrdersPage({
  outletId,
  refreshTick,
  onDataChanged,
}: {
  outletId: string;
  refreshTick: number;
  onDataChanged: () => void;
}) {
  const { showToast } = useToast();
  const [data, setData] = useState<ManagerCustomerOrdersResponse | null>(null);
  const [statusFilter, setStatusFilter] = useState<"all" | CustomerOrderStatus>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [billingId, setBillingId] = useState<string | null>(null);
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("upi");
  const [receiptOrder, setReceiptOrder] = useState<ManagerCustomerOrder | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await getCafeCustomerOrders(outletId, statusFilter);
      setData(res);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setLoading(false);
    }
  }, [outletId, statusFilter]);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load, refreshTick]);

  // Auto-refresh live orders every 5s
  useEffect(() => {
    const timer = window.setInterval(() => {
      getCafeCustomerOrders(outletId, statusFilter)
        .then((res) => setData(res))
        .catch(() => undefined);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [outletId, statusFilter]);

  // Lock body scroll while printable receipt overlay is open
  useEffect(() => {
    if (!receiptOrder) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [receiptOrder]);

  async function handleStatus(
    order: ManagerCustomerOrder,
    next: "preparing" | "ready" | "served" | "cancelled"
  ) {
    setBusyId(order.order_id);
    try {
      const updated = await updateCafeCustomerOrderStatus(order.order_id, next);
      showToast(
        next === "served" && updated.stock_depleted
          ? `${order.order_number} marked served · stock deducted.`
          : `${order.order_number} marked ${next}.`
      );
      await load();
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyId(null);
    }
  }

  async function handleBill(order: ManagerCustomerOrder) {
    setBusyId(order.order_id);
    try {
      const billed = await billCafeCustomerOrder(order.order_id, paymentMethod);
      showToast(
        `Invoice ${billed.bill?.invoice_number ?? ""} generated — ${formatInr(billed.grand_total_inr)} (${paymentMethod.toUpperCase()}).`
      );
      setBillingId(null);
      setReceiptOrder(billed);
      await load();
      onDataChanged();
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusyId(null);
    }
  }

  if (error) {
    return (
      <EmptyState
        tone="danger"
        title="Couldn't load live customer orders"
        description={error}
        action={<Button onClick={() => void load()}>Try again</Button>}
      />
    );
  }

  return (
    <div className="space-y-5">
      <header className="no-print flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Live Orders</h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Track incoming customer orders from selection to serving, FEFO stock deduction, and GST billing.
          </p>
          <p className="text-[11px] font-medium text-emerald-800 mt-1" data-testid="live-orders-data-label">
            Data source: Real QR orders only (separate from synthetic sales and demo hourly data).
          </p>
        </div>
        <Button size="sm" variant="secondary" onClick={() => void load()}>
          Refresh
        </Button>
      </header>

      {/* Filter Pills */}
      <div className="no-print flex flex-wrap gap-1.5">
        {STATUS_FILTERS.map((f) => {
          const count = data?.counts[f.id] ?? 0;
          const active = statusFilter === f.id;
          return (
            <button
              key={f.id}
              type="button"
              onClick={() => setStatusFilter(f.id)}
              className={`px-3 py-1.5 rounded-full text-xs font-medium border transition-colors cursor-pointer ${
                active
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
              }`}
            >
              {f.label}{" "}
              <span className={active ? "text-slate-300" : "text-slate-400"}>{count}</span>
            </button>
          );
        })}
      </div>

      {loading && !data ? (
        <div className="py-12 text-center text-sm text-slate-500">Loading live orders…</div>
      ) : !data || data.orders.length === 0 ? (
        <EmptyState
          title="No customer orders yet"
          description="When a guest selects items and places an order from the public Customer Menu, it appears here automatically."
        />
      ) : (
        <div className="no-print space-y-3">
          {data.orders.map((order) => {
            const busy = busyId === order.order_id;
            const isBilling = billingId === order.order_id;
            return (
              <article
                key={order.order_id}
                className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs space-y-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-bold text-slate-900 font-mono">
                        {order.order_number}
                      </span>
                      <Badge tone={statusTone(order.status)}>
                        {order.status.charAt(0).toUpperCase() + order.status.slice(1)}
                      </Badge>
                      <span className="text-xs font-medium text-slate-700">{order.table_label}</span>
                      {order.customer_name && (
                        <span className="text-xs text-slate-500">· {order.customer_name}</span>
                      )}
                      {order.bill && (
                        <Badge tone="success">{order.bill.invoice_number}</Badge>
                      )}
                    </div>
                    <div className="text-[11px] text-slate-500">
                      Placed at {formatTime(order.created_at_utc)}
                      {order.handled_by ? ` · Last updated by ${order.handled_by}` : ""}
                      {order.stock_depleted ? " · Stock deducted (FEFO)" : ""}
                    </div>
                  </div>

                  <div className="text-right tabular-nums">
                    <div className="text-base font-bold text-slate-900">
                      {formatInr(order.grand_total_inr)}
                    </div>
                    <div className="text-[11px] text-slate-500">
                      incl. {order.tax_rate_pct}% GST
                      {order.discount_inr > 0 ? ` · saved ${formatInr(order.discount_inr)}` : ""}
                    </div>
                  </div>
                </div>

                {/* Line Items */}
                <ul className="divide-y divide-slate-100 border-y border-slate-100 text-xs">
                  {order.items.map((item) => (
                    <li key={`${order.order_id}_${item.menu_item_id}`} className="py-1.5 flex items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-semibold text-slate-900 tabular-nums">{item.qty}×</span>
                        <span className="text-slate-800">{item.menu_item_name}</span>
                        {item.offer_label && <Badge tone="success">{item.offer_label}</Badge>}
                      </div>
                      <span className="tabular-nums text-slate-700">{formatInr(item.line_total_inr)}</span>
                    </li>
                  ))}
                </ul>

                {/* Actions */}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap gap-2">
                    {order.status === "placed" && (
                      <Button size="sm" disabled={busy} onClick={() => void handleStatus(order, "preparing")}>
                        Start preparing
                      </Button>
                    )}
                    {order.status === "preparing" && (
                      <Button size="sm" disabled={busy} onClick={() => void handleStatus(order, "ready")}>
                        Mark ready
                      </Button>
                    )}
                    {(order.status === "preparing" || order.status === "ready") && (
                      <Button
                        size="sm"
                        variant={order.status === "ready" ? "primary" : "secondary"}
                        disabled={busy}
                        onClick={() => void handleStatus(order, "served")}
                      >
                        Mark served
                      </Button>
                    )}
                    {order.status === "served" && !isBilling && (
                      <Button size="sm" onClick={() => setBillingId(order.order_id)}>
                        Generate bill &amp; mark paid
                      </Button>
                    )}
                    {order.bill && (
                      <Button size="sm" variant="secondary" onClick={() => setReceiptOrder(order)}>
                        Print receipt
                      </Button>
                    )}
                  </div>

                  {(order.status === "placed" || order.status === "preparing" || order.status === "ready") && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void handleStatus(order, "cancelled")}
                    >
                      Cancel
                    </Button>
                  )}
                </div>

                {/* Inline Payment Method & Billing Form */}
                {isBilling && order.status === "served" && (
                  <div className="rounded-xl bg-slate-50 border border-slate-200 p-3 flex flex-wrap items-center justify-between gap-3">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="font-semibold text-slate-700">Payment method:</span>
                      {(["upi", "cash", "card"] as PaymentMethod[]).map((m) => (
                        <button
                          key={m}
                          type="button"
                          onClick={() => setPaymentMethod(m)}
                          className={`px-3 py-1 rounded-lg border font-semibold uppercase cursor-pointer transition-colors ${
                            paymentMethod === m
                              ? "bg-indigo-600 text-white border-indigo-600"
                              : "bg-white text-slate-700 border-slate-300 hover:bg-slate-100"
                          }`}
                        >
                          {m}
                        </button>
                      ))}
                      <span className="text-[11px] text-slate-500">
                        (Simulated local record — no real charge)
                      </span>
                    </div>
                    <div className="flex gap-2">
                      <Button size="sm" variant="secondary" onClick={() => setBillingId(null)}>
                        Cancel
                      </Button>
                      <Button size="sm" disabled={busy} onClick={() => void handleBill(order)}>
                        Confirm paid ({formatInr(order.grand_total_inr)})
                      </Button>
                    </div>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}

      {/* Full-Screen Printable GST Receipt */}
      {receiptOrder && receiptOrder.bill && (
        <div className="fixed inset-0 z-50 bg-white overflow-y-auto p-6 sm:p-10">
          <div className="max-w-md mx-auto space-y-5">
            <div className="no-print flex items-center justify-between border-b border-slate-200 pb-3">
              <span className="text-sm font-semibold text-slate-900">Tax Invoice Receipt</span>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => window.print()}>
                  Print receipt
                </Button>
                <Button size="sm" variant="secondary" onClick={() => setReceiptOrder(null)}>
                  Close
                </Button>
              </div>
            </div>

            <div className="text-center border-b border-dashed border-slate-300 pb-3 space-y-1">
              <div className="text-xs font-semibold uppercase tracking-widest text-indigo-700">
                {receiptOrder.outlet_name}
              </div>
              <h2 className="text-xl font-bold text-slate-900">
                Invoice {receiptOrder.bill.invoice_number}
              </h2>
              <div className="text-xs text-slate-500">
                Order {receiptOrder.order_number} · {receiptOrder.table_label}
                {receiptOrder.customer_name ? ` · ${receiptOrder.customer_name}` : ""}
              </div>
              <div className="text-[11px] text-slate-400">
                {new Date(receiptOrder.bill.paid_at_utc).toLocaleString("en-IN")}
              </div>
            </div>

            <table className="w-full text-xs">
              <thead className="border-b border-slate-200 text-slate-500">
                <tr>
                  <th className="py-1.5 text-left">Item</th>
                  <th className="py-1.5 text-center">Qty</th>
                  <th className="py-1.5 text-right">Rate</th>
                  <th className="py-1.5 text-right">Amount</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {receiptOrder.items.map((item) => (
                  <tr key={item.menu_item_id}>
                    <td className="py-1.5">
                      <div className="font-medium text-slate-900">{item.menu_item_name}</div>
                      {item.offer_label && (
                        <div className="text-[10px] text-emerald-700">{item.offer_label}</div>
                      )}
                    </td>
                    <td className="py-1.5 text-center tabular-nums">{item.qty}</td>
                    <td className="py-1.5 text-right tabular-nums">{formatInr(item.unit_final_price_inr)}</td>
                    <td className="py-1.5 text-right tabular-nums font-medium">{formatInr(item.line_total_inr)}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            <div className="border-t border-dashed border-slate-300 pt-3 space-y-1 text-xs tabular-nums">
              {receiptOrder.discount_inr > 0 && (
                <div className="flex justify-between text-emerald-700">
                  <span>Special savings</span>
                  <span>−{formatInr(receiptOrder.discount_inr)}</span>
                </div>
              )}
              <div className="flex justify-between text-slate-700">
                <span>Subtotal</span>
                <span>{formatInr(receiptOrder.subtotal_inr)}</span>
              </div>
              <div className="flex justify-between text-slate-600">
                <span>CGST ({receiptOrder.tax_rate_pct / 2}%)</span>
                <span>{formatInr(receiptOrder.cgst_inr)}</span>
              </div>
              <div className="flex justify-between text-slate-600">
                <span>SGST ({receiptOrder.tax_rate_pct / 2}%)</span>
                <span>{formatInr(receiptOrder.sgst_inr)}</span>
              </div>
              <div className="flex justify-between text-base font-bold text-slate-900 pt-2 border-t border-slate-200">
                <span>Grand Total</span>
                <span>{formatInr(receiptOrder.grand_total_inr)}</span>
              </div>
            </div>

            <div className="text-center text-xs text-slate-600 border-t border-slate-100 pt-3 space-y-1">
              <div>
                Paid via <strong className="uppercase">{receiptOrder.bill.payment_method}</strong> · Cashier:{" "}
                <strong>{receiptOrder.bill.billed_by}</strong>
              </div>
              <div className="text-[11px] text-slate-400">
                Simulated local payment record — no real charge. Thank you for dining with us!
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
