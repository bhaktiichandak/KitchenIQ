import type { ReactNode } from "react";

export type BadgeTone = "danger" | "warning" | "amber" | "success" | "info" | "neutral";

const TONE_CLASSES: Record<BadgeTone, string> = {
  danger: "bg-red-100 text-red-800 border-red-200",
  warning: "bg-orange-100 text-orange-800 border-orange-200",
  amber: "bg-amber-100 text-amber-900 border-amber-200",
  success: "bg-emerald-100 text-emerald-800 border-emerald-200",
  info: "bg-indigo-100 text-indigo-800 border-indigo-200",
  neutral: "bg-slate-100 text-slate-700 border-slate-200",
};

export function Badge({ tone = "neutral", children, className = "" }: { tone?: BadgeTone; children: ReactNode; className?: string }) {
  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-medium whitespace-nowrap ${TONE_CLASSES[tone]} ${className}`}>
      {children}
    </span>
  );
}
