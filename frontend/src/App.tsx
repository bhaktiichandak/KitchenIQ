import { useCallback, useEffect, useState } from "react";
import {
  type DatasetName,
  getCafeActions,
  getCafeLive,
  getExpiryOffers,
  getLedger,
} from "./api";
import { Badge } from "./components/ui/Badge";
import { InfoTooltip } from "./components/ui/InfoTooltip";
import { ToastProvider } from "./components/ui/Toast";
import { DATASET_LABELS, OUTLET_NAMES, TOOLTIPS, formatShortDate } from "./lib/labels";
import TodayPage from "./pages/TodayPage";
import OrdersPage from "./pages/OrdersPage";
import StockPage from "./pages/StockPage";
import MenuPage from "./pages/MenuPage";
import AssistantPage from "./pages/AssistantPage";
import OverviewPage from "./pages/OverviewPage";
import RiskPage from "./pages/RiskPage";
import EscalationsPage from "./pages/EscalationsPage";
import RecommendationsPage from "./pages/RecommendationsPage";
import ModelAccuracyPage from "./pages/ModelAccuracyPage";

export type Screen =
  | "today"
  | "orders"
  | "stock"
  | "menu"
  | "ask"
  | "replay-overview"
  | "replay-risk"
  | "replay-escalations"
  | "replay-approvals"
  | "model-accuracy";

const PRIMARY_NAV: { id: Screen; label: string; shortLabel: string; icon: string }[] = [
  { id: "today", label: "Today", shortLabel: "Today", icon: "◉" },
  { id: "orders", label: "Orders", shortLabel: "Orders", icon: "▤" },
  { id: "stock", label: "Stock", shortLabel: "Stock", icon: "◫" },
  { id: "menu", label: "Menu", shortLabel: "Menu", icon: "☰" },
  { id: "ask", label: "Ask", shortLabel: "Ask", icon: "?" },
];

const ADVANCED_NAV: { id: Screen; label: string; sub: string }[] = [
  { id: "replay-overview", label: "Dec 2025 Replay", sub: "Rule comparison" },
  { id: "replay-risk", label: "Risk Log", sub: "7-day shortage risk" },
  { id: "replay-escalations", label: "Urgent Reviews", sub: "Delayed & escalated" },
  { id: "replay-approvals", label: "Past Approvals", sub: "Replay audit log" },
  { id: "model-accuracy", label: "Model Accuracy", sub: "2026 check vs last week" },
];

function AppShell() {
  const [screen, setScreen] = useState<Screen>("today");
  const [outletId, setOutletId] = useState("OUT01");
  const [mode, setMode] = useState<"synthetic" | "uploaded">("synthetic");
  const [dataset, setDataset] = useState<DatasetName>("warmup");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);

  // Header metadata + nav badge counts
  const [isSynthetic, setIsSynthetic] = useState(true);
  const [lastSalesDate, setLastSalesDate] = useState<string | null>(null);
  const [uploadedAvailable, setUploadedAvailable] = useState(false);
  const [ordersBadge, setOrdersBadge] = useState(0);
  const [stockBadge, setStockBadge] = useState(0);

  const isAdvanced = ADVANCED_NAV.some((item) => item.id === screen);
  const showScenarioSwitch = screen === "replay-overview" || screen === "replay-risk";

  const triggerRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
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
  }, [outletId, mode, refreshTick]);

  function navigate(target: Screen) {
    setScreen(target);
    if (ADVANCED_NAV.some((a) => a.id === target)) {
      setAdvancedOpen(true);
    }
    setMobileMoreOpen(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Desktop Sidebar */}
      <aside className="no-print hidden lg:flex w-60 shrink-0 bg-slate-900 text-slate-100 flex-col sticky top-0 h-screen">
        <div className="px-5 py-5 border-b border-slate-800">
          <div className="text-lg font-semibold tracking-tight text-white">KitchenIQ</div>
          <div className="text-xs text-slate-400 mt-0.5">Cafe Manager</div>
        </div>

        <nav aria-label="Main navigation" className="flex-1 p-3 space-y-1 overflow-y-auto">
          {PRIMARY_NAV.map((item) => {
            const active = screen === item.id;
            const count = item.id === "orders" ? ordersBadge : item.id === "stock" ? stockBadge : 0;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => navigate(item.id)}
                className={`w-full flex items-center justify-between px-3 py-2.5 rounded-lg text-sm font-medium transition cursor-pointer ${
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
                {ADVANCED_NAV.map((item) => {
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
            {!isAdvanced && (
              <select
                aria-label="Select cafe outlet"
                value={outletId}
                onChange={(e) => setOutletId(e.target.value)}
                className="bg-slate-50 border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-800 max-w-[170px] sm:max-w-none truncate focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
              >
                {["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"].map((id) => (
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
                  {ADVANCED_NAV.find((a) => a.id === screen)?.label}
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

            <Badge tone={isSynthetic ? "amber" : "success"}>
              <span>{isSynthetic ? "Demo data" : "Uploaded data"}</span>
              <InfoTooltip text={TOOLTIPS.demoBadge} label="About demo data" align="right" />
            </Badge>
          </div>
        </header>

        {/* Page Content */}
        <main className="flex-1 w-full max-w-5xl mx-auto px-4 sm:px-6 py-5 pb-24 lg:pb-8">
          {screen === "today" && (
            <TodayPage
              outletId={outletId}
              mode={mode}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
              onModeChange={setMode}
              onNavigate={navigate}
            />
          )}
          {screen === "orders" && (
            <OrdersPage
              outletId={outletId}
              mode={mode}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
              onNavigate={navigate}
            />
          )}
          {screen === "stock" && (
            <StockPage
              outletId={outletId}
              mode={mode}
              refreshTick={refreshTick}
              onDataChanged={triggerRefresh}
              onModeChange={setMode}
            />
          )}
          {screen === "menu" && (
            <MenuPage
              outletId={outletId}
              mode={mode}
              refreshTick={refreshTick}
              onNavigate={navigate}
            />
          )}
          {screen === "ask" && (
            <AssistantPage outletId={outletId} mode={mode} />
          )}
          {screen === "replay-overview" && (
            <OverviewPage dataset={dataset} onDatasetChange={setDataset} />
          )}
          {screen === "replay-risk" && (
            <RiskPage dataset={dataset} onDatasetChange={setDataset} />
          )}
          {screen === "replay-escalations" && <EscalationsPage />}
          {screen === "replay-approvals" && <RecommendationsPage />}
          {screen === "model-accuracy" && <ModelAccuracyPage outletId={outletId} mode={mode} />}
        </main>
      </div>

      {/* Mobile Bottom Navigation */}
      <nav
        aria-label="Mobile navigation"
        className="no-print lg:hidden fixed bottom-0 left-0 right-0 z-40 bg-white border-t border-slate-200 grid grid-cols-6 shadow-md"
      >
        {PRIMARY_NAV.map((item) => {
          const active = screen === item.id;
          const count = item.id === "orders" ? ordersBadge : item.id === "stock" ? stockBadge : 0;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => navigate(item.id)}
              className={`relative flex flex-col items-center justify-center py-2 min-h-[56px] text-[11px] font-medium cursor-pointer transition ${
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
        <button
          type="button"
          onClick={() => setMobileMoreOpen(true)}
          className={`flex flex-col items-center justify-center py-2 min-h-[56px] text-[11px] font-medium cursor-pointer transition ${
            isAdvanced ? "text-indigo-700" : "text-slate-500"
          }`}
        >
          <span aria-hidden="true" className="text-base leading-none mb-1">
            ⋯
          </span>
          <span>More</span>
        </button>
      </nav>

      {/* Mobile Advanced Slide-up Sheet */}
      {mobileMoreOpen && (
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
              {ADVANCED_NAV.map((item) => {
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
              Data through {formatShortDate(lastSalesDate)} · Local preview · No real orders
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
