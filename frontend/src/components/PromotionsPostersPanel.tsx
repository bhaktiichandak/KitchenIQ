import { useCallback, useEffect, useState } from "react";
import {
  type CafeMenuResponse,
  type MarketingPoster,
  type PosterTemplateStyle,
  type PromoCalendarItem,
  type PromoUpliftResponse,
  approveMarketingPoster,
  createPromoCalendar,
  deletePromoCalendar,
  fetchMarketingPosterSvg,
  formatInr,
  generateMarketingPoster,
  getMarketingPosters,
  getPromoCalendar,
  getPromoUplift,
  updateMarketingPoster,
  updatePromoCalendar,
} from "../api";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { EmptyState } from "./ui/EmptyState";
import { useToast } from "./ui/Toast";
import { formatShortDate, friendlyError } from "../lib/labels";

const TEMPLATE_META: { id: PosterTemplateStyle; label: string; desc: string }[] = [
  { id: "cafe_warm", label: "Cafe Warm", desc: "Cream tabletop tent" },
  { id: "bold_special", label: "Bold Special", desc: "Dark chalkboard" },
  { id: "fresh_mint", label: "Fresh Mint", desc: "Vertical story card" },
];

export function PostersStudio({
  outletId,
  mode,
  activeOffers,
  canManage,
  initialOfferId,
  onClearInitialOffer,
}: {
  outletId: string;
  mode: "synthetic" | "uploaded";
  activeOffers: CafeMenuResponse["active_offers"];
  canManage: boolean;
  initialOfferId?: string | null;
  onClearInitialOffer?: () => void;
}) {
  const { showToast } = useToast();
  const [posters, setPosters] = useState<MarketingPoster[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [svgMarkup, setSvgMarkup] = useState<string>("");
  const [editStyle, setEditStyle] = useState<PosterTemplateStyle>("cafe_warm");
  const [editTagline, setEditTagline] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const selected = posters.find((p) => p.poster_id === selectedId) || null;

  const loadList = useCallback(async (pickId?: number) => {
    try {
      const res = await getMarketingPosters(outletId);
      setPosters(res.posters);
      setSelectedId((prev) => {
        if (pickId && res.posters.some((p) => p.poster_id === pickId)) return pickId;
        if (prev && res.posters.some((p) => p.poster_id === prev)) return prev;
        return res.posters[0]?.poster_id ?? null;
      });
    } catch (e) {
      setErr(friendlyError(e));
    }
  }, [outletId]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  useEffect(() => {
    if (!selected) {
      setSvgMarkup("");
      return;
    }
    setEditStyle(selected.template_style);
    setEditTagline(selected.tagline);
    let cancelled = false;
    void fetchMarketingPosterSvg(selected.poster_id, selected.template_style)
      .then((svg) => {
        if (!cancelled) setSvgMarkup(svg);
      })
      .catch((e) => {
        if (!cancelled) setErr(friendlyError(e));
      });
    return () => {
      cancelled = true;
    };
  }, [selected?.poster_id, selected?.template_style, selected?.tagline, selected?.updated_at_utc]);

  const handleGenerate = useCallback(
    async (offerId: string, style: PosterTemplateStyle = editStyle) => {
      setBusy(true);
      setErr(null);
      try {
        const created = await generateMarketingPoster({
          outlet_id: outletId,
          offer_id: offerId,
          template_style: style,
          mode,
          use_llm: true,
        });
        await loadList(created.poster_id);
        showToast(`Poster draft ready for ${created.dish_name} (${created.tagline_source}).`);
      } catch (e) {
        const msg = friendlyError(e);
        setErr(msg);
        showToast(msg, "error");
      } finally {
        setBusy(false);
      }
    },
    [editStyle, loadList, mode, outletId, showToast]
  );

  // Auto-open poster creation when clicking "Create Poster" on an approved offer card
  useEffect(() => {
    if (initialOfferId && canManage) {
      void handleGenerate(initialOfferId, "cafe_warm");
      onClearInitialOffer?.();
    }
  }, [initialOfferId, canManage, handleGenerate, onClearInitialOffer]);

  const handlePreviewStyle = async (tpl: PosterTemplateStyle) => {
    setEditStyle(tpl);
    if (!selected) return;
    try {
      const svg = await fetchMarketingPosterSvg(selected.poster_id, tpl);
      setSvgMarkup(svg);
    } catch (e) {
      setErr(friendlyError(e));
    }
  };

  const handleSave = async () => {
    if (!selected) return;
    setBusy(true);
    setErr(null);
    try {
      const updated = await updateMarketingPoster(selected.poster_id, {
        template_style: editStyle,
        tagline: editTagline,
      });
      await loadList(updated.poster_id);
      const svg = await fetchMarketingPosterSvg(updated.poster_id, updated.template_style);
      setSvgMarkup(svg);
      showToast("Poster updated (status reset to draft — approve before sharing).");
    } catch (e) {
      const msg = friendlyError(e);
      setErr(msg);
      showToast(msg, "error");
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = async () => {
    if (!selected) return;
    setBusy(true);
    setErr(null);
    try {
      const appd = await approveMarketingPoster(selected.poster_id, mode);
      await loadList(appd.poster_id);
      showToast(`Approved poster for ${appd.dish_name}. Ready to download or print.`);
    } catch (e) {
      const msg = friendlyError(e);
      setErr(msg);
      showToast(msg, "error");
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadSvg = () => {
    if (!svgMarkup || !selected) return;
    const blob = new Blob([svgMarkup], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `kitcheniq-${selected.outlet_id}-${editStyle}-${selected.poster_id}.svg`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleDownloadPng = () => {
    if (!svgMarkup || !selected) return;
    const svgBlob = new Blob([svgMarkup], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(svgBlob);
    const img = new Image();
    img.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = 1600;
      canvas.height = 2000;
      const ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.drawImage(img, 0, 0, 1600, 2000);
        const pngUrl = canvas.toDataURL("image/png");
        const a = document.createElement("a");
        a.href = pngUrl;
        a.download = `kitcheniq-${selected.outlet_id}-${editStyle}-${selected.poster_id}.png`;
        a.click();
      }
      URL.revokeObjectURL(url);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      showToast("Could not render PNG in this browser — use Download SVG or Print/PDF.", "error");
    };
    img.src = url;
  };

  const handlePrintPdf = () => {
    if (!svgMarkup) return;
    const w = window.open("", "_blank", "width=860,height=1050");
    if (!w) {
      showToast("Pop-up blocked — allow pop-ups to print or save PDF.", "error");
      return;
    }
    w.document.write(
      `<!doctype html><html><head><title>KitchenIQ Poster</title><style>@page{margin:10mm;}body{margin:0;display:flex;justify-content:center;align-items:center;min-height:100vh;background:#fff;}svg{max-width:100%;height:auto;}</style></head><body>${svgMarkup}<script>window.onload=function(){window.print();};</script></body></html>`
    );
    w.document.close();
  };

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-950">
        <strong>Customer-safe posters (nothing publishes automatically):</strong> Dish name, crossed-out price,
        discount %, valid-until date, and table QR come strictly from the server. AI writes only a short tagline
        (&le; 80 chars, no numbers, never mentions expiry, old stock, leftover, waste, cost, or margin).
      </div>

      {err && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">{err}</div>
      )}

      {canManage && (
        <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-2.5 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">
              Approved Today&apos;s Special / Offers Eligible for Posters ({activeOffers.length})
            </h2>
            <span className="text-[11px] text-slate-500">Unapproved, expired, or out-of-stock offers are blocked</span>
          </div>
          {activeOffers.length === 0 ? (
            <p className="text-xs text-slate-500">
              No approved, unexpired, in-stock offers right now. Approve an expiry offer on <strong>Stock</strong> or{" "}
              <strong>Today</strong> first to generate a poster.
            </p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {activeOffers.map((off) => (
                <div
                  key={off.offer_id}
                  className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50/60 px-3 py-2 text-xs"
                >
                  <div>
                    <div className="font-semibold text-slate-900">{off.dish_name}</div>
                    <div className="text-[11px] text-slate-600 tabular-nums">
                      {off.customer_label} · {Math.round(off.discount_pct)}% off · {formatInr(off.original_price_inr)} →{" "}
                      <strong>{formatInr(off.new_price_inr)}</strong>
                    </div>
                  </div>
                  <Button size="sm" disabled={busy} onClick={() => void handleGenerate(off.offer_id)}>
                    Create Poster
                  </Button>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {posters.length === 0 ? (
        <EmptyState
          tone="neutral"
          title={canManage ? "No posters created yet" : "No approved posters available"}
          description={
            canManage
              ? "Click 'Create Poster' on any approved Today's Special offer above to preview and edit all 3 templates."
              : "Staff can view, download, and print posters once a manager approves them."
          }
        />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-[300px_1fr] gap-4">
          <aside className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
              Saved Posters ({posters.length})
            </h3>
            {posters.map((p) => (
              <button
                key={p.poster_id}
                type="button"
                onClick={() => setSelectedId(p.poster_id)}
                className={`w-full text-left rounded-xl border p-3 transition cursor-pointer ${
                  selectedId === p.poster_id
                    ? "border-indigo-400 bg-indigo-50/60 ring-1 ring-indigo-500/20"
                    : "border-slate-200 bg-white hover:bg-slate-50"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-slate-900 truncate">{p.dish_name}</span>
                  <Badge tone={p.status === "approved" ? "success" : "amber"}>
                    {p.status === "approved" ? "Approved" : "Draft"}
                  </Badge>
                </div>
                <div className="text-xs text-slate-600 mt-1 tabular-nums">
                  {Math.round(p.discount_pct)}% off · {formatInr(p.discounted_price_inr)} · Valid {formatShortDate(p.valid_until)}
                </div>
                <div className="text-[11px] text-slate-400 mt-0.5 capitalize">
                  {p.template_style.replace("_", " ")} · tagline: {p.tagline_source}
                </div>
              </button>
            ))}
          </aside>

          {selected && (
            <div className="grid grid-cols-1 md:grid-cols-[1fr_320px] gap-4 bg-white border border-slate-200 rounded-xl p-4 shadow-xs">
              <div className="flex flex-col items-center justify-center bg-slate-50 rounded-xl border border-slate-200 p-4">
                {svgMarkup ? (
                  <img
                    src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgMarkup)}`}
                    alt={`${selected.dish_name} marketing poster preview`}
                    className="w-full max-w-[380px] h-auto rounded-lg shadow-md"
                  />
                ) : (
                  <div className="text-xs text-slate-500 py-16">Rendering poster preview…</div>
                )}
              </div>

              <div className="space-y-4">
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-slate-900">{selected.dish_name}</h3>
                    <Badge tone={selected.status === "approved" ? "success" : "amber"}>
                      {selected.status === "approved" ? "Approved" : "Draft"}
                    </Badge>
                  </div>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    Server price: <span className="line-through">{formatInr(selected.regular_price_inr)}</span> →{" "}
                    <strong>{formatInr(selected.discounted_price_inr)}</strong> ({Math.round(selected.discount_pct)}% off)
                  </p>
                </div>

                <div className="space-y-1.5">
                  <div className="text-xs font-medium text-slate-700">Template style</div>
                  <div className="grid grid-cols-1 gap-1.5">
                    {TEMPLATE_META.map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        onClick={() => void handlePreviewStyle(t.id)}
                        className={`text-left px-3 py-2 rounded-lg border text-xs cursor-pointer transition ${
                          editStyle === t.id
                            ? "border-indigo-500 bg-indigo-50 text-indigo-950 font-semibold"
                            : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                        }`}
                      >
                        {t.label} <span className="text-[11px] font-normal text-slate-500">· {t.desc}</span>
                      </button>
                    ))}
                  </div>
                </div>

                {canManage && (
                  <div className="space-y-2">
                    <label className="block text-xs font-medium text-slate-700">
                      Tagline ({editTagline.length}/80 chars)
                      <textarea
                        rows={3}
                        maxLength={80}
                        value={editTagline}
                        onChange={(e) => setEditTagline(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-2 text-xs text-slate-900"
                        placeholder="Short cafe tagline (no numbers, no expiry words)"
                      />
                    </label>
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSave()}>
                        Save Changes
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={busy}
                        onClick={() => void handleGenerate(selected.offer_id, editStyle)}
                      >
                        Regenerate Tagline
                      </Button>
                    </div>
                    <Button
                      size="sm"
                      className="w-full"
                      disabled={busy || selected.status === "approved" && editStyle === selected.template_style && editTagline === selected.tagline}
                      onClick={() => void handleApprove()}
                    >
                      {selected.status === "approved" ? "Approved ✓" : "Approve Poster"}
                    </Button>
                  </div>
                )}

                <div className="pt-2 border-t border-slate-200 space-y-2">
                  <div className="text-xs font-medium text-slate-700">Export (ready to share or print)</div>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="secondary" disabled={!svgMarkup} onClick={handleDownloadSvg}>
                      Download SVG
                    </Button>
                    <Button size="sm" variant="secondary" disabled={!svgMarkup} onClick={handleDownloadPng}>
                      Download PNG
                    </Button>
                    <Button size="sm" variant="secondary" disabled={!svgMarkup} onClick={handlePrintPdf}>
                      Print / PDF
                    </Button>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function PromotionCalendarPanel({
  outletId,
  canManage,
}: {
  outletId: string;
  canManage: boolean;
}) {
  const { showToast } = useToast();
  const [items, setItems] = useState<PromoCalendarItem[]>([]);
  const [uplift, setUplift] = useState<PromoUpliftResponse | null>(null);
  const [eventDate, setEventDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [title, setTitle] = useState("");
  const [eventType, setEventType] = useState<"promotion" | "festival" | "campaign" | "local_event">("promotion");
  const [expectedUplift, setExpectedUplift] = useState("30");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [cal, up] = await Promise.all([getPromoCalendar(outletId), getPromoUplift(outletId)]);
      setItems(cal.items);
      setUplift(up);
    } catch (e) {
      showToast(friendlyError(e), "error");
    }
  }, [outletId, showToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    setBusy(true);
    try {
      await createPromoCalendar({
        outlet_id: outletId,
        event_date: eventDate,
        title: title.trim(),
        event_type: eventType,
        expected_uplift_pct: Number(expectedUplift) || 30,
        status: "planned",
      });
      setTitle("");
      await load();
      showToast("Promotion added to calendar.");
    } catch (err) {
      showToast(friendlyError(err), "error");
    } finally {
      setBusy(false);
    }
  };

  const handleStatus = async (item: PromoCalendarItem, status: "approved" | "cancelled") => {
    try {
      await updatePromoCalendar(item.promo_id, { status });
      await load();
      showToast(`Updated ${item.title} → ${status}.`);
    } catch (err) {
      showToast(friendlyError(err), "error");
    }
  };

  const handleDelete = async (item: PromoCalendarItem) => {
    try {
      await deletePromoCalendar(item.promo_id);
      await load();
      showToast(`Removed ${item.title}.`);
    } catch (err) {
      showToast(friendlyError(err), "error");
    }
  };

  return (
    <div className="space-y-4">
      {uplift && (
        <div className="rounded-xl border border-indigo-200 bg-indigo-50/60 px-4 py-3 text-xs text-indigo-950">
          <strong>Measured Promo Uplift vs Assumed +{uplift.assumed_uplift_pct}%:</strong> {uplift.message}
        </div>
      )}

      {canManage && (
        <form onSubmit={(e) => void handleAdd(e)} className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="text-sm font-semibold text-slate-900 mb-3">Add Planned Promotion / Festival</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-[150px_1fr_140px_110px_auto] gap-2 items-end">
            <label className="text-[11px] font-medium text-slate-600">
              Date
              <input
                type="date"
                required
                value={eventDate}
                onChange={(e) => setEventDate(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              />
            </label>
            <label className="text-[11px] font-medium text-slate-600">
              Title
              <input
                type="text"
                required
                maxLength={120}
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g. Weekend Chai & Snacks Promo"
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              />
            </label>
            <label className="text-[11px] font-medium text-slate-600">
              Type
              <select
                value={eventType}
                onChange={(e) => setEventType(e.target.value as typeof eventType)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs text-slate-900 bg-white"
              >
                <option value="promotion">Promotion</option>
                <option value="festival">Festival</option>
                <option value="campaign">Campaign</option>
                <option value="local_event">Local event</option>
              </select>
            </label>
            <label className="text-[11px] font-medium text-slate-600">
              Assumed %
              <input
                type="number"
                min={0}
                max={200}
                value={expectedUplift}
                onChange={(e) => setExpectedUplift(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              />
            </label>
            <Button type="submit" size="sm" disabled={busy}>
              Add Event
            </Button>
          </div>
        </form>
      )}

      {items.length === 0 ? (
        <EmptyState
          tone="neutral"
          title="No planned promotions yet"
          description="Add upcoming campaigns, festivals, or events so forecasts can use them as labelled features."
        />
      ) : (
        <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white shadow-xs">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-slate-600 text-left">
              <tr>
                <th className="px-3 py-2 font-medium">Date</th>
                <th className="px-3 py-2 font-medium">Title</th>
                <th className="px-3 py-2 font-medium">Type</th>
                <th className="px-3 py-2 font-medium">Uplift (assumed)</th>
                <th className="px-3 py-2 font-medium">Status</th>
                {canManage && <th className="px-3 py-2 font-medium text-right">Actions</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((it) => (
                <tr key={it.promo_id}>
                  <td className="px-3 py-2 whitespace-nowrap tabular-nums">{it.event_date}</td>
                  <td className="px-3 py-2 font-medium text-slate-900">{it.title}</td>
                  <td className="px-3 py-2 capitalize">{it.event_type.replace("_", " ")}</td>
                  <td className="px-3 py-2 tabular-nums">+{it.expected_uplift_pct}%</td>
                  <td className="px-3 py-2">
                    <Badge tone={it.status === "approved" ? "success" : it.status === "cancelled" ? "neutral" : "amber"}>
                      {it.status}
                    </Badge>
                  </td>
                  {canManage && (
                    <td className="px-3 py-2 text-right whitespace-nowrap space-x-1.5">
                      {it.status === "planned" && (
                        <Button size="sm" variant="secondary" onClick={() => void handleStatus(it, "approved")}>
                          Approve
                        </Button>
                      )}
                      {it.status !== "cancelled" && (
                        <Button size="sm" variant="secondary" onClick={() => void handleStatus(it, "cancelled")}>
                          Cancel
                        </Button>
                      )}
                      <Button size="sm" variant="secondary" onClick={() => void handleDelete(it)}>
                        Delete
                      </Button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
