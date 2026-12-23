import { useCallback, useEffect, useState } from "react";
import { type QrTablesResponse, getCafeQrTables } from "../api";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { EmptyState } from "../components/ui/EmptyState";
import { friendlyError } from "../lib/labels";

export default function QrTablesPage({
  outletId,
  onBack,
}: {
  outletId: string;
  onBack: () => void;
}) {
  const [data, setData] = useState<QrTablesResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [confirmLocalhostPrint, setConfirmLocalhostPrint] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    setConfirmLocalhostPrint(false);
    try {
      const res = await getCafeQrTables(outletId);
      setData(res);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setLoading(false);
    }
  }, [outletId]);

  useEffect(() => {
    void load();
  }, [load]);

  const printBlocked = Boolean(data?.is_localhost && !confirmLocalhostPrint);

  function handlePrint() {
    if (!data) return;
    if (data.is_localhost && !confirmLocalhostPrint) return;
    window.print();
  }

  if (error) {
    return (
      <EmptyState
        tone="danger"
        title="Couldn't generate table QR codes"
        description={error}
        action={
          <div className="flex gap-2">
            <Button variant="secondary" onClick={onBack}>← Back to Menu</Button>
            <Button onClick={() => void load()}>Try again</Button>
          </div>
        }
      />
    );
  }

  if (loading || !data) {
    return <div className="py-12 text-center text-sm text-slate-500">Generating QR codes…</div>;
  }

  return (
    <div className="space-y-5">
      <header className="no-print flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" onClick={onBack}>
              ← Back to Menu
            </Button>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">Table QR Codes</h1>
          </div>
          <p className="text-sm text-slate-600">
            Printable table-tent cards for <strong>{data.outlet_name}</strong> ({data.outlet_id}). Public menu URLs only — no private data.
          </p>
        </div>

        <Button onClick={handlePrint} disabled={printBlocked}>
          Print QR cards
        </Button>
      </header>

      {/* Active Base URL Banner */}
      <div
        className={`no-print rounded-xl border p-4 text-xs space-y-2.5 ${
          data.is_localhost
            ? "bg-amber-50 border-amber-300 text-amber-950"
            : "bg-emerald-50 border-emerald-200 text-emerald-950"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">QR Base URL:</span>
            <code className="bg-white/90 border border-current/20 rounded px-2 py-0.5 font-mono text-xs">
              {data.base_url}
            </code>
            <Badge tone={data.is_localhost ? "amber" : "success"}>
              {data.is_localhost ? "Localhost (phones cannot reach)" : "LAN / Custom URL"}
            </Badge>
          </div>
          <span className="text-[11px] opacity-80">Source: {data.base_url_source}</span>
        </div>

        {data.is_localhost && (
          <div className="space-y-2">
            <p className="leading-relaxed">
              <strong>Printing paused:</strong> {data.localhost_warning}
            </p>
            <label className="inline-flex items-center gap-2 cursor-pointer font-medium">
              <input
                type="checkbox"
                checked={confirmLocalhostPrint}
                onChange={(e) => setConfirmLocalhostPrint(e.target.checked)}
                className="rounded border-amber-400"
              />
              <span>I understand phones cannot scan 127.0.0.1 — allow printing localhost QR codes anyway</span>
            </label>
          </div>
        )}
      </div>

      {/* Printable Table-Tent Grid */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 print:grid-cols-2 print:gap-6">
        {data.tables.map((t) => (
          <article
            key={t.table_slug}
            className="bg-white rounded-2xl border-2 border-dashed border-slate-300 p-5 flex flex-col items-center text-center space-y-2.5 break-inside-avoid print:border-slate-500"
          >
            <div className="text-[11px] font-semibold uppercase tracking-[0.2em] text-indigo-700">
              {data.outlet_name} · {data.outlet_id}
            </div>
            <div className="text-xl font-bold tracking-tight text-slate-900">
              {t.table_label}
            </div>
            <img
              src={`data:image/svg+xml;utf8,${encodeURIComponent(t.svg)}`}
              alt={`QR code for ${data.outlet_id} ${t.table_label}`}
              className="w-40 h-40 object-contain rounded-lg border border-slate-200 bg-white p-1"
            />
            <div className="text-xs font-medium text-slate-700">
              Scan to view menu &amp; order
            </div>
            <code className="text-[10px] font-mono text-slate-500 break-all">
              {t.url}
            </code>
          </article>
        ))}
      </div>
    </div>
  );
}
