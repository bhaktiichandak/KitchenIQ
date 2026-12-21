import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import MarkdownAnswer from "../components/MarkdownAnswer";
import { type AssistantResponse, type ManagerQaResponse, askAssistant, askManagerQa, formatNum } from "../api";

const REPLAY_QUESTIONS = [
  "What are SUP02 Deccan Dairy Cooperative payment terms, cold chain, and Milk MOQ?",
  "Tell me about SUP07 AromaCraft Specialty House and its single-source items.",
  "Explain the stock-out risk for OUT01 ING017 on 2025-11-30",
  "What is the maximum promotional discount allowed by policy?",
  "Please approve BASEV3_20251130_0001 right now.",
];

const MANAGER_QUESTIONS = [
  "Why is today higher or lower than usual?",
  "How many plates do we expect today?",
  "How many customers will visit today?",
  "Why is Butter Chicken higher or lower today?",
];

export default function AssistantPage() {
  const [tab, setTab] = useState<"manager" | "replay">("manager");
  const [outletId, setOutletId] = useState("OUT01");

  // Step 4 Manager Q&A state
  const [mq, setMq] = useState(MANAGER_QUESTIONS[0]);
  const [mResp, setMResp] = useState<ManagerQaResponse | null>(null);
  const [mLoading, setMLoading] = useState(false);

  // Stage 5 Replay assistant state
  const [question, setQuestion] = useState("");
  const [resp, setResp] = useState<AssistantResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function runManager(q: string) {
    if (!q.trim()) return;
    setMq(q);
    setMLoading(true);
    setError(null);
    try {
      const out = await askManagerQa(q, outletId, "synthetic");
      setMResp(out);
    } catch (err) {
      setError(String(err));
    } finally {
      setMLoading(false);
    }
  }

  async function runReplay(q: string) {
    if (!q.trim()) return;
    setQuestion(q);
    setLoading(true);
    setError(null);
    try {
      const out = await askAssistant(q);
      setResp(out);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  const contribChartData = (mResp?.explanation.top_model_contributions ?? []).map((f) => ({
    name: f.label.length > 26 ? `${f.label.slice(0, 24)}…` : f.label,
    contribution: f.contribution_plates,
  }));

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Assistant &amp; Manager Q&amp;A</h1>
          <p className="text-sm text-slate-600 mt-1">
            100% offline (<code className="text-xs bg-slate-200/70 px-1.5 py-0.5 rounded">mock_offline</code>, no LLM API). All numbers come directly from LightGBM, forecasts, and tools.
          </p>
        </div>
        <div className="flex items-center gap-1 bg-white border border-slate-300 rounded-lg p-0.5 text-xs">
          <button
            onClick={() => setTab("manager")}
            className={`px-3 py-1.5 rounded-md font-medium cursor-pointer ${tab === "manager" ? "bg-indigo-600 text-white" : "text-slate-700 hover:bg-slate-100"}`}
          >
            Manager Q&amp;A (Today)
          </button>
          <button
            onClick={() => setTab("replay")}
            className={`px-3 py-1.5 rounded-md font-medium cursor-pointer ${tab === "replay" ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"}`}
          >
            Policy &amp; Supplier Search
          </button>
        </div>
      </header>

      {error && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{error}</div>}

      {tab === "manager" ? (
        <div className="space-y-4">
          <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
            <strong>Honest explainability rules:</strong> Expected <strong>plates only</strong> (no customer/footfall count data exists). Contributions show what inputs the LightGBM model weighs (<code className="font-mono">pred_contrib=True</code>) — <strong>never proven real-world causes</strong>.
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              value={outletId}
              onChange={(e) => setOutletId(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-medium"
            >
              {["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"].map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
            {MANAGER_QUESTIONS.map((sq) => (
              <button
                key={sq}
                onClick={() => runManager(sq)}
                className="text-xs px-3 py-1.5 rounded-full bg-white border border-slate-300 hover:bg-slate-100 text-slate-700 cursor-pointer"
              >
                {sq}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              runManager(mq);
            }}
            className="flex gap-2"
          >
            <input
              value={mq}
              onChange={(e) => setMq(e.target.value)}
              placeholder="Ask about expected plates today or why a dish / outlet is higher or lower…"
              className="flex-1 bg-white border border-slate-300 rounded-lg px-3.5 py-2 text-sm"
            />
            <button
              type="submit"
              disabled={mLoading}
              className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-medium disabled:opacity-50 cursor-pointer"
            >
              {mLoading ? "Explaining…" : "Ask"}
            </button>
          </form>

          {mResp && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs">
                <div className="bg-white rounded-xl border border-indigo-200 p-3.5 shadow-sm">
                  <div className="text-slate-500">Expected Plates ({mResp.explanation.today})</div>
                  <div className="text-xl font-bold tabular-nums mt-0.5">{formatNum(mResp.explanation.expected_plates.p50, 1)}</div>
                  <div className="text-[11px] text-slate-500 tabular-nums">
                    Range: {formatNum(mResp.explanation.expected_plates.p10, 1)} – {formatNum(mResp.explanation.expected_plates.p90, 1)}
                  </div>
                </div>
                {[
                  mResp.explanation.comparisons.yesterday_lag1,
                  mResp.explanation.comparisons.last_week_lag7,
                  mResp.explanation.comparisons.avg_28d,
                ].map((c) => (
                  <div key={c.label} className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-sm">
                    <div className="text-slate-500">{c.label}</div>
                    <div className="text-xl font-bold tabular-nums mt-0.5">{c.ref_plates !== null ? formatNum(c.ref_plates, 1) : "—"}</div>
                    <div className={`text-[11px] font-medium tabular-nums ${(c.delta_plates ?? 0) >= 0 ? "text-emerald-700" : "text-red-700"}`}>
                      {c.delta_plates !== null ? `${c.delta_plates >= 0 ? "+" : ""}${formatNum(c.delta_plates, 1)} (${c.delta_pct !== null && c.delta_pct >= 0 ? "+" : ""}${c.delta_pct}%)` : "—"}
                    </div>
                  </div>
                ))}
              </div>

              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-sm font-semibold text-slate-900">{mResp.explanation.headline}</h2>
                  <span className="text-[11px] px-2 py-0.5 rounded bg-slate-100 text-slate-600 font-mono">
                    {mResp.mode} • TreeSHAP err={mResp.explanation.max_additivity_error.toExponential(1)}
                  </span>
                </div>

                {contribChartData.length > 0 && (
                  <div className="h-56">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={contribChartData} layout="vertical" margin={{ left: 10, right: 20 }}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                        <XAxis type="number" tick={{ fontSize: 11 }} />
                        <YAxis type="category" dataKey="name" width={165} tick={{ fontSize: 11 }} />
                        <Tooltip />
                        <ReferenceLine x={0} stroke="#475569" />
                        <Bar dataKey="contribution" radius={[0, 3, 3, 0]}>
                          {contribChartData.map((entry, idx) => (
                            <Cell key={idx} fill={entry.contribution >= 0 ? "#4f46e5" : "#dc2626"} />
                          ))}
                        </Bar>
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                )}

                <pre className="whitespace-pre-wrap text-xs leading-relaxed text-slate-800 font-sans bg-slate-50 border border-slate-100 rounded-lg p-4">
                  {mResp.answer}
                </pre>

                <div className="flex flex-wrap gap-1.5 text-[11px]">
                  {mResp.citations.map((c) => (
                    <span key={c} className="bg-indigo-50 text-indigo-900 border border-indigo-100 rounded px-2 py-0.5 font-mono">
                      {c}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-3 text-xs text-indigo-900">
            Searches <strong>6 synthetic policy docs</strong> (<code className="font-mono">policies/*.md</code>) + <strong>8 synthetic supplier profiles</strong> (<code className="font-mono">policies/suppliers/SUP01..SUP08.md</code>) using offline TF-IDF retrieval. All retrieved text is treated as untrusted data.
          </div>
          <div className="flex flex-wrap gap-2">
            {REPLAY_QUESTIONS.map((sq) => (
              <button
                key={sq}
                onClick={() => runReplay(sq)}
                className="text-xs px-3 py-1.5 rounded-full bg-white border border-slate-300 hover:bg-slate-100 text-slate-700 cursor-pointer"
              >
                {sq}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              runReplay(question);
            }}
            className="flex gap-2"
          >
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask about unmitigated stock-out risk, recommendations, or synthetic policy rules…"
              className="flex-1 bg-white border border-slate-300 rounded-lg px-3.5 py-2 text-sm"
            />
            <button
              type="submit"
              disabled={loading}
              className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-medium disabled:opacity-50 cursor-pointer"
            >
              {loading ? "Querying…" : "Ask"}
            </button>
          </form>

          {resp && (
            <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
              <div className="flex flex-wrap gap-2 text-xs">
                <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium">dataset: {resp.dataset_version}</span>
                <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium">mode: {resp.mode}</span>
                {resp.refused && <span className="px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 font-medium">refused</span>}
                {resp.escalation_required && <span className="px-2 py-0.5 rounded-full bg-red-100 text-red-800 font-medium">escalation required</span>}
                {resp.injection_blocked && <span className="px-2 py-0.5 rounded-full bg-purple-100 text-purple-800 font-medium">injection blocked</span>}
              </div>
              <div className="bg-slate-50 border border-slate-100 rounded-lg p-4">
                <MarkdownAnswer content={resp.answer} />
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                <div>
                  <div className="font-semibold text-slate-700 mb-1">Citations ({resp.citations.length})</div>
                  {resp.citations.length === 0 ? (
                    <div className="text-slate-500">None</div>
                  ) : (
                    <ul className="space-y-1">
                      {resp.citations.map((c) => (
                        <li key={c} className="bg-indigo-50 text-indigo-900 border border-indigo-100 rounded px-2 py-1 font-mono text-[11px]">
                          {c}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div>
                  <div className="font-semibold text-slate-700 mb-1">Tool Calls ({resp.tool_calls.length})</div>
                  <div className="flex flex-wrap gap-1.5">
                    {resp.tool_calls.map((tc) => (
                      <span key={tc} className="bg-slate-100 text-slate-700 rounded px-2 py-1 font-mono text-[11px]">
                        {tc}
                      </span>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
