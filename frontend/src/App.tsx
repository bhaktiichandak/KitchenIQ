import { useState } from "react";
import type { DatasetName } from "./api";
import CafeHomePage from "./pages/CafeHomePage";
import LedgerPage from "./pages/LedgerPage";
import OverviewPage from "./pages/OverviewPage";
import RiskPage from "./pages/RiskPage";
import EscalationsPage from "./pages/EscalationsPage";
import RecommendationsPage from "./pages/RecommendationsPage";
import AssistantPage from "./pages/AssistantPage";

type Screen = "home" | "ledger" | "overview" | "risk" | "escalations" | "recommendations" | "assistant";

const NAV_ITEMS: { id: Screen; label: string; sub: string }[] = [
  { id: "home", label: "Cafe Home (Today)", sub: "Today + 7 days forecast" },
  { id: "ledger", label: "Stock Ledger & Emails", sub: "FEFO batches • dry-run POs" },
  { id: "overview", label: "Overview (Replay)", sub: "Dec 2025 v3_fixed policies" },
  { id: "risk", label: "Stock-Out Risk", sub: "Unmitigated 7-day MC" },
  { id: "escalations", label: "Escalations", sub: "warmup only • a/b/OTHER" },
  { id: "recommendations", label: "Recommendations", sub: "warmup only • approval" },
  { id: "assistant", label: "Manager Q&A & Policy", sub: "Plates • TreeSHAP • no LLM" },
];

export default function App() {
  const [screen, setScreen] = useState<Screen>("home");
  const [dataset, setDataset] = useState<DatasetName>("warmup");

  const showDatasetSwitch = screen === "overview" || screen === "risk";
  const isWarmupOnly = screen === "escalations" || screen === "recommendations";

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      <aside className="w-64 shrink-0 bg-slate-900 text-slate-100 flex flex-col">
        <div className="px-5 py-5 border-b border-slate-800">
          <div className="text-lg font-semibold tracking-tight">KitchenIQ</div>
          <div className="text-xs text-slate-400 mt-0.5">v3 / v3_fixed Decision Support</div>
        </div>
        <nav className="flex-1 p-3 space-y-1">
          {NAV_ITEMS.map((item) => {
            const active = screen === item.id;
            return (
              <button
                key={item.id}
                onClick={() => setScreen(item.id)}
                className={`w-full text-left px-3 py-2.5 rounded-lg transition cursor-pointer ${
                  active
                    ? "bg-indigo-600 text-white shadow-sm"
                    : "text-slate-300 hover:bg-slate-800 hover:text-white"
                }`}
              >
                <div className="text-sm font-medium">{item.label}</div>
                <div className={`text-[11px] ${active ? "text-indigo-100" : "text-slate-400"}`}>
                  {item.sub}
                </div>
              </button>
            );
          })}
        </nav>
        <div className="p-4 border-t border-slate-800 text-[11px] text-slate-400 space-y-1">
          <div>Localhost only • 127.0.0.1</div>
          <div>Default policy: <span className="text-slate-200 font-medium">baseline_sS</span></div>
          <div>No real orders executed</div>
        </div>
      </aside>

      <div className="flex-1 flex flex-col min-w-0">
        <div className="bg-amber-50 border-b border-amber-200 px-6 py-2.5 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2">
          <div>
            <span className="font-semibold">SYNTHETIC POC • HISTORICAL BACKTEST (Dec 1–28, 2025; Dec 29–31 excluded):</span>{" "}
            Not live inventory or live predictions. Forecasts use realized weather (optimistic). Recipes are standardized assumptions. No real orders are executed.
          </div>
          {showDatasetSwitch ? (
            <div className="flex items-center gap-1.5 bg-white border border-amber-300 rounded-md p-0.5">
              {(["warmup", "stress"] as DatasetName[]).map((ds) => (
                <button
                  key={ds}
                  onClick={() => setDataset(ds)}
                  className={`px-2.5 py-1 rounded text-xs font-medium cursor-pointer transition ${
                    dataset === ds ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"
                  }`}
                >
                  {ds === "warmup" ? "warmup_v3" : "stress_v3"}
                </button>
              ))}
            </div>
          ) : isWarmupOnly ? (
            <span className="px-2.5 py-1 rounded bg-slate-900 text-white font-medium text-[11px]">
              warmup only
            </span>
          ) : null}
        </div>

        <main className="flex-1 p-6 max-w-7xl w-full mx-auto">
          {screen === "home" && <CafeHomePage />}
          {screen === "ledger" && <LedgerPage />}
          {screen === "overview" && <OverviewPage dataset={dataset} />}
          {screen === "risk" && <RiskPage dataset={dataset} />}
          {screen === "escalations" && <EscalationsPage />}
          {screen === "recommendations" && <RecommendationsPage />}
          {screen === "assistant" && <AssistantPage />}
        </main>
      </div>
    </div>
  );
}
