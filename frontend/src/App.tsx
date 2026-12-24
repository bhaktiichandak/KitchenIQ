import { useCallback, useEffect, useRef, useState } from "react";
import {
  type AuthUser,
  type DatasetName,
  type ManagerNotification,
  getAuthMe,
  getCafeActions,
  getCafeLive,
  getCafeNotifications,
  getExpiryOffers,
  getLedger,
  logoutUser,
  markCafeNotificationsRead,
  setUnauthorizedHandler,
} from "./api";
import { Badge } from "./components/ui/Badge";
import { Button } from "./components/ui/Button";
import { InfoTooltip } from "./components/ui/InfoTooltip";
import { ToastProvider, useToast } from "./components/ui/Toast";
import { DATASET_LABELS, OUTLET_NAMES, TOOLTIPS, formatShortDate } from "./lib/labels";
import LoginPage from "./pages/LoginPage";
import TodayPage from "./pages/TodayPage";
import OrdersPage from "./pages/OrdersPage";
import StockPage from "./pages/StockPage";
import MenuPage from "./pages/MenuPage";
import QrTablesPage from "./pages/QrTablesPage";
import CustomerOrdersPage from "./pages/CustomerOrdersPage";
import AssistantPage from "./pages/AssistantPage";
import OverviewPage from "./pages/OverviewPage";
import RiskPage from "./pages/RiskPage";
import EscalationsPage from "./pages/EscalationsPage";
import RecommendationsPage from "./pages/RecommendationsPage";
import ModelAccuracyPage from "./pages/ModelAccuracyPage";
import InsightsPage from "./pages/InsightsPage";
import TownDashboardPage from "./pages/TownDashboardPage";
import TransfersPage from "./pages/TransfersPage";

export type Screen =
  | "town"
  | "today"
  | "live-orders"
  | "orders"
  | "stock"
  | "transfers"
  | "menu"
  | "qr-tables"
  | "ask"
  | "insights"
  | "replay-overview"
  | "replay-risk"
  | "replay-escalations"
  | "replay-approvals"
  | "model-accuracy";

const VALID_OUTLETS = new Set(["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"]);
const KNOWN_TABLE_SLUGS: Record<string, string> = {
  "walk-in": "Walk-in",
  "takeaway": "Takeaway",
  ...Object.fromEntries(Array.from({ length: 12 }, (_, i) => [`table-${i + 1}`, `Table ${i + 1}`])),
};

function parsePublicMenuRoute(pathname: string): {
  matched: boolean;
  outletId?: string;
  tableLabel?: string;
  invalidOutlet?: string;
} {
  const clean = pathname.replace(/\/+$/, "");
  const m = clean.match(/^\/menu\/([^/]+)(?:\/([^/]+))?$/i);
  if (!m) return { matched: false };
  const rawOutlet = decodeURIComponent(m[1]).toUpperCase();
  if (!VALID_OUTLETS.has(rawOutlet)) {
    return { matched: true, invalidOutlet: rawOutlet };
  }
  if (!m[2]) {
    return { matched: true, outletId: rawOutlet, tableLabel: "Table 1" };
  }
  const rawSlug = decodeURIComponent(m[2]).trim().toLowerCase();
  const tableLabel =
    KNOWN_TABLE_SLUGS[rawSlug] ??
    rawSlug
      .replace(/[^a-z0-9-]+/g, "-")
      .split("-")
      .filter(Boolean)
      .map((p) => p.charAt(0).toUpperCase() + p.slice(1))
      .join(" ")
      .slice(0, 40) ??
    "Table 1";
  return { matched: true, outletId: rawOutlet, tableLabel: tableLabel || "Table 1" };
}

const PRIMARY_NAV: { id: Screen; label: string; shortLabel: string; icon: string; townRolesOnly?: boolean; hideForStaff?: boolean }[] = [
  { id: "town", label: "Town Dashboard", shortLabel: "Town", icon: "⊞", townRolesOnly: true },
  { id: "today", label: "Today", shortLabel: "Today", icon: "◉" },
  { id: "live-orders", label: "Live Orders", shortLabel: "Live", icon: "🛎" },
  { id: "orders", label: "Orders", shortLabel: "Orders", icon: "▤" },
  { id: "stock", label: "Stock", shortLabel: "Stock", icon: "◫" },
  { id: "transfers", label: "Transfers", shortLabel: "Share", icon: "⇄", hideForStaff: true },
  { id: "menu", label: "Menu", shortLabel: "Menu", icon: "☰" },
  { id: "ask", label: "Ask", shortLabel: "Ask", icon: "?" },
];

const ADVANCED_NAV: { id: Screen; label: string; sub: string; ownerOnly?: boolean }[] = [
  { id: "insights", label: "Waste & Margins", sub: "Waste cost & dish margin" },
  { id: "replay-overview", label: "Dec 2025 Replay", sub: "Rule comparison", ownerOnly: true },
  { id: "replay-risk", label: "Risk Log", sub: "7-day shortage risk" },
  { id: "replay-escalations", label: "Urgent Reviews", sub: "Delayed & escalated" },
  { id: "replay-approvals", label: "Past Approvals", sub: "Replay audit log" },
  { id: "model-accuracy", label: "Model Accuracy", sub: "2026 check vs last week" },
];

function AppShell() {
  const { showToast } = useToast();
  const [deepLink] = useState(() => parsePublicMenuRoute(window.location.pathname));
  const [authLoading, setAuthLoading] = useState(!deepLink.matched);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [publicMenuMode, setPublicMenuMode] = useState(deepLink.matched);

  const [screen, setScreen] = useState<Screen>("today");
  const [outletId, setOutletId] = useState(deepLink.outletId ?? "OUT01");
  const [mode, setMode] = useState<"synthetic" | "uploaded">("synthetic");
  const [dataset, setDataset] = useState<DatasetName>("warmup");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);

  const [isSynthetic, setIsSynthetic] = useState(true);
  const [lastSalesDate, setLastSalesDate] = useState<string | null>(null);
  const [uploadedAvailable, setUploadedAvailable] = useState(false);
  const [ordersBadge, setOrdersBadge] = useState(0);
  const [stockBadge, setStockBadge] = useState(0);
  const [liveOrdersBadge, setLiveOrdersBadge] = useState(0);
  const [notifications, setNotifications] = useState<ManagerNotification[]>([]);
  const [unreadNotifCount, setUnreadNotifCount] = useState(0);
  const [notifOpen, setNotifOpen] = useState(false);
  const lastSeenOrderNotifRef = useRef<number | null>(null);

  const triggerRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  // Wire global 401 redirect back to Login
  useEffect(() => {
    setUnauthorizedHandler(() => {
      setUser(null);
      setScreen("today");
    });
    return () => setUnauthorizedHandler(null);
  }, []);

  // Check active session on boot (skip auth gate entirely for public /menu/... QR deep links)
  useEffect(() => {
    if (deepLink.matched) return;
    let cancelled = false;
    getAuthMe()
      .then((res) => {
        if (!cancelled) {
          setUser(res.user);
          if (res.user.role === "owner" || res.user.role === "network_manager") {
            setScreen("town");
          }
          if (res.user.outlets.length > 0 && !res.user.outlets.includes(outletId)) {
            setOutletId(res.user.outlets[0]);
          }
        }
      })
      .catch(() => {
        if (!cancelled) setUser(null);
      })
      .finally(() => {
        if (!cancelled) setAuthLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    Promise.all([
      getCafeLive(outletId, mode).catch(() => null),
      getCafeActions(outletId, mode).catch(() => null),
      getLedger(outletId).catch(() => null),
      getExpiryOffers(outletId, mode).catch(() => null),
    ]).then(([live, actions, ledger, expiry]) => {
      if (cancelled) return;
      if (live) {
        setIsSynthetic(live.meta.source.is_synthetic);
        setLastSalesDate(live.meta.max_sales_date);
        setUploadedAvailable(live.uploaded_forecast_available);
      }
      const waitingDrafts = (ledger?.email_drafts ?? []).filter((d) => d.status === "draft").length;
      const toOrder = actions?.ledger_initialized ? actions.actions_to_order.length : 0;
      setOrdersBadge(waitingDrafts + toOrder);
      const expiringIdeas = (expiry?.offers ?? []).filter((o) => o.status === "proposed" && o.action_type !== "review").length;
      setStockBadge(expiringIdeas);
    });
    return () => {
      cancelled = true;
    };
  }, [user, outletId, mode, refreshTick]);

  // Poll live customer selection & order notifications every 4s
  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    const poll = () => {
      getCafeNotifications(outletId)
        .then((res) => {
          if (cancelled) return;
          setNotifications(res.notifications);
          setUnreadNotifCount(res.unread_count);
          setLiveOrdersBadge(res.active_orders_count);
          const latestPlaced = res.notifications.find((n) => n.kind === "order_placed" && !n.is_read);
          if (latestPlaced) {
            if (lastSeenOrderNotifRef.current !== null && latestPlaced.notif_id > lastSeenOrderNotifRef.current) {
              showToast(latestPlaced.title, "info");
            }
            lastSeenOrderNotifRef.current = Math.max(
              lastSeenOrderNotifRef.current ?? 0,
              latestPlaced.notif_id
            );
          } else if (lastSeenOrderNotifRef.current === null && res.notifications.length > 0) {
            lastSeenOrderNotifRef.current = res.notifications[0].notif_id;
          }
        })
        .catch(() => undefined);
    };
    poll();
    const timer = window.setInterval(poll, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [user, outletId, refreshTick, showToast]);

  async function handleMarkAllRead() {
    try {
      await markCafeNotificationsRead(outletId);
      setUnreadNotifCount(0);
      setNotifications((prev) => prev.map((n) => ({ ...n, is_read: true })));
    } catch {
      // ignore
    }
  }

  async function handleSignOut() {
    try {
      await logoutUser();
    } catch {
      // clear local state regardless
    }
    setUser(null);
    setPublicMenuMode(false);
    setScreen("today");
    showToast("Signed out.", "info");
  }

  function handleLoggedIn(u: AuthUser) {
    setUser(u);
    setPublicMenuMode(false);
    setScreen(u.role === "owner" || u.role === "network_manager" ? "town" : "today");
    if (u.outlets.length > 0 && !u.outlets.includes(outletId)) {
      setOutletId(u.outlets[0]);
    }
    triggerRefresh();
  }

  if (authLoading) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center text-sm text-slate-500">
        Loading KitchenIQ…
      </div>
    );
  }

  // Public read-only Customer Menu accessible without login (via button OR /menu/:outlet/:table QR deep link)
  if (!user && publicMenuMode) {
    return (
      <div className="min-h-screen bg-slate-50">
        <div className="no-print bg-white border-b border-slate-200 px-4 sm:px-6 py-2.5 flex items-center justify-between gap-2">
          <span className="text-sm font-semibold text-slate-900">KitchenIQ</span>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              if (deepLink.matched) {
                window.history.pushState({}, "", "/");
              }
              setPublicMenuMode(false);
              setAuthLoading(false);
            }}
          >
            ← Back to sign in
          </Button>
        </div>
        <div className="max-w-5xl mx-auto px-4 sm:px-6 py-5">
          {deepLink.invalidOutlet ? (
            <div className="rounded-2xl border border-red-200 bg-red-50 p-6 text-center space-y-2">
              <h1 className="text-lg font-bold text-red-900">Unknown outlet link</h1>
              <p className="text-xs text-red-800">
                Outlet code <code>{deepLink.invalidOutlet}</code> is not valid. Please scan a current table QR code.
              </p>
            </div>
          ) : (
            <MenuPage
              outletId={deepLink.outletId ?? outletId}
              mode={mode}
              refreshTick={refreshTick}
              onNavigate={() => undefined}
              publicCustomerOnly
              initialTableLabel={deepLink.tableLabel}
              deepLinkActive={Boolean(deepLink.matched && deepLink.tableLabel)}
            />
          )}
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <LoginPage
        onLoggedIn={handleLoggedIn}
        onOpenCustomerMenu={() => setPublicMenuMode(true)}
      />
    );
  }

  const isTownRole = user.role === "owner" || user.role === "network_manager";
  const visiblePrimaryNav = PRIMARY_NAV.filter((item) => {
    if (item.townRolesOnly && !isTownRole) return false;
    if (item.hideForStaff && user.role === "staff") return false;
    return true;
  });
  const visibleAdvanced = ADVANCED_NAV.filter((item) => {
    if (user.role === "staff") return false;
    if (item.ownerOnly && user.role !== "owner") return false;
    return true;
  });

  const isAdvanced = visibleAdvanced.some((item) => item.id === screen);
  const showScenarioSwitch = screen === "replay-overview" || screen === "replay-risk";

  function navigate(target: Screen) {
    setScreen(target);
    if (visibleAdvanced.some((a) => a.id === target)) {
      setAdvancedOpen(true);
    }
    setMobileMoreOpen(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  const allowedOutlets = user.outlets;

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Desktop Sidebar */}
      <aside className="no-print hidden lg:flex w-60 shrink-0 bg-slate-900 text-slate-100 flex-col sticky top-0 h-screen">
        <div className="px-5 py-5 border-b border-slate-800">
          <div className="text-lg font-semibold tracking-tight text-white">KitchenIQ</div>
          <div className="text-xs text-slate-400 mt-0.5 capitalize">{user.role} workspace</div>
        </div>

        <nav aria-label="Main navigation" className="flex-1 p-3 space-y-1 overflow-y-auto">
          {visiblePrimaryNav.map((item) => {
            const active = screen === item.id;
            const count =
              item.id === "orders"
                ? ordersBadge
                : item.id === "stock"
                  ? stockBadge
                  : item.id === "live-orders"
                    ? liveOrdersBadge
                    : 0;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={active ? "page" : undefined}
                onClick={() => navigate(item.id)}
                className={`w-full flex items-center justify-between px-3 py-2.5 rounded-lg text-sm font-medium transition-colors cursor-pointer ${
                  active
                    ? "bg-indigo-600 text-white shadow-xs"
                    : "text-slate-300 hover:bg-slate-800 hover:text-white"
                }`}
              >
                <span className="flex items-center gap-2.5">
                  <span aria-hidden="true" className="w-4 text-center text-xs opacity-80">
                    {item.icon}
                  </span>
                  {item.label}
                </span>
                {count > 0 && (
                  <span
                    className={`px-1.5 py-0.5 rounded-full text-[10px] font-semibold tabular-nums ${
                      active ? "bg-white/20 text-white" : "bg-slate-800 text-slate-200"
                    }`}
                  >
                    {count}
                  </span>
                )}
              </button>
            );
          })}

          {visibleAdvanced.length > 0 && (
            <div className="pt-4 mt-4 border-t border-slate-800">
              <button
                type="button"
                aria-expanded={advancedOpen || isAdvanced}
                onClick={() => setAdvancedOpen((v) => !v)}
                className={`w-full flex items-center justify-between px-3 py-2 rounded-lg text-xs font-semibold uppercase tracking-wider transition cursor-pointer ${
                  isAdvanced ? "text-indigo-300" : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/70"
                }`}
              >
                <span>Advanced</span>
                <span
                  aria-hidden="true"
                  className={`transition-transform ${advancedOpen || isAdvanced ? "rotate-90" : ""}`}
                >
                  ▸
                </span>
              </button>

              {(advancedOpen || isAdvanced) && (
                <div className="mt-1 space-y-0.5 pl-1">
                  {visibleAdvanced.map((item) => {
                    const active = screen === item.id;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => navigate(item.id)}
                        className={`w-full text-left px-3 py-2 rounded-lg transition cursor-pointer ${
                          active
                            ? "bg-slate-800 text-white"
                            : "text-slate-400 hover:bg-slate-800/60 hover:text-slate-200"
                        }`}
                      >
                        <div className="text-xs font-medium">{item.label}</div>
                        <div className="text-[10px] text-slate-500">{item.sub}</div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </nav>

        <div className="p-4 border-t border-slate-800 text-[11px] text-slate-400 space-y-1">
          <div>Data through: <span className="text-slate-200">{formatShortDate(lastSalesDate)}</span></div>
          <div>Runs locally · No real orders</div>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Compact Sticky Header */}
        <header className="no-print sticky top-0 z-30 bg-white/95 backdrop-blur border-b border-slate-200 px-4 sm:px-6 py-2.5 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="lg:hidden font-semibold text-sm text-slate-900 shrink-0">KitchenIQ</span>
            {!isAdvanced && screen !== "town" && (
              <select
                aria-label="Select cafe outlet"
                value={outletId}
                onChange={(e) => setOutletId(e.target.value)}
                className="bg-slate-50 border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-800 max-w-[150px] sm:max-w-none truncate focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
              >
                {allowedOutlets.map((id) => (
                  <option key={id} value={id}>
                    {OUTLET_NAMES[id] ?? id}
                  </option>
                ))}
              </select>
            )}
            {isAdvanced && (
              <div className="flex items-center gap-2 min-w-0">
                <span className="text-xs font-semibold text-slate-500 hidden sm:inline">Advanced ·</span>
                <span className="text-xs font-semibold text-slate-800 truncate">
                  {visibleAdvanced.find((a) => a.id === screen)?.label}
                </span>
              </div>
            )}
            {uploadedAvailable && !isAdvanced && (
              <div className="hidden sm:flex bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-[11px]">
                {(["synthetic", "uploaded"] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setMode(m)}
                    className={`px-2 py-0.5 rounded-md font-medium cursor-pointer transition ${
                      mode === m ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
                    }`}
                  >
                    {m === "synthetic" ? "Demo" : "Uploaded"}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {showScenarioSwitch && (
              <div className="hidden sm:flex items-center gap-1 bg-slate-100 border border-slate-200 rounded-lg p-0.5">
                {(["warmup", "stress"] as DatasetName[]).map((ds) => (
                  <button
                    key={ds}
                    type="button"
                    onClick={() => setDataset(ds)}
                    className={`px-2.5 py-1 rounded-md text-xs font-medium cursor-pointer transition ${
                      dataset === ds ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-white/70"
                    }`}
                  >
                    {DATASET_LABELS[ds]}
                  </button>
                ))}
              </div>
            )}

            {/* Live Manager Notifications Bell */}
            <div className="relative">
              <button
                type="button"
                aria-label={`Notifications (${unreadNotifCount} unread)`}
                onClick={() => setNotifOpen((v) => !v)}
                className="relative inline-flex items-center justify-center w-8 h-8 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 cursor-pointer"
              >
                <span aria-hidden="true" className="text-sm leading-none">
                  🔔
                </span>
                {unreadNotifCount > 0 && (
                  <span className="absolute -top-1 -right-1 min-w-[16px] h-4 px-1 rounded-full bg-red-600 text-white text-[9px] font-bold flex items-center justify-center tabular-nums">
                    {unreadNotifCount > 99 ? "99+" : unreadNotifCount}
                  </span>
                )}
              </button>

              {notifOpen && (
                <div className="absolute right-0 mt-2 w-80 max-w-[90vw] bg-white border border-slate-200 rounded-2xl shadow-xl z-50 overflow-hidden">
                  <div className="px-3.5 py-2.5 border-b border-slate-100 flex items-center justify-between gap-2">
                    <span className="text-xs font-bold text-slate-900">
                      Notifications {unreadNotifCount > 0 ? `(${unreadNotifCount})` : ""}
                    </span>
                    <div className="flex items-center gap-2">
                      {unreadNotifCount > 0 && (
                        <button
                          type="button"
                          onClick={() => void handleMarkAllRead()}
                          className="text-[11px] font-semibold text-indigo-700 hover:underline cursor-pointer"
                        >
                          Mark all read
                        </button>
                      )}
                      <button
                        type="button"
                        aria-label="Close notifications"
                        onClick={() => setNotifOpen(false)}
                        className="text-slate-400 hover:text-slate-700 text-sm leading-none cursor-pointer"
                      >
                        ×
                      </button>
                    </div>
                  </div>
                  <div className="max-h-72 overflow-y-auto divide-y divide-slate-100">
                    {notifications.length === 0 ? (
                      <div className="p-4 text-center text-xs text-slate-500">
                        No customer selections or orders yet.
                      </div>
                    ) : (
                      notifications.map((n) => (
                        <button
                          key={n.notif_id}
                          type="button"
                          onClick={() => {
                            setNotifOpen(false);
                            void markCafeNotificationsRead(outletId, n.notif_id).catch(() => undefined);
                            setNotifications((prev) =>
                              prev.map((x) => (x.notif_id === n.notif_id ? { ...x, is_read: true } : x))
                            );
                            setUnreadNotifCount((c) => (n.is_read ? c : Math.max(0, c - 1)));
                            navigate("live-orders");
                          }}
                          className={`w-full text-left px-3.5 py-2.5 hover:bg-slate-50 transition-colors cursor-pointer ${
                            n.is_read ? "opacity-70" : "bg-indigo-50/40"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-slate-900 truncate">
                              {n.title}
                            </span>
                            {!n.is_read && (
                              <span className="w-2 h-2 rounded-full bg-indigo-600 shrink-0" />
                            )}
                          </div>
                          <div className="text-[11px] text-slate-600 mt-0.5">{n.message}</div>
                        </button>
                      ))
                    )}
                  </div>
                  <div className="px-3.5 py-2 border-t border-slate-100 bg-slate-50 text-center">
                    <button
                      type="button"
                      onClick={() => {
                        setNotifOpen(false);
                        navigate("live-orders");
                      }}
                      className="text-xs font-semibold text-indigo-700 hover:underline cursor-pointer"
                    >
                      Open Live Orders →
                    </button>
                  </div>
                </div>
              )}
            </div>

            <Badge tone={isSynthetic ? "amber" : "success"}>
              <span className="hidden sm:inline">{isSynthetic ? "Demo data" : "Uploaded data"}</span>
              <span className="sm:hidden">{isSynthetic ? "Demo" : "Live"}</span>
              <InfoTooltip text={TOOLTIPS.demoBadge} label="About demo data" align="right" />
            </Badge>

            <span className="hidden md:inline-flex items-center gap-1.5 text-xs text-slate-600 pl-1 border-l border-slate-200">
              <span className="font-medium text-slate-900">{user.display_name}</span>
              <Badge tone="neutral">{user.role}</Badge>
            </span>

            <Button size="sm" variant="ghost" onClick={() => void handleSignOut()}>
              Sign out
            </Button>
          </div>
        </header>

        {/* Page Content */}
        <main className="flex-1 w-full max-w-5xl mx-auto px-4 sm:px-6 py-5 pb-24 lg:pb-8">
          {screen === "town" && isTownRole && (
            <TownDashboardPage
              mode={mode}
              userRole={user.role}
              refreshTick={refreshTick}
              onOpenOutletScreen={(oid, target) => {
                setOutletId(oid);
                navigate(target);
              }}
              onDataChanged={triggerRefresh}
            />
          )}
          {screen === "today" && (
            <TodayPage
              outletId={outletId}
              mode={mode}
              userRole={user.role}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
              onModeChange={setMode}
              onNavigate={navigate}
            />
          )}
          {screen === "live-orders" && (
            <CustomerOrdersPage
              outletId={outletId}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
            />
          )}
          {screen === "orders" && (
            <OrdersPage
              outletId={outletId}
              mode={mode}
              userRole={user.role}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
              onNavigate={navigate}
            />
          )}
          {screen === "stock" && (
            <StockPage
              outletId={outletId}
              mode={mode}
              userRole={user.role}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
              onModeChange={setMode}
            />
          )}
          {screen === "transfers" && user.role !== "staff" && (
            <TransfersPage
              outletId={outletId}
              userRole={user.role}
              userOutlets={user.outlets}
              mode={mode}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
            />
          )}
          {screen === "menu" && (
            <MenuPage
              outletId={outletId}
              mode={mode}
              userRole={user.role}
              refreshTick={refreshTick}
              onNavigate={navigate}
            />
          )}
          {screen === "qr-tables" && user.role !== "staff" && (
            <QrTablesPage outletId={outletId} onBack={() => navigate("menu")} />
          )}
          {screen === "ask" && (
            <AssistantPage outletId={outletId} mode={mode} onNavigate={navigate} />
          )}
          {screen === "insights" && user.role !== "staff" && (
            <InsightsPage outletId={outletId} mode={mode} />
          )}
          {screen === "replay-overview" && user.role === "owner" && (
            <OverviewPage dataset={dataset} onDatasetChange={setDataset} />
          )}
          {screen === "replay-risk" && user.role !== "staff" && (
            <RiskPage dataset={dataset} onDatasetChange={setDataset} />
          )}
          {screen === "replay-escalations" && user.role !== "staff" && <EscalationsPage />}
          {screen === "replay-approvals" && user.role !== "staff" && (
            <RecommendationsPage userRole={user.role} />
          )}
          {screen === "model-accuracy" && user.role !== "staff" && (
            <ModelAccuracyPage outletId={outletId} mode={mode} />
          )}
        </main>
      </div>

      {/* Mobile Bottom Navigation */}
      <nav
        aria-label="Mobile navigation"
        className="no-print lg:hidden fixed bottom-0 left-0 right-0 z-40 bg-white border-t border-slate-200 flex justify-around shadow-md"
      >
        {PRIMARY_NAV.map((item) => {
          const active = screen === item.id;
          const count =
            item.id === "orders"
              ? ordersBadge
              : item.id === "stock"
                ? stockBadge
                : item.id === "live-orders"
                  ? liveOrdersBadge
                  : 0;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => navigate(item.id)}
              className={`relative flex-1 flex flex-col items-center justify-center py-2 min-h-[56px] text-[10px] font-medium cursor-pointer transition-colors ${
                active ? "text-indigo-700" : "text-slate-500"
              }`}
            >
              <span aria-hidden="true" className="text-base leading-none mb-1">
                {item.icon}
              </span>
              <span>{item.shortLabel}</span>
              {count > 0 && (
                <span className="absolute top-1.5 right-3 min-w-[16px] h-4 px-1 rounded-full bg-indigo-600 text-white text-[9px] font-bold flex items-center justify-center tabular-nums">
                  {count}
                </span>
              )}
            </button>
          );
        })}
        {visibleAdvanced.length > 0 && (
          <button
            type="button"
            onClick={() => setMobileMoreOpen(true)}
            className={`flex-1 flex flex-col items-center justify-center py-2 min-h-[56px] text-[10px] font-medium cursor-pointer transition-colors ${
              isAdvanced ? "text-indigo-700" : "text-slate-500"
            }`}
          >
            <span aria-hidden="true" className="text-base leading-none mb-1">
              ⋯
            </span>
            <span>More</span>
          </button>
        )}
      </nav>

      {/* Mobile Advanced Slide-up Sheet */}
      {mobileMoreOpen && visibleAdvanced.length > 0 && (
        <div
          className="lg:hidden fixed inset-0 z-50 bg-slate-900/50 flex items-end"
          onClick={() => setMobileMoreOpen(false)}
        >
          <div
            className="w-full bg-white rounded-t-2xl p-4 pb-6 space-y-2 shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between pb-2 border-b border-slate-100">
              <div className="text-sm font-semibold text-slate-900">Advanced</div>
              <button
                type="button"
                aria-label="Close menu"
                onClick={() => setMobileMoreOpen(false)}
                className="w-8 h-8 rounded-lg text-slate-500 hover:bg-slate-100 text-lg leading-none cursor-pointer"
              >
                ×
              </button>
            </div>
            <div className="space-y-1">
              {visibleAdvanced.map((item) => {
                const active = screen === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => navigate(item.id)}
                    className={`w-full text-left px-3 py-2.5 rounded-lg flex items-center justify-between cursor-pointer ${
                      active ? "bg-indigo-50 text-indigo-900" : "hover:bg-slate-50 text-slate-800"
                    }`}
                  >
                    <div>
                      <div className="text-sm font-medium">{item.label}</div>
                      <div className="text-xs text-slate-500">{item.sub}</div>
                    </div>
                    <span className="text-slate-400">›</span>
                  </button>
                );
              })}
            </div>
            <div className="pt-2 border-t border-slate-100 text-[11px] text-slate-500">
              Signed in as {user.display_name} ({user.role}) · Data through {formatShortDate(lastSalesDate)}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default function App() {
  return (
    <ToastProvider>
      <AppShell />
    </ToastProvider>
  );
}
