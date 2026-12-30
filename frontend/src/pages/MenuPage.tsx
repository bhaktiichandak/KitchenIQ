import { useCallback, useEffect, useRef, useState } from "react";
import {
  CUSTOMER_OFFER_LABELS,
  type CafeMenuResponse,
  type CustomerMenuResponse,
  type CustomerOfferLabel,
  type CustomerOrderPublicView,
  type MenuAvailability,
  type UserRole,
  customerGetOrder,
  customerPlaceOrder,
  customerSelectItem,
  formatInr,
  formatNum,
  getCafeMenu,
  getCustomerMenu,
  updateOfferCustomerLabel,
} from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { useToast } from "../components/ui/Toast";
import { formatShortDate, friendlyError } from "../lib/labels";
import { PostersStudio, PromotionCalendarPanel } from "../components/PromotionsPostersPanel";
import type { Screen } from "../App";

function VegDot({ dietaryType }: { dietaryType: string }) {
  const isNonVeg = dietaryType.toLowerCase().includes("non");
  return (
    <span
      title={isNonVeg ? "Non-Veg" : "Veg"}
      aria-label={isNonVeg ? "Non-Veg" : "Veg"}
      className={`inline-flex items-center justify-center w-3.5 h-3.5 rounded-[3px] border shrink-0 ${
        isNonVeg ? "border-red-600" : "border-emerald-600"
      }`}
    >
      <span
        className={`w-1.5 h-1.5 rounded-full ${isNonVeg ? "bg-red-600" : "bg-emerald-600"}`}
      />
    </span>
  );
}

function AvailabilityBadge({ status }: { status: MenuAvailability["status"] }) {
  if (status === "available") return <Badge tone="success">Available</Badge>;
  if (status === "limited") return <Badge tone="amber">Limited</Badge>;
  if (status === "unavailable") return <Badge tone="danger">Unavailable</Badge>;
  return <Badge tone="neutral">Stock not loaded</Badge>;
}

const TABLE_OPTIONS = [
  "Walk-in",
  "Table 1",
  "Table 2",
  "Table 3",
  "Table 4",
  "Table 5",
  "Table 6",
  "Table 7",
  "Table 8",
  "Table 9",
  "Table 10",
  "Table 11",
  "Table 12",
  "Takeaway",
];

const ORDER_STEPS: { id: CustomerOrderPublicView["status"]; label: string }[] = [
  { id: "placed", label: "Placed" },
  { id: "preparing", label: "Preparing" },
  { id: "ready", label: "Ready" },
  { id: "served", label: "Served" },
  { id: "billed", label: "Billed" },
];

function getCustomerSessionId(): string {
  const key = "kiq_customer_session_id";
  try {
    let val = sessionStorage.getItem(key);
    if (!val) {
      val = `sess_${Math.random().toString(36).slice(2, 12)}_${Date.now().toString(36)}`;
      sessionStorage.setItem(key, val);
    }
    return val;
  } catch {
    return `sess_mem_${Math.random().toString(36).slice(2, 12)}`;
  }
}

export default function MenuPage({
  outletId,
  mode,
  userRole = "manager",
  refreshTick,
  onNavigate,
  publicCustomerOnly = false,
  initialTableLabel,
  deepLinkActive = false,
}: {
  outletId: string;
  mode: "synthetic" | "uploaded";
  userRole?: UserRole;
  refreshTick: number;
  onNavigate: (s: Screen) => void;
  publicCustomerOnly?: boolean;
  initialTableLabel?: string;
  deepLinkActive?: boolean;
}) {
  const { showToast } = useToast();
  const canManage = !publicCustomerOnly && (userRole === "owner" || userRole === "manager");
  const [view, setView] = useState<"manager" | "customer">(publicCustomerOnly ? "customer" : "manager");
  const [mgrTab, setMgrTab] = useState<"menu" | "posters" | "calendar">("menu");
  const [posterOfferId, setPosterOfferId] = useState<string | null>(null);
  const [managerData, setManagerData] = useState<CafeMenuResponse | null>(null);
  const [customerData, setCustomerData] = useState<CustomerMenuResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedCat, setSelectedCat] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [updatingLabelId, setUpdatingLabelId] = useState<string | null>(null);
  const [isFullscreenOverlay, setIsFullscreenOverlay] = useState(false);
  const boardRef = useRef<HTMLDivElement>(null);

  // Customer ordering state (browser tracks only dish name + qty; server owns all pricing & GST)
  const [sessionId] = useState<string>(() => getCustomerSessionId());
  const [tableLabel, setTableLabel] = useState<string>(initialTableLabel || "Table 1");
  useEffect(() => {
    if (initialTableLabel) {
      setTableLabel(initialTableLabel);
    }
  }, [initialTableLabel]);
  const [customerName, setCustomerName] = useState<string>("");
  const [cart, setCart] = useState<Record<string, number>>({});
  const [cartOpen, setCartOpen] = useState(false);
  const [placingOrder, setPlacingOrder] = useState(false);
  const [activeOrder, setActiveOrder] = useState<CustomerOrderPublicView | null>(null);
  const [activeOrderToken, setActiveOrderToken] = useState<string | null>(null);
  const [showReceipt, setShowReceipt] = useState(false);

  // Restore active customer order for this outlet from sessionStorage
  useEffect(() => {
    const key = `kiq_active_order_${outletId}`;
    try {
      const raw = sessionStorage.getItem(key);
      if (raw) {
        const parsed = JSON.parse(raw) as { order_id: string; order_token: string };
        if (parsed.order_id && parsed.order_token) {
          customerGetOrder(parsed.order_id, parsed.order_token)
            .then((o) => {
              setActiveOrder(o);
              setActiveOrderToken(parsed.order_token);
            })
            .catch(() => {
              sessionStorage.removeItem(key);
            });
        }
      }
    } catch {
      // ignore storage errors
    }
  }, [outletId]);

  // Poll active customer order status every 5s while visible in Customer view;
  // pause on hidden tabs and refresh immediately on return.
  useEffect(() => {
    if (view !== "customer" || !activeOrder || !activeOrderToken) return;
    if (activeOrder.status === "billed" || activeOrder.status === "cancelled") return;
    const pollOrder = () => {
      if (document.hidden) return;
      customerGetOrder(activeOrder.order_id, activeOrderToken)
        .then((o) => setActiveOrder(o))
        .catch(() => undefined);
    };
    const timer = window.setInterval(pollOrder, 5000);
    const onVis = () => {
      if (!document.hidden) pollOrder();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [view, activeOrder, activeOrderToken]);

  const load = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      if (view === "customer") {
        // Customer view calls ONLY the strict public whitelist endpoint!
        const res = await getCustomerMenu(outletId, mode);
        setCustomerData(res);
      } else {
        const res = await getCafeMenu(outletId, mode);
        setManagerData(res);
      }
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setLoading(false);
    }
  }, [outletId, mode, view]);

  useEffect(() => {
    void load();
  }, [load, refreshTick]);

  useEffect(() => {
    function onFsChange() {
      if (!document.fullscreenElement) setIsFullscreenOverlay(false);
    }
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  async function handleCopyMessage(text: string) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      showToast("Customer message copied.");
    } catch {
      showToast("Could not copy automatically — please select and copy the text.", "error");
    }
  }

  async function handleLabelChange(offerId: string, label: CustomerOfferLabel) {
    setUpdatingLabelId(offerId);
    try {
      await updateOfferCustomerLabel(offerId, label);
      showToast(`Offer label updated to "${label}".`);
      const res = await getCafeMenu(outletId, mode);
      setManagerData(res);
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setUpdatingLabelId(null);
    }
  }

  async function handleFullscreen() {
    if (isFullscreenOverlay) {
      if (document.fullscreenElement) {
        await document.exitFullscreen().catch(() => undefined);
      }
      setIsFullscreenOverlay(false);
      return;
    }
    setIsFullscreenOverlay(true);
    if (boardRef.current && boardRef.current.requestFullscreen) {
      try {
        await boardRef.current.requestFullscreen();
      } catch {
        // Overlay fallback stays active
      }
    }
  }

  function handlePrint() {
    window.print();
  }

  function adjustCartQty(dishName: string, delta: number) {
    setCart((prev) => {
      const current = prev[dishName] ?? 0;
      const next = Math.max(0, Math.min(10, current + delta));
      const updated = { ...prev };
      if (next === 0) {
        delete updated[dishName];
      } else {
        updated[dishName] = next;
      }
      // Notify manager live when customer selects/updates a dish
      void customerSelectItem({
        outlet_id: outletId,
        mode,
        session_id: sessionId,
        table_label: tableLabel,
        menu_item_name: dishName,
        action: next > 0 ? "selected" : "removed",
        qty: next,
      }).catch(() => undefined);
      return updated;
    });
  }

  async function handlePlaceOrder() {
    const items = Object.entries(cart)
      .filter(([, q]) => q > 0)
      .map(([menu_item_name, qty]) => ({ menu_item_name, qty }));
    if (items.length === 0) return;
    setPlacingOrder(true);
    try {
      const idempotencyKey =
        typeof crypto !== "undefined" && crypto.randomUUID
          ? crypto.randomUUID()
          : `ord_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
      const placed = await customerPlaceOrder({
        outlet_id: outletId,
        mode,
        table_label: tableLabel,
        customer_name: customerName.trim(),
        idempotency_key: idempotencyKey,
        items,
      });
      setActiveOrder(placed);
      setActiveOrderToken(placed.order_token ?? null);
      if (placed.order_token) {
        try {
          sessionStorage.setItem(
            `kiq_active_order_${outletId}`,
            JSON.stringify({ order_id: placed.order_id, order_token: placed.order_token })
          );
        } catch {
          // ignore
        }
      }
      setCart({});
      setCartOpen(false);
      showToast(`Order ${placed.order_number} placed!`);
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setPlacingOrder(false);
    }
  }

  function startNewOrder() {
    setActiveOrder(null);
    setActiveOrderToken(null);
    setShowReceipt(false);
    try {
      sessionStorage.removeItem(`kiq_active_order_${outletId}`);
    } catch {
      // ignore
    }
  }

  // Price lookup for display-only estimate inside Customer cart drawer (server ALWAYS recomputes on place)
  const customerPriceMap: Record<string, { unit: number; regular: number }> = {};
  if (customerData) {
    for (const c of customerData.categories) {
      for (const d of c.dishes) {
        customerPriceMap[d.menu_item_name] = {
          unit: d.offer ? d.offer.new_price_inr : d.regular_price_inr,
          regular: d.regular_price_inr,
        };
      }
    }
  }
  const cartEntries = Object.entries(cart).filter(([, q]) => q > 0);
  const cartItemCount = cartEntries.reduce((acc, [, q]) => acc + q, 0);
  const cartEstSubtotal = cartEntries.reduce(
    (acc, [name, q]) => acc + (customerPriceMap[name]?.unit ?? 0) * q,
    0
  );
  const cartEstTotalWithGst = cartEstSubtotal * 1.05;

  if (error) {
    return (
      <EmptyState
        tone="danger"
        title="Couldn't load menu"
        description={error}
        action={<Button onClick={() => void load()}>Try again</Button>}
      />
    );
  }

  if (loading) {
    return <div className="py-12 text-center text-sm text-slate-500">Loading menu…</div>;
  }

  const query = search.trim().toLowerCase();
  const visibleManagerCategories = (managerData?.categories ?? [])
    .filter((c) => selectedCat === "all" || c.category === selectedCat)
    .map((c) => ({
      ...c,
      dishes: !query
        ? c.dishes
        : c.dishes.filter((d) => d.menu_item_name.toLowerCase().includes(query)),
    }))
    .filter((c) => c.dishes.length > 0);

  return (
    <div className="space-y-5">
      {/* Controls Bar (hidden on print) */}
      <header className="no-print flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Menu</h1>
          <p className="text-sm text-slate-600 mt-0.5">
            {view === "manager" && managerData
              ? `${managerData.dish_count} dishes across ${managerData.category_count} categories${
                  managerData.approved_offer_count > 0
                    ? ` · ${managerData.approved_offer_count} active offer${managerData.approved_offer_count > 1 ? "s" : ""}`
                    : ""
                }`
              : "Customer-ready menu board — shows only dish names, prices, active specials, and availability."}
          </p>
          {view === "manager" && (
            <p className="text-[11px] font-medium text-amber-800 mt-1" data-testid="menu-data-label">
              Data source: Demo / synthetic menu &amp; forecast with live ledger availability (recipes and costs are assumptions).
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!publicCustomerOnly && (
            <div className="flex items-center gap-1 bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setView("manager")}
                className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                  view === "manager" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                Manager view
              </button>
              <button
                type="button"
                onClick={() => setView("customer")}
                className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                  view === "customer" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                Customer view
              </button>
            </div>
          )}

          {!publicCustomerOnly && canManage && view === "manager" && (
            <Button size="sm" variant="secondary" onClick={() => onNavigate("qr-tables")}>
              Table QR codes
            </Button>
          )}
          {view === "customer" && (
            <>
              <Button size="sm" variant="secondary" onClick={handleFullscreen}>
                Full screen
              </Button>
              <Button size="sm" onClick={handlePrint}>
                Print menu
              </Button>
            </>
          )}
        </div>
      </header>

      {/* MANAGER VIEW */}
      {view === "manager" && managerData && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-1 bg-slate-100 border border-slate-200 rounded-lg p-1 w-fit text-xs">
            <button
              type="button"
              onClick={() => setMgrTab("menu")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                mgrTab === "menu" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              Menu &amp; Offers
            </button>
            <button
              type="button"
              onClick={() => setMgrTab("posters")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                mgrTab === "posters" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              Posters (Today&apos;s Special)
            </button>
            <button
              type="button"
              onClick={() => setMgrTab("calendar")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                mgrTab === "calendar" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              Promotion Calendar
            </button>
          </div>

          {mgrTab === "posters" && (
            <PostersStudio
              outletId={outletId}
              mode={mode}
              activeOffers={managerData.active_offers}
              canManage={canManage}
              initialOfferId={posterOfferId}
              onClearInitialOffer={() => setPosterOfferId(null)}
            />
          )}

          {mgrTab === "calendar" && (
            <PromotionCalendarPanel outletId={outletId} canManage={canManage} />
          )}

          {mgrTab === "menu" && (
            <div className="space-y-4">
          {!managerData.stock_loaded && (
            <EmptyState
              tone="amber"
              title="Stock not loaded yet"
              description="Load demo stock in Stock or Today to see live dish availability (Available / Limited / Unavailable)."
              action={
                <Button size="sm" onClick={() => onNavigate("stock")}>
                  Go to Stock
                </Button>
              }
            />
          )}

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap gap-1.5">
              <Badge tone="success">Available: {managerData.availability_counts.available}</Badge>
              <Badge tone="amber">Limited: {managerData.availability_counts.limited}</Badge>
              <Badge tone="danger">Unavailable: {managerData.availability_counts.unavailable}</Badge>
            </div>
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search dish…"
              className="w-full sm:w-52 bg-white border border-slate-300 rounded-lg px-3 py-1.5 text-xs"
            />
          </div>

          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              onClick={() => setSelectedCat("all")}
              className={`px-3 py-1.5 rounded-full text-xs font-medium border transition cursor-pointer ${
                selectedCat === "all"
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
              }`}
            >
              All ({managerData.dish_count})
            </button>
            {managerData.categories.map((c) => (
              <button
                key={c.category}
                type="button"
                onClick={() => setSelectedCat(c.category)}
                className={`px-3 py-1.5 rounded-full text-xs font-medium border transition cursor-pointer ${
                  selectedCat === c.category
                    ? "bg-slate-900 text-white border-slate-900"
                    : "bg-white text-slate-700 border-slate-200 hover:bg-slate-50"
                }`}
              >
                {c.category} ({c.dishes.length})
              </button>
            ))}
          </div>

          <div className="space-y-5">
            {visibleManagerCategories.map((cat) => (
              <section key={cat.category} className="space-y-2.5">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                  {cat.category}
                </h2>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {cat.dishes.map((dish) => {
                    const offer = dish.active_offer;
                    const availTip =
                      dish.availability.max_servings !== null && dish.availability.limiting_ingredient
                        ? `Can make ~${dish.availability.max_servings} servings from unexpired stock (limited by ${dish.availability.limiting_ingredient}). Uses standard recipe.`
                        : "Load stock data to calculate availability.";

                    return (
                      <article
                        key={dish.menu_item_id}
                        className={`bg-white rounded-xl border p-4 shadow-xs space-y-2.5 ${
                          offer ? "border-emerald-300 ring-1 ring-emerald-500/15" : "border-slate-200"
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <VegDot dietaryType={dish.dietary_type} />
                              <h3 className="text-sm font-semibold text-slate-900">{dish.menu_item_name}</h3>
                              {dish.is_seasonal && <Badge tone="neutral">Seasonal</Badge>}
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5">
                              <AvailabilityBadge status={dish.availability.status} />
                              <InfoTooltip text={availTip} label="Availability details" align="left" />
                              {offer && (
                                <Badge tone="success">
                                  {offer.customer_label} · {Math.round(offer.discount_pct)}% OFF · Valid until{" "}
                                  {formatShortDate(offer.valid_until)}
                                </Badge>
                              )}
                            </div>
                          </div>

                          <div className="text-right shrink-0 tabular-nums">
                            {offer ? (
                              <>
                                <div className="text-xs text-slate-400 line-through">
                                  {formatInr(offer.original_price_inr)}
                                </div>
                                <div className="text-base font-bold text-emerald-700">
                                  {formatInr(offer.new_price_inr)}
                                </div>
                              </>
                            ) : (
                              <div className="text-base font-bold text-slate-900">
                                {formatInr(dish.regular_price_inr)}
                              </div>
                            )}
                          </div>
                        </div>

                        {offer && (
                          <div className="rounded-lg bg-emerald-50/70 border border-emerald-200 p-3 text-xs space-y-2.5">
                            <div className="text-emerald-950 space-y-0.5">
                              <div>
                                <strong>Why:</strong>{" "}
                                {offer.batch_label ? (
                                  <>Batch <span className="font-mono">{offer.batch_label}</span> · </>
                                ) : null}
                                {offer.reason_ingredient} ({formatNum(offer.batch_qty ?? offer.leftover_qty, 1)} {offer.unit}) expires in{" "}
                                <strong>{offer.days_left}d</strong> ({formatNum(offer.leftover_qty, 1)} {offer.unit} leftover)
                              </div>
                              <div className="text-emerald-900/80">
                                Assumed +{offer.assumed_uplift_pct}% sales uplift · clears {offer.leftover_cleared_pct}% · est. net benefit{" "}
                                <strong>{formatInr(offer.estimated_net_benefit_inr)}</strong>
                              </div>
                            </div>

                            {canManage && (
                              <div className="flex flex-wrap items-center gap-2">
                                <label className="flex items-center gap-1.5 text-[11px] font-medium text-emerald-950">
                                  <span>Customer label:</span>
                                  <select
                                    aria-label={`Customer label for ${dish.menu_item_name}`}
                                    value={offer.customer_label}
                                    disabled={updatingLabelId === offer.offer_id}
                                    onChange={(e) =>
                                      void handleLabelChange(offer.offer_id, e.target.value as CustomerOfferLabel)
                                    }
                                    className="bg-white border border-emerald-300 rounded-md px-2 py-1 text-xs font-medium text-slate-900"
                                  >
                                    {CUSTOMER_OFFER_LABELS.map((lbl) => (
                                      <option key={lbl} value={lbl}>
                                        {lbl}
                                      </option>
                                    ))}
                                  </select>
                                </label>
                              </div>
                            )}

                            <div className="rounded bg-white border border-emerald-200 p-2 text-[11px] text-slate-700">
                              {offer.customer_message}
                            </div>
                            <div className="flex flex-wrap gap-2">
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => void handleCopyMessage(offer.customer_message)}
                              >
                                Copy customer message
                              </Button>
                              {canManage && (
                                <Button
                                  size="sm"
                                  onClick={() => {
                                    setPosterOfferId(offer.offer_id);
                                    setMgrTab("posters");
                                  }}
                                >
                                  Create Poster
                                </Button>
                              )}
                            </div>
                          </div>
                        )}

                        {!offer && dish.pending_offer && (
                          <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5 flex items-center justify-between gap-2">
                            <span>
                              Offer waiting approval ({dish.pending_offer.ingredient_name}, {dish.pending_offer.days_left}d left)
                            </span>
                            <button
                              type="button"
                              onClick={() => onNavigate("stock")}
                              className="font-semibold underline underline-offset-2 shrink-0 cursor-pointer"
                            >
                              Review
                            </button>
                          </div>
                        )}
                      </article>
                    );
                  })}
                </div>
              </section>
            ))}
          </div>

          <Collapsible title="Menu data notes" subtitle="Known gaps in the source dataset">
            <ul className="list-disc pl-4 mt-2 space-y-1 text-xs text-slate-600">
              {managerData.data_gaps.map((gap) => (
                <li key={gap}>{gap}</li>
              ))}
            </ul>
          </Collapsible>
            </div>
          )}
        </div>
      )}

      {/* CUSTOMER VIEW (Strict public whitelist — ZERO internal, cost, stock, ingredient, forecast, or expiry data) */}
      {view === "customer" && customerData && (
        <div
          ref={boardRef}
          className={
            isFullscreenOverlay
              ? "fixed inset-0 z-50 bg-white overflow-y-auto p-6 sm:p-10 pb-28"
              : "bg-white rounded-2xl border border-slate-200 shadow-xs p-5 sm:p-8 pb-24"
          }
        >
          {isFullscreenOverlay && (
            <div className="no-print flex justify-end gap-2 mb-4">
              <Button size="sm" variant="secondary" onClick={handlePrint}>
                Print menu
              </Button>
              <Button size="sm" onClick={handleFullscreen}>
                Exit full screen
              </Button>
            </div>
          )}

          <div className="max-w-4xl mx-auto space-y-6">
            <div className="text-center border-b border-slate-200 pb-4 space-y-1">
              <div className="text-xs font-semibold uppercase tracking-[0.2em] text-indigo-700">
                {customerData.outlet_name}
              </div>
              <h2 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900">
                Today&apos;s Menu
              </h2>
              <p className="text-xs text-slate-500">{formatShortDate(customerData.today)}</p>
            </div>

            {/* Table & Optional Name Bar */}
            <div className="no-print flex flex-wrap items-end gap-3 bg-slate-50 border border-slate-200 rounded-xl p-3">
              <label className="text-xs font-medium text-slate-700 space-y-1">
                <span>Table / pickup</span>
                <select
                  aria-label="Select table"
                  value={tableLabel}
                  onChange={(e) => setTableLabel(e.target.value)}
                  className="block bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-900"
                >
                  {TABLE_OPTIONS.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-xs font-medium text-slate-700 space-y-1 flex-1 min-w-[160px]">
                <span>Your name (optional)</span>
                <input
                  value={customerName}
                  onChange={(e) => setCustomerName(e.target.value)}
                  placeholder="e.g. Rohan"
                  maxLength={80}
                  className="block w-full bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs text-slate-900"
                />
              </label>
              <div className="text-[11px] text-slate-500 pb-1">
                {deepLinkActive ? (
                  <span className="inline-flex items-center gap-1.5 font-medium text-indigo-700 mr-2">
                    <Badge tone="info">Preselected: {tableLabel} · {outletId}</Badge>
                  </span>
                ) : null}
                Select dishes to notify the kitchen &amp; place your order.
              </div>
            </div>

            {/* Active Customer Order Tracker */}
            {activeOrder && (
              <section className="no-print rounded-2xl border border-indigo-200 bg-indigo-50/60 p-4 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="text-xs font-semibold uppercase tracking-wider text-indigo-700">
                      Order {activeOrder.order_number} · {activeOrder.table_label}
                    </div>
                    <div className="text-sm font-bold text-slate-900">
                      {activeOrder.status === "cancelled"
                        ? "Order cancelled"
                        : activeOrder.status === "billed"
                          ? `Bill ready — ${activeOrder.billing.invoice_number ?? "Paid"}`
                          : `Status: ${activeOrder.status.charAt(0).toUpperCase() + activeOrder.status.slice(1)}`}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button size="sm" variant="secondary" onClick={() => setShowReceipt(true)}>
                      {activeOrder.status === "billed" ? "View / Print Bill" : "Order summary"}
                    </Button>
                    {(activeOrder.status === "billed" || activeOrder.status === "cancelled") && (
                      <Button size="sm" onClick={startNewOrder}>
                        New order
                      </Button>
                    )}
                  </div>
                </div>

                {activeOrder.status !== "cancelled" && (
                  <div className="grid grid-cols-5 gap-1.5">
                    {ORDER_STEPS.map((st, idx) => {
                      const activeIdx = ORDER_STEPS.findIndex((s) => s.id === activeOrder.status);
                      const done = idx <= activeIdx;
                      return (
                        <div key={st.id} className="space-y-1 text-center">
                          <div className={`h-1.5 rounded-full ${done ? "bg-indigo-600" : "bg-indigo-200"}`} />
                          <div className={`text-[10px] font-medium ${done ? "text-indigo-900" : "text-slate-400"}`}>
                            {st.label}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                <div className="flex flex-wrap justify-between gap-2 text-xs text-slate-700 pt-1 border-t border-indigo-200/70">
                  <span>
                    {activeOrder.items.map((i) => `${i.qty}× ${i.menu_item_name}`).join(", ")}
                  </span>
                  <span className="font-bold tabular-nums">
                    Total {formatInr(activeOrder.billing.grand_total_inr)}
                  </span>
                </div>
              </section>
            )}

            {/* Highlighted Specials Section at the Top */}
            {customerData.specials.length > 0 && (
              <section className="rounded-2xl bg-emerald-50 border border-emerald-200 p-4 sm:p-5 space-y-3 break-inside-avoid">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-bold uppercase tracking-wider text-emerald-900">
                    {customerData.specials.length === 1
                      ? customerData.specials[0].label
                      : "Today's Special"}
                  </h3>
                  <Badge tone="amber">Limited</Badge>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {customerData.specials.map((sp) => {
                    const qty = cart[sp.menu_item_name] ?? 0;
                    const isUnavail = sp.availability_status === "unavailable";
                    return (
                      <div
                        key={sp.menu_item_name}
                        className="bg-white rounded-xl border border-emerald-200 p-3.5 flex items-start justify-between gap-3"
                      >
                        <div className="space-y-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <VegDot dietaryType={sp.dietary_type} />
                            <span className="text-sm font-semibold text-slate-900">
                              {sp.menu_item_name}
                            </span>
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge tone="success">{sp.label}</Badge>
                            <Badge tone="amber">Limited</Badge>
                          </div>
                          <div className="text-[11px] text-slate-500">
                            Valid until {formatShortDate(sp.valid_until)}
                          </div>
                        </div>
                        <div className="text-right shrink-0 space-y-1.5 tabular-nums">
                          <div>
                            <div className="text-xs text-slate-400 line-through">
                              {formatInr(sp.original_price_inr)}
                            </div>
                            <div className="text-base font-bold text-emerald-700">
                              {formatInr(sp.new_price_inr)}
                            </div>
                          </div>
                          <div className="no-print">
                            {qty === 0 ? (
                              <Button
                                size="sm"
                                disabled={isUnavail}
                                onClick={() => adjustCartQty(sp.menu_item_name, 1)}
                              >
                                Add
                              </Button>
                            ) : (
                              <div className="inline-flex items-center border border-indigo-300 rounded-lg bg-indigo-50 text-xs font-semibold">
                                <button
                                  type="button"
                                  aria-label={`Remove one ${sp.menu_item_name}`}
                                  onClick={() => adjustCartQty(sp.menu_item_name, -1)}
                                  className="px-2 py-1 text-indigo-800 hover:bg-indigo-100 rounded-l-lg cursor-pointer"
                                >
                                  −
                                </button>
                                <span className="px-2 text-indigo-950">{qty}</span>
                                <button
                                  type="button"
                                  aria-label={`Add one more ${sp.menu_item_name}`}
                                  onClick={() => adjustCartQty(sp.menu_item_name, 1)}
                                  className="px-2 py-1 text-indigo-800 hover:bg-indigo-100 rounded-r-lg cursor-pointer"
                                >
                                  +
                                </button>
                              </div>
                            )}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-x-10 gap-y-7">
              {customerData.categories.map((cat) => (
                <section key={cat.category} className="space-y-2.5 break-inside-avoid">
                  <h3 className="text-sm font-bold uppercase tracking-wider text-slate-900 border-b border-slate-200 pb-1">
                    {cat.category}
                  </h3>
                  <ul className="divide-y divide-slate-100">
                    {cat.dishes.map((dish) => {
                      const offer = dish.offer;
                      const isUnavailable = dish.availability_status === "unavailable";
                      const qty = cart[dish.menu_item_name] ?? 0;
                      return (
                        <li
                          key={dish.menu_item_name}
                          className={`py-2.5 flex items-start justify-between gap-3 ${
                            isUnavailable ? "opacity-55" : ""
                          }`}
                        >
                          <div className="min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <VegDot dietaryType={dish.dietary_type} />
                              <span className="text-sm font-medium text-slate-900">
                                {dish.menu_item_name}
                              </span>
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5">
                              {offer && (
                                <>
                                  <Badge tone="success">{offer.label}</Badge>
                                  <Badge tone="amber">Limited</Badge>
                                  <span className="text-[11px] text-slate-500">
                                    Valid until {formatShortDate(offer.valid_until)}
                                  </span>
                                </>
                              )}
                              {!offer && dish.availability_status !== "unknown" && (
                                <AvailabilityBadge status={dish.availability_status} />
                              )}
                              {offer && dish.availability_status === "unavailable" && (
                                <AvailabilityBadge status={dish.availability_status} />
                              )}
                            </div>
                          </div>

                          <div className="text-right shrink-0 space-y-1.5 tabular-nums">
                            {offer ? (
                              <div>
                                <div className="text-xs text-slate-400 line-through">
                                  {formatInr(offer.original_price_inr)}
                                </div>
                                <div className="text-sm font-bold text-emerald-700">
                                  {formatInr(offer.new_price_inr)}
                                </div>
                              </div>
                            ) : (
                              <div className="text-sm font-semibold text-slate-900">
                                {formatInr(dish.regular_price_inr)}
                              </div>
                            )}

                            <div className="no-print">
                              {qty === 0 ? (
                                <button
                                  type="button"
                                  disabled={isUnavailable}
                                  onClick={() => adjustCartQty(dish.menu_item_name, 1)}
                                  className={`px-2.5 py-1 rounded-lg text-xs font-semibold border transition ${
                                    isUnavailable
                                      ? "border-slate-200 text-slate-400 cursor-not-allowed"
                                      : "border-indigo-300 text-indigo-700 bg-white hover:bg-indigo-50 cursor-pointer"
                                  }`}
                                >
                                  {isUnavailable ? "Sold out" : "Add"}
                                </button>
                              ) : (
                                <div className="inline-flex items-center border border-indigo-300 rounded-lg bg-indigo-50 text-xs font-semibold">
                                  <button
                                    type="button"
                                    aria-label={`Remove one ${dish.menu_item_name}`}
                                    onClick={() => adjustCartQty(dish.menu_item_name, -1)}
                                    className="px-2 py-0.5 text-indigo-800 hover:bg-indigo-100 rounded-l-lg cursor-pointer"
                                  >
                                    −
                                  </button>
                                  <span className="px-2 text-indigo-950">{qty}</span>
                                  <button
                                    type="button"
                                    aria-label={`Add one more ${dish.menu_item_name}`}
                                    onClick={() => adjustCartQty(dish.menu_item_name, 1)}
                                    className="px-2 py-0.5 text-indigo-800 hover:bg-indigo-100 rounded-r-lg cursor-pointer"
                                  >
                                    +
                                  </button>
                                </div>
                              )}
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </section>
              ))}
            </div>
          </div>

          {/* Sticky Bottom Cart Bar */}
          {cartItemCount > 0 && (
            <div className="no-print fixed bottom-16 lg:bottom-4 left-1/2 -translate-x-1/2 z-40 w-[calc(100%-2rem)] max-w-2xl bg-slate-900 text-white rounded-2xl shadow-xl px-4 py-3 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="text-xs text-slate-300">
                  {tableLabel} · {cartItemCount} {cartItemCount === 1 ? "item" : "items"} selected
                </div>
                <div className="text-sm font-bold tabular-nums">
                  Est. {formatInr(cartEstTotalWithGst)}{" "}
                  <span className="text-[11px] font-normal text-slate-400">incl. 5% GST</span>
                </div>
              </div>
              <Button size="sm" onClick={() => setCartOpen(true)}>
                Review &amp; place order
              </Button>
            </div>
          )}

          {/* Order Review Drawer */}
          {cartOpen && (
            <div
              className="no-print fixed inset-0 z-50 bg-slate-900/50 flex items-end sm:items-center justify-center p-0 sm:p-4"
              onClick={() => setCartOpen(false)}
            >
              <div
                className="w-full sm:max-w-md bg-white rounded-t-2xl sm:rounded-2xl p-5 shadow-2xl space-y-4 max-h-[85vh] overflow-y-auto"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-center justify-between border-b border-slate-200 pb-3">
                  <div>
                    <h3 className="text-base font-bold text-slate-900">Your Order</h3>
                    <p className="text-xs text-slate-500">
                      {customerData.outlet_name} · {tableLabel}
                      {customerName.trim() ? ` · ${customerName.trim()}` : ""}
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-label="Close order review"
                    onClick={() => setCartOpen(false)}
                    className="w-8 h-8 rounded-lg text-slate-500 hover:bg-slate-100 text-lg leading-none cursor-pointer"
                  >
                    ×
                  </button>
                </div>

                <ul className="divide-y divide-slate-100">
                  {cartEntries.map(([name, qty]) => {
                    const pr = customerPriceMap[name]?.unit ?? 0;
                    return (
                      <li key={name} className="py-2.5 flex items-center justify-between gap-2 text-sm">
                        <div className="min-w-0">
                          <div className="font-medium text-slate-900 truncate">{name}</div>
                          <div className="text-xs text-slate-500 tabular-nums">
                            {formatInr(pr)} each
                          </div>
                        </div>
                        <div className="flex items-center gap-3 shrink-0">
                          <div className="inline-flex items-center border border-slate-300 rounded-lg text-xs font-semibold">
                            <button
                              type="button"
                              onClick={() => adjustCartQty(name, -1)}
                              className="px-2 py-1 hover:bg-slate-100 cursor-pointer"
                            >
                              −
                            </button>
                            <span className="px-2 tabular-nums">{qty}</span>
                            <button
                              type="button"
                              onClick={() => adjustCartQty(name, 1)}
                              className="px-2 py-1 hover:bg-slate-100 cursor-pointer"
                            >
                              +
                            </button>
                          </div>
                          <div className="w-20 text-right font-semibold tabular-nums">
                            {formatInr(pr * qty)}
                          </div>
                        </div>
                      </li>
                    );
                  })}
                </ul>

                <div className="bg-slate-50 rounded-xl p-3 space-y-1 text-xs border border-slate-200 tabular-nums">
                  <div className="flex justify-between text-slate-600">
                    <span>Estimated subtotal</span>
                    <span>{formatInr(cartEstSubtotal)}</span>
                  </div>
                  <div className="flex justify-between text-slate-600">
                    <span>GST (2.5% CGST + 2.5% SGST)</span>
                    <span>{formatInr(cartEstSubtotal * 0.05)}</span>
                  </div>
                  <div className="flex justify-between text-sm font-bold text-slate-900 pt-1 border-t border-slate-200">
                    <span>Estimated total</span>
                    <span>{formatInr(cartEstTotalWithGst)}</span>
                  </div>
                  <p className="text-[10px] text-slate-500 pt-1">
                    Final prices and taxes are confirmed by the cafe server when you place the order.
                  </p>
                </div>

                <div className="flex gap-2">
                  <Button variant="secondary" className="flex-1" onClick={() => setCartOpen(false)}>
                    Add more
                  </Button>
                  <Button
                    className="flex-1"
                    disabled={placingOrder || cartEntries.length === 0}
                    onClick={() => void handlePlaceOrder()}
                  >
                    {placingOrder ? "Placing…" : "Place order"}
                  </Button>
                </div>
              </div>
            </div>
          )}

          {/* Customer Bill / Order Summary Modal (printable, zero internal data) */}
          {showReceipt && activeOrder && (
            <div
              className="fixed inset-0 z-50 bg-slate-900/50 flex items-center justify-center p-4"
              onClick={() => setShowReceipt(false)}
            >
              <div
                className="w-full max-w-md bg-white rounded-2xl p-6 shadow-2xl space-y-4 max-h-[90vh] overflow-y-auto"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="text-center border-b border-dashed border-slate-300 pb-3 space-y-0.5">
                  <div className="text-xs font-semibold uppercase tracking-widest text-indigo-700">
                    {activeOrder.outlet_name}
                  </div>
                  <h3 className="text-lg font-bold text-slate-900">
                    {activeOrder.billing.invoice_number
                      ? `Tax Invoice ${activeOrder.billing.invoice_number}`
                      : `Order ${activeOrder.order_number}`}
                  </h3>
                  <div className="text-xs text-slate-500">
                    {activeOrder.table_label}
                    {activeOrder.customer_name ? ` · ${activeOrder.customer_name}` : ""}
                  </div>
                </div>

                <table className="w-full text-xs">
                  <thead className="border-b border-slate-200 text-slate-500">
                    <tr>
                      <th className="py-1 text-left">Item</th>
                      <th className="py-1 text-center">Qty</th>
                      <th className="py-1 text-right">Amount</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {activeOrder.items.map((item) => (
                      <tr key={item.menu_item_name}>
                        <td className="py-1.5">
                          <div className="font-medium text-slate-900">{item.menu_item_name}</div>
                          {item.offer_label && (
                            <div className="text-[10px] text-emerald-700">{item.offer_label}</div>
                          )}
                        </td>
                        <td className="py-1.5 text-center tabular-nums">{item.qty}</td>
                        <td className="py-1.5 text-right tabular-nums">{formatInr(item.line_total_inr)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>

                <div className="border-t border-dashed border-slate-300 pt-2 space-y-1 text-xs tabular-nums">
                  {activeOrder.billing.discount_inr > 0 && (
                    <div className="flex justify-between text-emerald-700">
                      <span>Special savings</span>
                      <span>−{formatInr(activeOrder.billing.discount_inr)}</span>
                    </div>
                  )}
                  <div className="flex justify-between text-slate-700">
                    <span>Subtotal</span>
                    <span>{formatInr(activeOrder.billing.subtotal_inr)}</span>
                  </div>
                  <div className="flex justify-between text-slate-600">
                    <span>CGST ({activeOrder.billing.tax_rate_pct / 2}%)</span>
                    <span>{formatInr(activeOrder.billing.cgst_inr)}</span>
                  </div>
                  <div className="flex justify-between text-slate-600">
                    <span>SGST ({activeOrder.billing.tax_rate_pct / 2}%)</span>
                    <span>{formatInr(activeOrder.billing.sgst_inr)}</span>
                  </div>
                  <div className="flex justify-between text-sm font-bold text-slate-900 pt-1.5 border-t border-slate-200">
                    <span>Grand Total</span>
                    <span>{formatInr(activeOrder.billing.grand_total_inr)}</span>
                  </div>
                </div>

                <div className="text-center text-[11px] text-slate-500 border-t border-slate-100 pt-2 space-y-0.5">
                  <div>
                    Payment:{" "}
                    <strong className="uppercase">
                      {activeOrder.billing.payment_status === "paid"
                        ? `Paid (${activeOrder.billing.payment_method})`
                        : "Unpaid"}
                    </strong>
                  </div>
                  <div>{activeOrder.billing.payment_note}</div>
                </div>

                <div className="no-print flex gap-2">
                  <Button variant="secondary" className="flex-1" onClick={() => setShowReceipt(false)}>
                    Close
                  </Button>
                  <Button className="flex-1" onClick={handlePrint}>
                    Print bill
                  </Button>
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
