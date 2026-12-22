import type { ButtonHTMLAttributes } from "react";

type Variant = "primary" | "secondary" | "success" | "danger" | "ghost";
type Size = "sm" | "md";

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
}

const VARIANT_CLASSES: Record<Variant, string> = {
  primary: "bg-indigo-600 hover:bg-indigo-700 text-white border border-transparent shadow-xs focus-visible:ring-indigo-500",
  secondary: "bg-white hover:bg-slate-50 text-slate-800 border border-slate-300 shadow-xs focus-visible:ring-slate-400",
  success: "bg-emerald-600 hover:bg-emerald-700 text-white border border-transparent shadow-xs focus-visible:ring-emerald-500",
  danger: "bg-red-600 hover:bg-red-700 text-white border border-transparent shadow-xs focus-visible:ring-red-500",
  ghost: "bg-transparent hover:bg-slate-100 text-slate-700 border border-transparent focus-visible:ring-slate-400",
};

const SIZE_CLASSES: Record<Size, string> = {
  sm: "px-3 py-1.5 text-xs min-h-[36px] sm:min-h-[32px]",
  md: "px-4 py-2 text-sm min-h-[44px] sm:min-h-[38px]",
};

export function Button({ variant = "primary", size = "md", className = "", type = "button", ...rest }: ButtonProps) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition whitespace-nowrap cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 disabled:opacity-45 disabled:cursor-not-allowed ${VARIANT_CLASSES[variant]} ${SIZE_CLASSES[size]} ${className}`}
      {...rest}
    />
  );
}
