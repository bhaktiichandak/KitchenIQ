"""Pure-Python SVG QR code generator and strict public deep-link builder (uses segno, zero extra deps).

SAFETY INVARIANT:
Every QR code encodes ONLY the public menu URL:
    ``<KITCHENIQ_PUBLIC_BASE_URL>/menu/<OUTLET_ID>/<table-slug>``
Zero tokens, customer names, emails, prices, ingredients, costs, or internal IDs are ever embedded.
"""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlparse

import segno

ALLOWED_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")
DEFAULT_PUBLIC_BASE_URL: str = "http://127.0.0.1:5173"

TABLE_LABELS: tuple[str, ...] = (
    "Walk-in",
    "Table 1",
    "Table 2",
    "Table 3",
    "Table 4",
    "Table 5",
    "Table 6",
    "Table 7",
    "Table 8",
    "Table 9",
    "Table 10",
    "Table 11",
    "Table 12",
    "Takeaway",
)

_LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


def validate_outlet_id(outlet_id: str) -> str:
    oid = (outlet_id or "").strip().upper()
    if oid not in ALLOWED_OUTLETS:
        raise ValueError(f"Unsupported outlet_id '{outlet_id}'. Expected one of {', '.join(ALLOWED_OUTLETS)}.")
    return oid


def table_label_to_slug(table_label: str) -> str:
    cleaned = (table_label or "").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    if not slug:
        raise ValueError(f"Invalid table_label '{table_label}'.")
    return slug


def slug_to_table_label(slug: str) -> str:
    norm = table_label_to_slug(slug)
    for lbl in TABLE_LABELS:
        if table_label_to_slug(lbl) == norm:
            return lbl
    # Safe title-case fallback (e.g. 'patio-2' -> 'Patio 2')
    return " ".join(part.capitalize() for part in norm.split("-"))[:40]


def get_public_base_url(override: str | None = None) -> str:
    raw = (override if override is not None else os.environ.get("KITCHENIQ_PUBLIC_BASE_URL", "")).strip()
    if not raw:
        return DEFAULT_PUBLIC_BASE_URL
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid KITCHENIQ_PUBLIC_BASE_URL '{raw}'. Expected http(s)://host[:port].")
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def is_localhost_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    return host in _LOCAL_HOSTS


def build_table_url(base_url: str, outlet_id: str, table_label: str) -> str:
    base = get_public_base_url(base_url)
    oid = validate_outlet_id(outlet_id)
    slug = table_label_to_slug(table_label)
    return f"{base}/menu/{oid}/{slug}"


_QR_SVG_CACHE: dict[tuple[str, int, int], str] = {}
_MAX_QR_CACHE = 256


def render_qr_svg(url: str, *, scale: int = 5, border: int = 2) -> str:
    """Render a crisp, standalone SVG QR code with XML namespace (safe inside <img> data URIs)."""
    import io

    key = (str(url), int(scale), int(border))
    cached = _QR_SVG_CACHE.get(key)
    if cached is not None:
        return cached
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", xmldecl=False, scale=scale, border=border, dark="#0f172a", light="#ffffff")
    svg = buf.getvalue().decode("utf-8")
    if len(_QR_SVG_CACHE) >= _MAX_QR_CACHE:
        _QR_SVG_CACHE.clear()
    _QR_SVG_CACHE[key] = svg
    return svg


def build_qr_tables_payload(
    *,
    outlet_id: str,
    outlet_name: str,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Return printable table-tent QR metadata + inline SVGs for one outlet (public URLs only)."""
    oid = validate_outlet_id(outlet_id)
    resolved_base = get_public_base_url(base_url)
    localhost = is_localhost_url(resolved_base)

    tables = []
    for label in TABLE_LABELS:
        slug = table_label_to_slug(label)
        url = build_table_url(resolved_base, oid, label)
        tables.append(
            {
                "table_label": label,
                "table_slug": slug,
                "url": url,
                "svg": render_qr_svg(url),
            }
        )

    return {
        "outlet_id": oid,
        "outlet_name": outlet_name,
        "base_url": resolved_base,
        "is_localhost": localhost,
        "base_url_source": (
            "KITCHENIQ_PUBLIC_BASE_URL"
            if (base_url or os.environ.get("KITCHENIQ_PUBLIC_BASE_URL", "").strip())
            else "default_localhost"
        ),
        "localhost_warning": (
            "Base URL is still localhost (127.0.0.1). Phones on Wi-Fi cannot open these QR codes. "
            "Set KITCHENIQ_PUBLIC_BASE_URL=http://<YOUR_WIFI_IP>:5173 (or start with start-kitchen-iq.ps1 -Lan) "
            "before printing."
            if localhost
            else None
        ),
        "tables": tables,
    }
