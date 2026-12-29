"""Guarded AI tagline writer and 3 pure-SVG customer-safe marketing poster templates.

SAFETY & GROUNDING INVARIANTS:
- Prices, discount %, validity dates, dish name, label, and QR URL ALWAYS come from the server.
- AI writes ONLY a short tagline (<= 80 chars, ZERO digits, ZERO banned words).
- Zero customer-facing text ever mentions expiry, old stock, leftover, waste, margin, cost,
  recipe, ingredient, profit, or COGS.
- Zero image-generation models used for text or prices.
"""

from __future__ import annotations

import html
import re
from typing import Any

import httpx

from src.agent.manager_assistant.provider import get_assistant_llm_config
from src.orders.qr import render_qr_svg

MAX_TAGLINE_CHARS: int = 80

BANNED_WORDS_RE = re.compile(
    r"\b("
    r"expiry|expires|expiring|expired|"
    r"old\s*stock|stale|leftover|leftovers|surplus|"
    r"waste|food\s*waste|spoil|spoiled|rotten|bad\s*batch|batch|"
    r"margin|margins|cost|costs|cogs|profit|markup|wholesale|"
    r"recipe|ingredient|ingredients|inventory|supplier|forecast"
    r")\b",
    re.I,
)
_DIGIT_RE = re.compile(r"\d")


def validate_tagline(text: str) -> str:
    """Validate a tagline (used for BOTH AI-generated and manager-edited taglines)."""
    clean = " ".join((text or "").strip().split())
    if not clean:
        raise ValueError("Tagline cannot be empty.")
    if len(clean) > MAX_TAGLINE_CHARS:
        raise ValueError(f"Tagline must be at most {MAX_TAGLINE_CHARS} characters (got {len(clean)}).")
    m = BANNED_WORDS_RE.search(clean)
    if m:
        raise ValueError(f"Customer-facing tagline cannot contain '{m.group(0)}'.")
    if _DIGIT_RE.search(clean):
        raise ValueError("Tagline must not contain numbers or prices — server renders exact prices.")
    return clean


def _offline_tagline(dish_name: str, customer_label: str) -> str:
    lbl = (customer_label or "").lower()
    if "limited" in lbl:
        return f"Freshly made {dish_name} — savor it while it lasts today!"
    if "special" in lbl:
        return f"Fresh from our kitchen today — enjoy our signature {dish_name}!"
    return f"Crafted fresh today — pair your meal with {dish_name}!"


def generate_tagline(*, dish_name: str, customer_label: str, use_llm: bool = True) -> tuple[str, str]:
    """Generate a guarded short tagline. Returns ``(tagline, source)``."""
    safe_label = "Today's Special" if "waste" in (customer_label or "").lower() else (customer_label or "Today's Special")
    fallback = _offline_tagline(dish_name, safe_label)
    # Trim fallback cleanly if a very long dish name pushes length past MAX_TAGLINE_CHARS
    if len(fallback) > MAX_TAGLINE_CHARS:
        fallback = "Freshly prepared today — ask our team for today's cafe pick!"

    if not use_llm:
        return fallback, "offline"

    cfg = get_assistant_llm_config()
    if not cfg["configured"]:
        return fallback, "offline"

    import os
    api_key = os.environ.get("KITCHENIQ_LLM_API_KEY", "").strip()
    if not api_key:
        return fallback, "offline"

    prompt = (
        f"Write ONE short, warm cafe marketing tagline (max 65 characters) for the dish '{dish_name}'. "
        "Rules: NO numbers, NO prices, NO percentages, NO quotes, NO emojis, and NEVER mention expiry, "
        "leftover, old stock, waste, batch, ingredient, recipe, cost, or margin. Return the tagline text only."
    )
    try:
        if cfg["provider"] == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent"
            resp = httpx.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json={
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.4, "maxOutputTokens": 64},
                },
                timeout=12.0,
            )
            resp.raise_for_status()
            data = resp.json()
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            raw = " ".join(str(p.get("text", "")) for p in parts).strip().strip('"\'')
        elif cfg["provider"] == "openai":
            url = os.environ.get("KITCHENIQ_LLM_BASE_URL", "https://api.openai.com/v1/chat/completions").strip()
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": cfg["model"],
                    "temperature": 0.4,
                    "max_tokens": 64,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=12.0,
            )
            resp.raise_for_status()
            raw = str(resp.json()["choices"][0]["message"].get("content") or "").strip().strip('"\'')
        else:
            return fallback, "offline"

        validated = validate_tagline(raw)
        return validated, "llm"
    except Exception:
        return fallback, "offline"


def _wrap_text(text: str, max_chars: int = 28) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if len(cand) <= max_chars:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines[:3]


def _extract_qr_inner(qr_url: str, *, dark: str = "#0f172a", light: str = "#ffffff") -> tuple[str, int]:
    """Build a crisp inline SVG <g> snippet for embedding inside a poster SVG."""
    raw = render_qr_svg(qr_url, scale=4, border=1)
    m_bg = re.search(r'd="M0 0h(\d+)v\d+', raw)
    vb_w = int(m_bg.group(1)) if m_bg else 31
    m_qr = re.search(r'<path[^>]*class="qrline"[^>]*d="([^"]+)"', raw)
    path_d = m_qr.group(1) if m_qr else ""
    if not path_d:
        raise ValueError("Failed to extract QR finder path from segno SVG.")
    snippet = (
        f'<rect width="{vb_w}" height="{vb_w}" fill="{light}"/>'
        f'<path class="qrline" fill="none" stroke="{dark}" stroke-width="1" d="{path_d}"/>'
    )
    return snippet, vb_w


def _customer_safe_label(raw_label: str) -> str:
    """Never print 'Reduce Food Waste' on a customer marketing poster."""
    if not raw_label or "waste" in raw_label.lower() or "expir" in raw_label.lower():
        return "Today's Special"
    return raw_label


def _format_inr(val: float) -> str:
    return f"₹{val:,.2f}".replace(".00", "")


def assert_customer_safe_poster(svg: str) -> None:
    """Hard guard ensuring zero internal/cost/expiry wording ever ships in a poster SVG."""
    m = BANNED_WORDS_RE.search(svg or "")
    if m:
        raise ValueError(f"Poster SVG failed customer-safety check (found '{m.group(0)}').")


def render_poster_svg(
    *,
    outlet_name: str,
    dish_name: str,
    customer_label: str,
    regular_price_inr: float,
    discounted_price_inr: float,
    discount_pct: float,
    valid_until: str,
    template_style: str,
    tagline: str,
    qr_url: str,
) -> str:
    """Render one of 3 print-ready 800x1000 SVG marketing posters (zero external assets)."""
    safe_outlet = html.escape(outlet_name.strip().upper())
    safe_dish = html.escape(dish_name.strip())
    safe_label = html.escape(_customer_safe_label(customer_label).upper())
    safe_tagline = html.escape(validate_tagline(tagline))
    safe_valid = html.escape(valid_until[:10])
    disc_int = int(round(discount_pct))
    old_p = html.escape(_format_inr(regular_price_inr))
    new_p = html.escape(_format_inr(discounted_price_inr))
    dish_lines = [html.escape(ln) for ln in _wrap_text(dish_name.strip(), max_chars=20)]
    tag_lines = [html.escape(ln) for ln in _wrap_text(validate_tagline(tagline), max_chars=36)]

    # Palette per template
    if template_style == "bold_special":
        bg = "#111827"
        bg_grad = '<linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#0f172a"/><stop offset="100%" stop-color="#1f2937"/></linearGradient>'
        border = "#f59e0b"
        accent = "#f59e0b"
        accent_text = "#111827"
        title_col = "#fef3c7"
        text_col = "#f9fafb"
        muted_col = "#9ca3af"
        pill_bg = "#ef4444"
        pill_text = "#ffffff"
        price_col = "#fbbf24"
        card_bg = "#1f2937"
        qr_dark = "#111827"
    elif template_style == "fresh_mint":
        bg = "#ecfdf5"
        bg_grad = '<linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#d1fae5"/><stop offset="55%" stop-color="#ecfdf5"/><stop offset="100%" stop-color="#ffffff"/></linearGradient>'
        border = "#10b981"
        accent = "#047857"
        accent_text = "#ffffff"
        title_col = "#064e3b"
        text_col = "#065f46"
        muted_col = "#047857"
        pill_bg = "#e11d48"
        pill_text = "#ffffff"
        price_col = "#064e3b"
        card_bg = "#ffffff"
        qr_dark = "#064e3b"
    else:  # cafe_warm
        bg = "#fff8ef"
        bg_grad = '<linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#fef3e2"/><stop offset="100%" stop-color="#fffaf3"/></linearGradient>'
        border = "#9a5b2c"
        accent = "#3b2314"
        accent_text = "#fef3e2"
        title_col = "#3b2314"
        text_col = "#5c341d"
        muted_col = "#7c5a43"
        pill_bg = "#c2571a"
        pill_text = "#ffffff"
        price_col = "#3b2314"
        card_bg = "#ffffff"
        qr_dark = "#3b2314"

    qr_snippet, vb_w = _extract_qr_inner(qr_url, dark=qr_dark, light="#ffffff")
    qr_target = 136
    qr_scale = qr_target / max(1, vb_w)

    dish_y0 = 335 if len(dish_lines) == 1 else (305 if len(dish_lines) == 2 else 285)
    dish_svg = "\n".join(
        f'<text x="400" y="{dish_y0 + i * 62}" text-anchor="middle" font-family="Georgia, serif" font-size="54" font-weight="700" fill="{title_col}">{ln}</text>'
        for i, ln in enumerate(dish_lines)
    )
    tag_y0 = dish_y0 + len(dish_lines) * 62 + 24
    tag_svg = "\n".join(
        f'<text x="400" y="{tag_y0 + i * 32}" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="24" font-style="italic" fill="{text_col}">{ln}</text>'
        for i, ln in enumerate(tag_lines)
    )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 1000" width="800" height="1000" role="img" aria-label="{safe_dish} {safe_label} poster">
  <defs>{bg_grad}</defs>
  <rect width="800" height="1000" fill="{bg}"/>
  <rect width="800" height="1000" fill="url(#g)"/>
  <rect x="28" y="28" width="744" height="944" rx="28" fill="none" stroke="{border}" stroke-width="5"/>
  <rect x="44" y="44" width="712" height="912" rx="20" fill="none" stroke="{border}" stroke-width="1.5" stroke-opacity="0.5"/>

  <text x="400" y="108" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="20" font-weight="700" letter-spacing="4" fill="{muted_col}">{safe_outlet}</text>

  <rect x="240" y="138" width="320" height="52" rx="26" fill="{accent}"/>
  <text x="400" y="172" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="22" font-weight="700" letter-spacing="2" fill="{accent_text}">{safe_label}</text>

  <circle cx="655" cy="210" r="64" fill="{pill_bg}"/>
  <text x="655" y="205" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="34" font-weight="800" fill="{pill_text}">{disc_int}%</text>
  <text x="655" y="232" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="18" font-weight="700" letter-spacing="2" fill="{pill_text}">OFF</text>

  {dish_svg}
  {tag_svg}

  <rect x="130" y="548" width="540" height="170" rx="24" fill="{card_bg}" stroke="{border}" stroke-width="2" stroke-opacity="0.4"/>
  <text x="400" y="600" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="26" fill="{muted_col}" text-decoration="line-through">Regular {old_p}</text>
  <text x="400" y="680" text-anchor="middle" font-family="Georgia, serif" font-size="76" font-weight="700" fill="{price_col}">{new_p}</text>

  <text x="400" y="762" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="20" font-weight="600" fill="{text_col}">Valid until {safe_valid} · Limited availability</text>

  <rect x="120" y="796" width="560" height="148" rx="18" fill="#ffffff" stroke="{border}" stroke-width="1.5" stroke-opacity="0.35"/>
  <g transform="translate(148, 802) scale({qr_scale:.4f})">
    {qr_snippet}
  </g>
  <text x="316" y="852" font-family="system-ui, -apple-system, sans-serif" font-size="24" font-weight="700" fill="{qr_dark}">Scan to order from your table</text>
  <text x="316" y="886" font-family="system-ui, -apple-system, sans-serif" font-size="18" fill="#475569">Open our live cafe menu instantly</text>
  <text x="316" y="916" font-family="system-ui, -apple-system, sans-serif" font-size="14" fill="#64748b">Ask our team about today's cafe specials</text>
</svg>'''

    assert_customer_safe_poster(svg)
    return svg
