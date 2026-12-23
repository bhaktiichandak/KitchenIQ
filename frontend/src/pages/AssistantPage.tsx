import { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import MarkdownAnswer from "../components/MarkdownAnswer";
import {
  type AssistantResponse,
  type ManagerAssistantChatResponse,
  type ManagerAssistantStatus,
  type ManagerQaResponse,
  askAssistant,
  askManagerQa,
  formatNum,
  getManagerAssistantStatus,
  postManagerAssistantChat,
} from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Collapsible } from "../components/ui/Collapsible";
import { EmptyState } from "../components/ui/EmptyState";
import { InfoTooltip } from "../components/ui/InfoTooltip";
import { TOOLTIPS, friendlyError } from "../lib/labels";
import type { Screen } from "../App";

const CHAT_EXAMPLES: { group: string; prompt: string }[] = [
  { group: "Sales", prompt: "What is today's and the 7-day forecast?" },
  { group: "Sales", prompt: "How much have we sold so far today?" },
  { group: "Stock", prompt: "Which ingredients are running low and need ordering?" },
  { group: "Offers", prompt: "Show any expiring stock offers right now." },
  { group: "What-if", prompt: "What if Paneer is unavailable for 2 days?" },
  { group: "What-if", prompt: "What if demand increases by 20% tomorrow?" },
  { group: "What-if", prompt: "What if Chicken supplier is delayed 3 days?" },
  { group: "Policy", prompt: "What are Deccan Dairy payment terms and Milk MOQ?" },
];

const SALES_QUESTIONS = [
  "Why is today higher or lower than usual?",
  "How many plates do we expect today?",
  "How many customers will visit today?",
  "Why is Butter Chicken higher or lower today?",
];

const POLICY_QUESTIONS = [
  "What are Deccan Dairy payment terms and Milk minimum order?",
  "Tell me about AromaCraft Specialty House.",
  "What is the maximum promotional discount allowed by policy?",
  "Can you approve a purchase order for me?",
];

interface ChatTurn {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: ManagerAssistantChatResponse;
}

export default function AssistantPage({
  outletId = "OUT01",
  mode = "synthetic",
  onNavigate,
}: {
  outletId?: string;
  mode?: "synthetic" | "uploaded";
  onNavigate?: (s: Screen) => void;
}) {
  const [tab, setTab] = useState<"chat" | "sales" | "policies">("chat");
  const [status, setStatus] = useState<ManagerAssistantStatus | null>(null);

  // Chat tab state
  const [chatInput, setChatInput] = useState("");
  const [chatLoading, setChatLoading] = useState(false);
  const [turns, setTurns] = useState<ChatTurn[]>([]);

  // Legacy sales & policy tab states (preserved)
  const [salesQ, setSalesQ] = useState("");
  const [salesResp, setSalesResp] = useState<ManagerQaResponse | null>(null);
  const [salesLoading, setSalesLoading] = useState(false);
  const [policyQ, setPolicyQ] = useState("");
  const [policyResp, setPolicyResp] = useState<AssistantResponse | null>(null);
  const [policyLoading, setPolicyLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getManagerAssistantStatus()
      .then(setStatus)
      .catch(() => undefined);
  }, []);

  async function sendChat(text: string) {
    const clean = text.trim();
    if (!clean || chatLoading) return;
    setChatInput("");
    setError(null);
    const history = turns.slice(-6).map((t) => ({ role: t.role, content: t.content }));
    const userTurn: ChatTurn = { id: `u-${Date.now()}`, role: "user", content: clean };
    setTurns((prev) => [...prev, userTurn]);
    setChatLoading(true);
    try {
      const resp = await postManagerAssistantChat({
        message: clean,
        outlet_id: outletId,
        mode,
        history,
      });
      setTurns((prev) => [
        ...prev,
        { id: `a-${Date.now()}`, role: "assistant", content: resp.answer, meta: resp },
      ]);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setChatLoading(false);
    }
  }

  async function runSales(q: string) {
    if (!q.trim()) return;
    setSalesQ(q);
    setSalesLoading(true);
    setError(null);
    try {
      const out = await askManagerQa(q, outletId, mode);
      setSalesResp(out);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setSalesLoading(false);
    }
  }

  async function runPolicy(q: string) {
    if (!q.trim()) return;
    setPolicyQ(q);
    setPolicyLoading(true);
    setError(null);
    try {
      const out = await askAssistant(q);
      setPolicyResp(out);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setPolicyLoading(false);
    }
  }

  const contribChartData = (salesResp?.explanation.top_model_contributions ?? []).map((f) => ({
    name: f.label.length > 26 ? `${f.label.slice(0, 24)}…` : f.label,
    contribution: f.contribution_plates,
  }));

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 flex items-center gap-2">
            Ask
            {status && (
              <Badge tone={status.configured ? (status.model_exists === false ? "danger" : "info") : "neutral"}>
                {status.configured ? `${status.provider}: ${status.model}` : "Offline mock"}
              </Badge>
            )}
            <InfoTooltip text={TOOLTIPS.offlineAssistant} label="How answers work" />
          </h1>
          <p className="text-sm text-slate-600">
            Read-only manager assistant grounded in your outlet&apos;s tools, forecasts, what-if checks, and policies.
          </p>
        </div>

        <div className="flex items-center gap-1 bg-slate-100 border border-slate-200 rounded-lg p-0.5 text-xs">
          <button
            type="button"
            onClick={() => { setTab("chat"); setError(null); }}
            className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
              tab === "chat" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
            }`}
          >
            Chat
          </button>
          <button
            type="button"
            onClick={() => { setTab("sales"); setError(null); }}
            className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
              tab === "sales" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
            }`}
          >
            Today&apos;s sales
          </button>
          <button
            type="button"
            onClick={() => { setTab("policies"); setError(null); }}
            className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
              tab === "policies" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
            }`}
          >
            Policies &amp; suppliers
          </button>
        </div>
      </header>

      {/* Mandatory "AI can be wrong" + model-exists warning banner */}
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-950 space-y-1">
        <p>
          <strong>AI can be wrong.</strong> All numbers come strictly from read-only tools and are checked before display — verify figures on the linked screens before acting. This assistant cannot approve, send, order, or change anything.
        </p>
        {status && status.configured && status.model_exists === false && (
          <p className="text-red-800 font-semibold">{status.model_status_message}</p>
        )}
      </div>

      {error && (
        <EmptyState tone="danger" title="Couldn't get an answer" description={error} />
      )}

      {tab === "chat" ? (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {CHAT_EXAMPLES.map((ex) => (
              <button
                key={ex.prompt}
                type="button"
                onClick={() => void sendChat(ex.prompt)}
                className="text-xs px-3 py-1.5 rounded-full bg-white border border-slate-200 hover:border-indigo-300 hover:bg-indigo-50 text-slate-700 transition cursor-pointer"
              >
                <span className="text-[10px] font-semibold uppercase tracking-wider text-indigo-600 mr-1.5">
                  {ex.group}
                </span>
                {ex.prompt}
              </button>
            ))}
          </div>

          <div className="space-y-3">
            {turns.length === 0 ? (
              <EmptyState
                title="Ask anything about your cafe"
                description="Try forecasts, sold so far today, low stock, expiring offers, margins (managers/owners), what-if scenarios, or supplier policies."
              />
            ) : (
              turns.map((turn) =>
                turn.role === "user" ? (
                  <div key={turn.id} className="flex justify-end">
                    <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-slate-900 text-white px-4 py-2.5 text-sm shadow-xs">
                      {turn.content}
                    </div>
                  </div>
                ) : (
                  <div key={turn.id} className="flex justify-start">
                    <div className="w-full max-w-[95%] bg-white rounded-2xl rounded-bl-sm border border-slate-200 p-4 shadow-xs space-y-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {turn.meta?.refused && <Badge tone="amber">Read-only / out of scope</Badge>}
                        {turn.meta?.fallback_used ? (
                          <Badge tone="amber">Template fallback</Badge>
                        ) : (
                          <Badge tone="success">
                            {turn.meta?.mode === "mock_offline" ? "Offline grounded" : "Verified"}
                          </Badge>
                        )}
                        {turn.meta?.truncated && <Badge tone="neutral">Truncated</Badge>}
                      </div>

                      <MarkdownAnswer content={turn.content} />

                      {turn.meta?.fallback_reason && (
                        <p className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5">
                          {turn.meta.fallback_reason}
                        </p>
                      )}

                      {turn.meta?.next_steps && turn.meta.next_steps.length > 0 && onNavigate && (
                        <div className="flex flex-wrap gap-2 pt-1">
                          {turn.meta.next_steps.map((ns) => (
                            <Button
                              key={`${ns.screen}-${ns.label}`}
                              size="sm"
                              variant="secondary"
                              onClick={() => onNavigate(ns.screen as Screen)}
                            >
                              {ns.label} →
                            </Button>
                          ))}
                        </div>
                      )}

                      {turn.meta && (turn.meta.tools_used.length > 0 || turn.meta.sources.length > 0 || turn.meta.assumptions.length > 0) && (
                        <Collapsible
                          title="Tools & sources"
                          subtitle={`${turn.meta.tools_used.length} tool(s) · ${turn.meta.sources.length} source(s)`}
                        >
                          <div className="space-y-2 mt-2 text-xs">
                            {turn.meta.tools_used.length > 0 && (
                              <div>
                                <div className="font-semibold text-slate-700 mb-1">Tools called</div>
                                <div className="flex flex-wrap gap-1.5">
                                  {turn.meta.tools_used.map((t, idx) => (
                                    <code key={idx} className="bg-slate-100 border border-slate-200 rounded px-2 py-0.5 text-[11px] font-mono text-slate-800">
                                      {t.tool}
                                    </code>
                                  ))}
                                </div>
                              </div>
                            )}
                            {turn.meta.sources.length > 0 && (
                              <div>
                                <div className="font-semibold text-slate-700 mb-1">Sources</div>
                                <ul className="list-disc pl-4 space-y-0.5 text-slate-600">
                                  {turn.meta.sources.map((s) => (
                                    <li key={s}>{s}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                            {turn.meta.assumptions.length > 0 && (
                              <div>
                                <div className="font-semibold text-slate-700 mb-1">Assumptions</div>
                                <ul className="list-disc pl-4 space-y-0.5 text-slate-600">
                                  {turn.meta.assumptions.map((a) => (
                                    <li key={a}>{a}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                          </div>
                        </Collapsible>
                      )}
                    </div>
                  </div>
                )
              )
            )}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void sendChat(chatInput);
            }}
            className="sticky bottom-16 lg:bottom-4 bg-white/95 backdrop-blur border border-slate-200 rounded-xl p-2 shadow-sm flex flex-col sm:flex-row gap-2"
          >
            <input
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              placeholder={`Ask about ${outletId} — forecast, stock, what-if, suppliers, or policies…`}
              className="flex-1 bg-slate-50 border border-slate-200 rounded-lg px-3.5 py-2.5 text-sm min-h-[44px]"
            />
            <div className="flex gap-2">
              {turns.length > 0 && (
                <Button type="button" variant="secondary" onClick={() => setTurns([])}>
                  Clear
                </Button>
              )}
              <Button type="submit" disabled={chatLoading || !chatInput.trim()}>
                {chatLoading ? "Checking tools…" : "Send"}
              </Button>
            </div>
          </form>
        </div>
      ) : tab === "sales" ? (
        <div className="space-y-4">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void runSales(salesQ);
            }}
            className="flex flex-col sm:flex-row gap-2"
          >
            <input
              value={salesQ}
              onChange={(e) => setSalesQ(e.target.value)}
              placeholder="Ask why today is busy or quiet, or about a dish…"
              className="flex-1 bg-white border border-slate-300 rounded-lg px-3.5 py-2.5 text-sm min-h-[44px]"
            />
            <Button type="submit" disabled={salesLoading || !salesQ.trim()}>
              {salesLoading ? "Thinking…" : "Ask"}
            </Button>
          </form>

          <div className="flex flex-wrap gap-2">
            {SALES_QUESTIONS.map((sq) => (
              <button
                key={sq}
                type="button"
                onClick={() => void runSales(sq)}
                className="text-xs px-3 py-1.5 rounded-full bg-white border border-slate-200 hover:border-indigo-300 hover:bg-indigo-50 text-slate-700 transition cursor-pointer"
              >
                {sq}
              </button>
            ))}
          </div>

          {!salesResp ? (
            <EmptyState
              title="Pick a question above or type your own"
              description="Answers compare today's forecast against yesterday, last week, and the 4-week average."
            />
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
                <div className="bg-white rounded-xl border border-indigo-200 p-3.5 shadow-xs">
                  <div className="text-slate-500 flex items-center gap-1">
                    Expected plates
                    <InfoTooltip text={TOOLTIPS.expectedPlatesOnly} label="Plates only note" />
                  </div>
                  <div className="text-xl font-bold tabular-nums mt-0.5 text-slate-900">
                    {formatNum(salesResp.explanation.expected_plates.p50, 0)}
                  </div>
                  <div className="text-[11px] text-slate-500 tabular-nums">
                    Range: {formatNum(salesResp.explanation.expected_plates.p10, 0)}–
                    {formatNum(salesResp.explanation.expected_plates.p90, 0)}
                  </div>
                </div>
                {[
                  { title: "Yesterday", data: salesResp.explanation.comparisons.yesterday_lag1 },
                  { title: "Same day last week", data: salesResp.explanation.comparisons.last_week_lag7 },
                  { title: "4-week average", data: salesResp.explanation.comparisons.avg_28d },
                ].map(({ title, data: c }) => (
                  <div key={title} className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-xs">
                    <div className="text-slate-500">{title}</div>
                    <div className="text-xl font-bold tabular-nums mt-0.5 text-slate-900">
                      {c.ref_plates !== null ? formatNum(c.ref_plates, 0) : "—"}
                    </div>
                    <div
                      className={`text-[11px] font-medium tabular-nums ${
                        (c.delta_plates ?? 0) >= 0 ? "text-emerald-700" : "text-red-700"
                      }`}
                    >
                      {c.delta_plates !== null
                        ? `${c.delta_plates >= 0 ? "+" : ""}${formatNum(c.delta_plates, 0)} (${
                            c.delta_pct !== null && c.delta_pct >= 0 ? "+" : ""
                          }${c.delta_pct}%)`
                        : "—"}
                    </div>
                  </div>
                ))}
              </div>

              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs space-y-3">
                <h2 className="text-sm font-semibold text-slate-900">{salesResp.explanation.headline}</h2>
                <p className="whitespace-pre-wrap text-xs leading-relaxed text-slate-700 bg-slate-50 border border-slate-100 rounded-lg p-3.5">
                  {salesResp.answer}
                </p>
                <p className="text-[11px] text-slate-500">
                  Based on plates sold — we don&apos;t track customer counts.
                </p>
              </div>

              {contribChartData.length > 0 && (
                <Collapsible
                  title="What moved the forecast up or down?"
                  subtitle="Inputs that pushed today's estimate higher or lower"
                  badge={<InfoTooltip text={TOOLTIPS.forecastDrivers} label="About forecast inputs" />}
                >
                  <div className="h-56 mt-2">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={contribChartData} layout="vertical" margin={{ left: 4, right: 16 }}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                        <XAxis type="number" tick={{ fontSize: 11 }} />
                        <YAxis type="category" dataKey="name" width={145} tick={{ fontSize: 11 }} />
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
                  <p className="text-[11px] text-slate-500 mt-2">
                    These bars show what the forecast weighed — not proven real-world causes.
                  </p>
                </Collapsible>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void runPolicy(policyQ);
            }}
            className="flex flex-col sm:flex-row gap-2"
          >
            <input
              value={policyQ}
              onChange={(e) => setPolicyQ(e.target.value)}
              placeholder="Search store policies or supplier details…"
              className="flex-1 bg-white border border-slate-300 rounded-lg px-3.5 py-2.5 text-sm min-h-[44px]"
            />
            <Button type="submit" disabled={policyLoading || !policyQ.trim()}>
              {policyLoading ? "Searching…" : "Search"}
            </Button>
          </form>

          <div className="flex flex-wrap gap-2">
            {POLICY_QUESTIONS.map((sq) => (
              <button
                key={sq}
                type="button"
                onClick={() => void runPolicy(sq)}
                className="text-xs px-3 py-1.5 rounded-full bg-white border border-slate-200 hover:border-indigo-300 hover:bg-indigo-50 text-slate-700 transition cursor-pointer"
              >
                {sq}
              </button>
            ))}
          </div>

          {!policyResp ? (
            <EmptyState
              title="Search 6 policy docs and 8 supplier profiles"
              description="Try asking about payment terms, delivery times, minimum orders, or discount rules."
            />
          ) : (
            <div className="space-y-3">
              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-xs space-y-3">
                {(policyResp.refused || policyResp.escalation_required) && (
                  <div className="flex flex-wrap gap-1.5">
                    {policyResp.refused && <Badge tone="amber">Action not allowed automatically</Badge>}
                    {policyResp.escalation_required && <Badge tone="danger">Needs manager review</Badge>}
                  </div>
                )}
                <MarkdownAnswer content={policyResp.answer} />
              </div>

              {policyResp.citations.length > 0 && (
                <Collapsible title="Sources" subtitle={`${policyResp.citations.length} matching sections`}>
                  <ul className="space-y-1.5 mt-2">
                    {policyResp.citations.map((c) => (
                      <li key={c} className="text-xs bg-slate-50 border border-slate-200 rounded-lg px-3 py-1.5 text-slate-700">
                        {c}
                      </li>
                    ))}
                  </ul>
                </Collapsible>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
