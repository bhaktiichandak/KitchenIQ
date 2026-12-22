import { useState } from "react";
import { type AuthUser, loginUser } from "../api";
import { Button } from "../components/ui/Button";
import { friendlyError } from "../lib/labels";

export default function LoginPage({
  onLoggedIn,
  onOpenCustomerMenu,
}: {
  onLoggedIn: (user: AuthUser) => void;
  onOpenCustomerMenu: () => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await loginUser(username.trim(), password);
      onLoggedIn(res.user);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col items-center justify-center p-4">
      <div className="w-full max-w-sm bg-white rounded-2xl border border-slate-200 shadow-sm p-6 sm:p-7 space-y-5">
        <div className="text-center space-y-1">
          <div className="text-2xl font-bold tracking-tight text-slate-900">KitchenIQ</div>
          <p className="text-xs text-slate-500">Sign in to manage your cafe</p>
        </div>

        {error && (
          <div role="alert" className="rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-800">
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-3.5">
          <label className="block text-xs">
            <span className="font-medium text-slate-700">Username</span>
            <input
              type="text"
              required
              autoComplete="username"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
            />
          </label>

          <label className="block text-xs">
            <span className="font-medium text-slate-700">Password</span>
            <input
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full bg-white border border-slate-300 rounded-lg px-3 py-2.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
            />
          </label>

          <Button type="submit" disabled={submitting} className="w-full">
            {submitting ? "Signing in…" : "Sign in"}
          </Button>
        </form>

        <div className="pt-3 border-t border-slate-100 text-center space-y-2">
          <button
            type="button"
            onClick={onOpenCustomerMenu}
            className="text-xs font-medium text-indigo-700 hover:underline cursor-pointer"
          >
            View Today&apos;s Customer Menu →
          </button>
          <p className="text-[11px] text-slate-400">
            First time? Create an owner account in the terminal using <code className="font-mono">start-kitchen-iq.ps1</code>.
          </p>
        </div>
      </div>
    </div>
  );
}
