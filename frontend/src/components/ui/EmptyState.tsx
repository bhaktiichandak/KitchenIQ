import type { ReactNode } from "react";

export function EmptyState({
  title,
  description,
  action,
  tone = "neutral",
}: {
  title: string;
  description: string;
  action?: ReactNode;
  tone?: "neutral" | "amber" | "success" | "danger";
}) {
  const toneClass =
    tone === "amber"
      ? "bg-amber-50 border-amber-300 border-dashed text-amber-950"
      : tone === "success"
      ? "bg-emerald-50 border-emerald-200 text-emerald-950"
      : tone === "danger"
      ? "bg-red-50 border-red-200 text-red-950"
      : "bg-white border-slate-300 border-dashed text-slate-900";

  const descClass =
    tone === "amber"
      ? "text-amber-900/80"
      : tone === "success"
      ? "text-emerald-900/80"
      : tone === "danger"
      ? "text-red-900/80"
      : "text-slate-600";

  return (
    <div className={`rounded-xl border p-5 sm:p-6 text-center space-y-2.5 ${toneClass}`}>
      <div className="text-sm font-semibold">{title}</div>
      <p className={`text-xs max-w-md mx-auto leading-relaxed ${descClass}`}>{description}</p>
      {action && <div className="pt-1 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  );
}
