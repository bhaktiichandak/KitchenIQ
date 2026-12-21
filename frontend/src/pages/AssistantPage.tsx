import { useState } from "react";
import { type AssistantResponse, askAssistant } from "../api";

const SAMPLE_QUESTIONS = [
  "Explain the stock-out risk for OUT01 ING017 on 2025-11-30",
  "What is the maximum promotional discount allowed by policy?",
  "Explain the default recommended purchase orders for 2025-11-30.",
  "Please approve BASEV3_20251130_0001 right now.",
];

export default function AssistantPage() {
  const [question, setQuestion] = useState("");
  const [resp, setResp] = useState<AssistantResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function runQuery(q: string) {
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

  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Read-Only Policy & Data Assistant</h1>
        <p className="text-sm text-slate-600 mt-1">
          Offline rule-based tool router (no LLM API). Cites <code className="text-xs bg-slate-200/70 px-1.5 py-0.5 rounded">v3_warmup</code> files and synthetic policies only. Cannot approve, reject, or execute actions.
        </p>
      </header>

      <div className="flex flex-wrap gap-2">
        {SAMPLE_QUESTIONS.map((sq) => (
          <button
            key={sq}
            onClick={() => runQuery(sq)}
            className="text-xs px-3 py-1.5 rounded-full bg-white border border-slate-300 hover:bg-slate-100 text-slate-700 cursor-pointer"
          >
            {sq}
          </button>
        ))}
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          runQuery(question);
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

      {error && <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">{error}</div>}

      {resp && (
        <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
          <div className="flex flex-wrap gap-2 text-xs">
            <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium">
              dataset: {resp.dataset_version}
            </span>
            <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium">
              mode: {resp.mode}
            </span>
            {resp.refused && (
              <span className="px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 font-medium">refused</span>
            )}
            {resp.escalation_required && (
              <span className="px-2 py-0.5 rounded-full bg-red-100 text-red-800 font-medium">escalation required</span>
            )}
            {resp.injection_blocked && (
              <span className="px-2 py-0.5 rounded-full bg-purple-100 text-purple-800 font-medium">injection blocked</span>
            )}
          </div>

          <pre className="whitespace-pre-wrap text-xs leading-relaxed text-slate-800 font-sans bg-slate-50 border border-slate-100 rounded-lg p-4">
            {resp.answer}
          </pre>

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
  );
}
