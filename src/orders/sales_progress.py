"""Timezone-safe business date helpers & "Sold so far today" vs full-day forecast.

HONESTY & ASSUMPTION RULES:
- Real orders are grouped into ``real_daily_sales`` strictly by **order creation date**
  in ``KITCHENIQ_TIMEZONE`` (default: ``Asia/Kolkata``, UTC+05:30).
- Only ``served`` and ``billed`` real QR orders count as sold; ``cancelled`` and open
  in-kitchen orders are excluded from sold totals.
- Because historical sales CSVs are **daily only**, the hourly pace curve is strictly an
  **assumed, configurable curve** (never claimed as learned from hourly history).
- **Pace note is hidden entirely** (``show_pace = False``, ``pace_note = None``) until
  at least one real served/billed order exists today.
- Never claims a real-world cause for being ahead of or behind pace.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE: str = "Asia/Kolkata"

# Configurable assumed cafe hourly demand share curve (hours 10..21 local time; sums to 1.00).
# Clearly labelled ASSUMED — NOT learned from hourly historical data (CSVs are daily only).
DEFAULT_ASSUMED_HOURLY_CURVE: dict[int, float] = {
    10: 0.04,
    11: 0.06,
    12: 0.12,
    13: 0.14,
    14: 0.09,
    15: 0.06,
    16: 0.06,
    17: 0.07,
    18: 0.09,
    19: 0.11,
    20: 0.10,
    21: 0.06,
}


def get_business_tz_name(override: str | None = None) -> str:
    raw = (override if override is not None else os.environ.get("KITCHENIQ_TIMEZONE", "")).strip()
    return raw or DEFAULT_TIMEZONE


def get_business_tz(tz_name: str | None = None) -> ZoneInfo:
    name = get_business_tz_name(tz_name)
    return ZoneInfo(name)


def order_created_date_local(created_at_utc_iso: str, tz_name: str | None = None) -> str:
    """Convert an order's ``created_at_utc`` ISO string to ``YYYY-MM-DD`` in business timezone."""
    dt = datetime.fromisoformat(str(created_at_utc_iso).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(get_business_tz(tz_name)).date().isoformat()


def today_local_str(now_utc: datetime | None = None, tz_name: str | None = None) -> str:
    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(get_business_tz(tz_name)).date().isoformat()


def today_local_date(now_utc: datetime | None = None, tz_name: str | None = None) -> date:
    """Return business-timezone today as a ``date`` (always delegates to ``today_local_str``)."""
    if now_utc is None and tz_name is None:
        return date.fromisoformat(today_local_str())
    return date.fromisoformat(today_local_str(now_utc=now_utc, tz_name=tz_name))


def get_assumed_hourly_curve() -> dict[int, float]:
    """Load configurable assumed hourly curve (optional env override KITCHENIQ_HOURLY_CURVE_JSON)."""
    raw = os.environ.get("KITCHENIQ_HOURLY_CURVE_JSON", "").strip()
    if not raw:
        return dict(DEFAULT_ASSUMED_HOURLY_CURVE)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("KITCHENIQ_HOURLY_CURVE_JSON must be a non-empty JSON object mapping hour->share.")
    curve = {int(k): float(v) for k, v in parsed.items()}
    if any(not (0 <= h <= 23) for h in curve) or any(v < 0.0 for v in curve.values()):
        raise ValueError("Hourly curve hours must be 0..23 and shares must be non-negative.")
    total = sum(curve.values())
    if total <= 0.0:
        raise ValueError("Hourly curve shares must sum to > 0.")
    return {h: v / total for h, v in sorted(curve.items())}


def cumulative_assumed_share_by_now(
    now_local: datetime,
    curve: dict[int, float] | None = None,
) -> float:
    """Return assumed cumulative share (0.0..1.0) elapsed by ``now_local`` (linear within current hour)."""
    c = curve if curve is not None else get_assumed_hourly_curve()
    cur_h = now_local.hour
    cur_frac = now_local.minute / 60.0
    cum = 0.0
    for h in sorted(c):
        share = float(c[h])
        if h < cur_h:
            cum += share
        elif h == cur_h:
            cum += share * cur_frac
    return max(0.0, min(1.0, round(cum, 4)))


def compute_sales_progress(
    *,
    outlet_id: str,
    real_rows_today: list[dict[str, Any]],
    real_order_count_today: int,
    open_orders_count: int,
    open_orders_units: int,
    forecast_units_p50: float,
    forecast_revenue_p50_inr: float,
    forecast_units_p10: float = 0.0,
    forecast_units_p90: float = 0.0,
    sale_date: str | None = None,
    now_utc: datetime | None = None,
    tz_name: str | None = None,
    hourly_curve: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Compare today's real served/billed QR orders against today's full-day forecast."""
    tz_label = get_business_tz_name(tz_name)
    tz = ZoneInfo(tz_label)
    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_local = now.astimezone(tz)
    date_str = sale_date or now_local.date().isoformat()

    sold_units = int(sum(int(r["qty_sold"]) for r in real_rows_today))
    sold_net_rev = round(sum(float(r["net_revenue_inr"]) for r in real_rows_today), 2)
    sold_gross_rev = round(sum(float(r["gross_revenue_inr"]) for r in real_rows_today), 2)
    sold_disc = round(sum(float(r["discount_inr"]) for r in real_rows_today), 2)

    fc_units = max(0.0, float(forecast_units_p50))
    fc_rev = max(0.0, float(forecast_revenue_p50_inr))

    pct_units = round(100.0 * sold_units / fc_units, 1) if fc_units > 0 else None
    pct_rev = round(100.0 * sold_net_rev / fc_rev, 1) if fc_rev > 0 else None

    # Mandatory rule: HIDE the hourly pace note entirely until at least 1 real served/billed order exists today!
    has_orders_today = int(real_order_count_today) > 0 and sold_units > 0
    curve = hourly_curve if hourly_curve is not None else get_assumed_hourly_curve()

    show_pace = False
    assumed_pace_pct: float | None = None
    expected_units_by_now: float | None = None
    pace_note: str | None = None

    if has_orders_today:
        cum_share = cumulative_assumed_share_by_now(now_local, curve)
        assumed_pace_pct = round(cum_share * 100.0, 1)
        expected_units_by_now = round(fc_units * cum_share, 1)
        show_pace = True
        hhmm = now_local.strftime("%H:%M")
        if expected_units_by_now <= 0.0:
            pace_note = (
                f"Assumed hourly pace at {hhmm} {tz_label}: outside configured service hours "
                "(assumed curve, not learned from hourly data; no cause is claimed)."
            )
        else:
            ratio = sold_units / expected_units_by_now
            if ratio >= 1.10:
                status_word = "ahead of"
            elif ratio <= 0.90:
                status_word = "behind"
            else:
                status_word = "close to"
            pace_note = (
                f"At {hhmm} {tz_label}, sold so far ({sold_units} plates) is {status_word} the "
                f"assumed hourly pace (~{expected_units_by_now:.1f} plates, {assumed_pace_pct:.0f}% of full-day forecast). "
                "Hourly curve is an assumption (historical data is daily-only); no cause is claimed."
            )

    return {
        "outlet_id": outlet_id,
        "sale_date": date_str,
        "timezone": tz_label,
        "data_source": "real_qr_orders",
        "is_synthetic": False,
        "sold_units_so_far": sold_units,
        "sold_gross_revenue_inr": sold_gross_rev,
        "sold_discount_inr": sold_disc,
        "sold_net_revenue_inr": sold_net_rev,
        "real_order_count_today": int(real_order_count_today),
        "open_orders_count": int(open_orders_count),
        "open_orders_units": int(open_orders_units),
        "forecast_units_p50": round(fc_units, 1),
        "forecast_units_p10": round(float(forecast_units_p10), 1),
        "forecast_units_p90": round(float(forecast_units_p90), 1),
        "forecast_revenue_p50_inr": round(fc_rev, 2),
        "pct_of_full_day_units": pct_units,
        "pct_of_full_day_revenue": pct_rev,
        "show_pace": show_pace,
        "assumed_pace_pct_by_now": assumed_pace_pct,
        "expected_units_by_now_assumed": expected_units_by_now,
        "pace_note": pace_note,
        "curve_is_assumed": True,
        "curve_hours": f"{min(curve):02d}:00–{max(curve) + 1:02d}:00",
        "note": (
            "Counts served and billed real QR orders placed today (by order creation date in "
            f"{tz_label}). Excludes cancelled and unserved in-kitchen orders. Never mixed silently with synthetic data."
        ),
    }
