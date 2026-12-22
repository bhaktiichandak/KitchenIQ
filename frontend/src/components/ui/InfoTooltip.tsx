import { useEffect, useRef, useState } from "react";

export function InfoTooltip({ text, label = "More info", align = "center" }: { text: string; label?: string; align?: "left" | "center" | "right" }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    function onDocClick(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const posClass = align === "right" ? "right-0" : align === "left" ? "left-0" : "left-1/2 -translate-x-1/2";

  return (
    <span
      ref={ref}
      className="relative inline-flex items-center align-middle"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        aria-label={label}
        aria-expanded={open}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((v) => !v);
        }}
        className="inline-flex items-center justify-center w-4 h-4 rounded-full text-[10px] font-bold leading-none bg-slate-200/80 text-slate-700 hover:bg-indigo-100 hover:text-indigo-800 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
      >
        i
      </button>
      {open && (
        <span
          role="tooltip"
          className={`absolute bottom-full mb-2 z-50 w-64 max-w-[80vw] rounded-lg bg-slate-900 text-slate-50 text-[11px] font-normal leading-relaxed px-3 py-2 shadow-lg pointer-events-auto whitespace-normal text-left ${posClass}`}
        >
          {text}
        </span>
      )}
    </span>
  );
}
