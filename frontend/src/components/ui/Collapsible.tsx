import { type ReactNode, useState } from "react";

interface CollapsibleProps {
  title: string;
  subtitle?: string;
  badge?: ReactNode;
  defaultOpen?: boolean;
  children: ReactNode;
  className?: string;
}

export function Collapsible({ title, subtitle, badge, defaultOpen = false, children, className = "" }: CollapsibleProps) {
  const [open, setOpen] = useState(defaultOpen);

  return (
    <section className={`bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden ${className}`}>
      <div className="w-full px-4 py-3.5 flex items-center justify-between gap-3 hover:bg-slate-50 transition">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="min-w-0 flex-1 flex items-center gap-2.5 text-left cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded-md"
        >
          <span
            aria-hidden="true"
            className={`text-slate-400 text-xs transition-transform shrink-0 ${open ? "rotate-90" : ""}`}
          >
            ▸
          </span>
          <div className="min-w-0">
            <div className="text-sm font-semibold text-slate-900 truncate">{title}</div>
            {subtitle && <div className="text-xs text-slate-500 truncate mt-0.5">{subtitle}</div>}
          </div>
        </button>
        {badge && <div className="shrink-0">{badge}</div>}
      </div>
      {open && <div className="px-4 pb-4 pt-1 border-t border-slate-100">{children}</div>}
    </section>
  );
}
