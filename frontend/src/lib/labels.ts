export const RISK_LABELS: Record<string, { label: string; tone: "danger" | "warning" | "amber" | "success" | "neutral" }> = {
  critical: { label: "Act today", tone: "danger" },
  high: { label: "Act soon", tone: "warning" },
  medium: { label: "Watch", tone: "amber" },
  low: { label: "OK", tone: "success" },
};

export function riskLabel(cls: string): { label: string; tone: "danger" | "warning" | "amber" | "success" | "neutral" } {
  return RISK_LABELS[cls.toLowerCase()] ?? { label: cls, tone: "neutral" };
}

export const ORDER_STATUS_LABELS: Record<string, { label: string; tone: "amber" | "success" | "info" | "neutral" | "danger" }> = {
  draft: { label: "Waiting approval", tone: "amber" },
  approved: { label: "Approved", tone: "success" },
  sent: { label: "Sent (preview)", tone: "info" },
  received: { label: "Received", tone: "neutral" },
  rejected: { label: "Rejected", tone: "danger" },
  proposed: { label: "Waiting approval", tone: "amber" },
};

export function orderStatusLabel(status: string, sendMode?: string): { label: string; tone: "amber" | "success" | "info" | "neutral" | "danger" } {
  if (status === "sent" && sendMode === "smtp_test_mode") {
    return { label: "Sent (test)", tone: "info" };
  }
  return ORDER_STATUS_LABELS[status.toLowerCase()] ?? { label: status, tone: "neutral" };
}

export const POLICY_LABELS: Record<string, string> = {
  baseline_sS: "Standard reorder rule",
  proposed_heuristic: "Alternative rule",
  do_nothing: "No new orders",
};

export function policyLabel(policy: string): string {
  return POLICY_LABELS[policy] ?? policy;
}

export const DATASET_LABELS: Record<"warmup" | "stress", string> = {
  warmup: "Normal operations",
  stress: "Low-stock stress test",
};

export const EVENT_TYPE_LABELS: Record<string, string> = {
  opening_count: "Starting count",
  delivery: "Delivery received",
  sales_depletion: "Used in sales",
  waste: "Waste",
  physical_count_correction: "Stock count",
};

export function eventTypeLabel(ev: string): string {
  return EVENT_TYPE_LABELS[ev] ?? ev.replace(/_/g, " ");
}

export const OFFER_ACTION_LABELS: Record<string, { label: string; tone: "success" | "warning" | "neutral" }> = {
  offer: { label: "15% offer idea", tone: "success" },
  use_first: { label: "Use first", tone: "warning" },
  review: { label: "Review", tone: "neutral" },
};

export const OUTLET_NAMES: Record<string, string> = {
  OUT01: "OUT01 — Main Cafe",
  OUT02: "OUT02 — Outlet 2",
  OUT03: "OUT03 — Outlet 3",
  OUT04: "OUT04 — Outlet 4",
  OUT05: "OUT05 — Outlet 5",
};

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parts = iso.slice(0, 10).split("-");
  if (parts.length !== 3) return iso;
  const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

export function formatDayHeading(iso: string | null | undefined): string {
  if (!iso) return "today";
  const parts = iso.slice(0, 10).split("-");
  if (parts.length !== 3) return iso;
  const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
}

export function friendlyError(err: unknown): string {
  const msg = err instanceof Error ? err.message : String(err);
  if (/failed to fetch|networkerror|load failed|502|503|504/i.test(msg)) {
    return "Can't reach the local server (port 8000). Start it with start-kitchen-iq.ps1 and try again.";
  }
  return msg.replace(/^Error:\s*/i, "");
}

export const TOOLTIPS = {
  demoBadge:
    "Local demo using sample sales, stock, and supplier data. No real orders or emails are sent. Actions are recorded under your signed-in account.",
  demandRange:
    "Low to high expected range based on past sales patterns and weather (10th to 90th percentile).",
  oldestFirst:
    "Ingredients expiring soonest are counted as used first when estimating stock.",
  forecastDrivers:
    "Shows which inputs pushed the prediction up or down. These are model weights, not proven real-world causes.",
  reorderRule:
    "Standard rule that flags an ingredient once stock plus incoming orders dip below a safety threshold.",
  orderTrigger:
    "When on-hand plus incoming stock falls below this level, it's time to reorder.",
  previewMode:
    "Emails are drafted and previewed only until email sending is configured. Supplier replies are not read automatically.",
  offlineAssistant:
    "Runs 100% locally with no external AI service. All numbers come straight from your forecast and policy docs.",
  offerMath:
    "Uses a fixed 15% discount and assumes +30% extra sales (sample assumption). Excludes cost of expiring stock already paid for.",
  expectedPlatesOnly:
    "Based on plates sold — this system does not track customer or footfall counts.",
  decReplay:
    "Historical Dec 1–28, 2025 simulation comparing ordering rules using past weather and sample starting stock.",
  brierScore:
    "Measures how close predicted shortage chances were to real outcomes. Lower is better (0 is perfect).",
};
