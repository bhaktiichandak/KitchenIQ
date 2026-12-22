import { useCallback, useEffect, useRef, useState } from "react";
import {
  CUSTOMER_OFFER_LABELS,
  type CafeMenuResponse,
  type CustomerMenuResponse,
  type CustomerOfferLabel,
  type MenuAvailability,
  type UserRole,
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

export default function MenuPage({
  outletId,
  mode,
  userRole = "manager",
  refreshTick,
  onNavigate,
  publicCustomerOnly = false,
}: {
  outletId: string;
  mode: "synthetic" | "uploaded";
  userRole?: UserRole;
  refreshTick: number;
  onNavigate: (s: Screen) => void;
  publicCustomerOnly?: boolean;
}) {
  const { showToast } = useToast();
  const canManage = !publicCustomerOnly && (userRole === "owner" || userRole === "manager");
  const [view, setView] = useState<"manager" | "customer">(publicCustomerOnly ? "customer" : "manager");
  const [managerData, setManagerData] = useState<CafeMenuResponse | null>(null);
  const [customerData, setCustomerData] = useState<CustomerMenuResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedCat, setSelectedCat] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [updatingLabelId, setUpdatingLabelId] = useState<string | null>(null);
  const [isFullscreenOverlay, setIsFullscreenOverlay] = useState(false);
  const boardRef = useRef<HTMLDivElement>(null);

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
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => void handleCopyMessage(offer.customer_message)}
                            >
                              Copy customer message
                            </Button>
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

      {/* CUSTOMER VIEW (Strict public whitelist — ZERO internal, cost, stock, ingredient, forecast, or expiry data) */}
      {view === "customer" && customerData && (
        <div
          ref={boardRef}
          className={
            isFullscreenOverlay
              ? "fixed inset-0 z-50 bg-white overflow-y-auto p-6 sm:p-10"
              : "bg-white rounded-2xl border border-slate-200 shadow-xs p-5 sm:p-8"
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

          <div className="max-w-4xl mx-auto space-y-7">
            <div className="text-center border-b border-slate-200 pb-4 space-y-1">
              <div className="text-xs font-semibold uppercase tracking-[0.2em] text-indigo-700">
                {customerData.outlet_name}
              </div>
              <h2 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900">
                Today&apos;s Menu
              </h2>
              <p className="text-xs text-slate-500">{formatShortDate(customerData.today)}</p>
            </div>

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
                  {customerData.specials.map((sp) => (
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
                      <div className="text-right shrink-0 tabular-nums">
                        <div className="text-xs text-slate-400 line-through">
                          {formatInr(sp.original_price_inr)}
                        </div>
                        <div className="text-base font-bold text-emerald-700">
                          {formatInr(sp.new_price_inr)}
                        </div>
                      </div>
                    </div>
                  ))}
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

                          <div className="text-right shrink-0 tabular-nums">
                            {offer ? (
                              <>
                                <div className="text-xs text-slate-400 line-through">
                                  {formatInr(offer.original_price_inr)}
                                </div>
                                <div className="text-sm font-bold text-emerald-700">
                                  {formatInr(offer.new_price_inr)}
                                </div>
                              </>
                            ) : (
                              <div className="text-sm font-semibold text-slate-900">
                                {formatInr(dish.regular_price_inr)}
                              </div>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </section>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
