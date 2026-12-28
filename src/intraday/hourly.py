"""Hourly real-order comparison, cumulative overdispersed-Poisson bands, outlier detection, and bounded nowcast.

KEY DESIGN RULES:
- Outlier detection runs strictly on the **OUTLET TOTAL** (never per-dish, which is too noisy).
- Evaluates **COMPLETED hours only** (never a partial/in-progress hour).
- Compares **cumulative actual vs cumulative expected** so a single quiet hour does not trigger.
- Cumulative band combines **daily forecast uncertainty** and **hourly overdispersed Poisson count noise**
  (NOT naive ``daily_p10_p90 * hourly_share``).
- Orders outside assumed service hours (default 10:00–22:00) are handled cleanly without error.
- Never modifies the trained LightGBM model. Never claims a cause for demand changes.
"""

from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from src.intraday.config import DEFAULT_CONFIG, IntradayConfig, default_assumed_curve
from src.orders.sales_progress import get_business_tz_name
from src.orders.store import CustomerOrderStore


def compute_cumulative_band(
    *,
    day_p50: float,
    day_p10: float,
    day_p90: float,
    share: float,
    cfg: IntradayConfig = DEFAULT_CONFIG,
) -> tuple[float, float, float]:
    """Return ``(expected, low, high)`` combining daily uncertainty + overdispersed Poisson count noise."""
    s = max(0.0, min(1.0, float(share)))
    mu = max(0.0, float(day_p50) * s)
    z = cfg.band_z
    sigma_day = max(0.0, (float(day_p90) - float(day_p10)) / (2.0 * z)) if z > 0 else 0.0
    var_day = (s * sigma_day) ** 2
    var_count = cfg.overdispersion_phi * mu
    sd = math.sqrt(var_day + var_count)
    low = max(0.0, mu - z * sd)
    high = mu + z * sd
    return round(mu, 2), round(low, 2), round(high, 2)


def load_hourly_curve_for_outlet(
    *,
    order_store: CustomerOrderStore,
    outlet_id: str,
    before_date: str,
    tz_name: str | None = None,
    cfg: IntradayConfig = DEFAULT_CONFIG,
) -> tuple[dict[int, float], str, int]:
    """Learn intraday share curve from prior completed real QR days when >= min threshold; else assumed."""
    tz = ZoneInfo(get_business_tz_name(tz_name))
    hours = list(range(cfg.service_open_hour, cfg.service_close_hour))
    daily_totals: dict[str, dict[int, float]] = defaultdict(lambda: defaultdict(float))

    with sqlite3.connect(order_store.sqlite_path) as conn:
        conn.row_factory = sqlite3.Row  # read-only query over real served/billed orders
        rows = conn.execute(
            """
            SELECT o.created_at_utc, SUM(i.qty) AS qty
            FROM customer_orders o
            JOIN customer_order_items i ON i.order_id = o.order_id
            WHERE o.outlet_id = ? AND o.status IN ('served', 'billed')
            GROUP BY o.order_id
            """,
            (str(outlet_id).strip().upper(),),
        ).fetchall()

    for r in rows:
        dt = datetime.fromisoformat(str(r["created_at_utc"]).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        loc = dt.astimezone(tz)
        d_str = loc.date().isoformat()
        if d_str >= before_date:
            continue
        if cfg.service_open_hour <= loc.hour < cfg.service_close_hour:
            daily_totals[d_str][loc.hour] += float(r["qty"] or 0)

    valid_days = [d for d, hmap in daily_totals.items() if sum(hmap.values()) > 0]
    if len(valid_days) < cfg.min_real_days_for_learned_curve:
        return default_assumed_curve(), "assumed", len(valid_days)

    share_sums = {h: 0.0 for h in hours}
    for d in valid_days:
        tot = sum(daily_totals[d].values())
        for h in hours:
            share_sums[h] += daily_totals[d].get(h, 0.0) / tot
    n = float(len(valid_days))
    curve = {h: share_sums[h] / n for h in hours}
    c_tot = sum(curve.values())
    if c_tot <= 0:
        return default_assumed_curve(), "assumed", len(valid_days)
    return {h: curve[h] / c_tot for h in hours}, "learned_from_real_orders", len(valid_days)


def load_today_real_hourly_orders(
    *,
    order_store: CustomerOrderStore,
    outlet_id: str,
    sale_date: str,
    tz_name: str | None = None,
) -> tuple[dict[int, float], dict[int, float], dict[tuple[str, int], float], int]:
    """Read real served/billed QR orders for ``sale_date`` grouped by local hour (never mixes demo)."""
    tz = ZoneInfo(get_business_tz_name(tz_name))
    hour_units: dict[int, float] = defaultdict(float)
    hour_rev: dict[int, float] = defaultdict(float)
    dish_hour_units: dict[tuple[str, int], float] = defaultdict(float)
    order_count = 0

    with sqlite3.connect(order_store.sqlite_path) as conn:
        conn.row_factory = sqlite3.Row
        orders = conn.execute(
            """
            SELECT order_id, created_at_utc, subtotal_inr, discount_inr
            FROM customer_orders
            WHERE outlet_id = ? AND status IN ('served', 'billed')
            """,
            (str(outlet_id).strip().upper(),),
        ).fetchall()
        items_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if orders:
            ids = [str(o["order_id"]) for o in orders]
            placeholders = ",".join("?" for _ in ids)
            for it in conn.execute(
                f"SELECT order_id, menu_item_id, qty, line_total_inr FROM customer_order_items WHERE order_id IN ({placeholders})",
                ids,
            ).fetchall():
                items_by_order[str(it["order_id"])].append(dict(it))

    for o in orders:
        dt = datetime.fromisoformat(str(o["created_at_utc"]).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        loc = dt.astimezone(tz)
        if loc.date().isoformat() != sale_date:
            continue
        order_count += 1
        h = loc.hour
        net_rev = max(0.0, float(o["subtotal_inr"] or 0.0) - float(o["discount_inr"] or 0.0))
        hour_rev[h] += net_rev
        for it in items_by_order.get(str(o["order_id"]), []):
            q = float(it["qty"] or 0.0)
            hour_units[h] += q
            dish_hour_units[(str(it["menu_item_id"]), h)] += q

    return dict(hour_units), dict(hour_rev), dict(dish_hour_units), order_count


def evaluate_intraday_series(
    *,
    day_p50: float,
    day_p10: float,
    day_p90: float,
    hour_units: dict[int, float],
    order_count: int,
    curve: dict[int, float],
    last_completed_hour: int | None,
    hour_rev: dict[int, float] | None = None,
    cfg: IntradayConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Run outlet-total cumulative outlier detection over COMPLETED hours only + bounded correction."""
    h_rev = hour_rev or {}
    service_hours = list(range(cfg.service_open_hour, cfg.service_close_hour))

    # Track orders outside assumed service hours separately (never raise/divide by zero!)
    outside_units = round(sum(float(q) for h, q in hour_units.items() if h < cfg.service_open_hour or h >= cfg.service_close_hour), 2)
    outside_rev = round(sum(float(r) for h, r in h_rev.items() if h < cfg.service_open_hour or h >= cfg.service_close_hour), 2)
    outside_hours = sorted(h for h in hour_units if (h < cfg.service_open_hour or h >= cfg.service_close_hour) and hour_units[h] > 0)

    hourly_rows: list[dict[str, Any]] = []
    cum_share = 0.0
    cum_actual = 0.0
    completed_hours = 0
    elapsed_share = 0.0
    actual_in_completed = 0.0
    expected_in_completed = 0.0

    consec_above = 0
    consec_below = 0
    flagged_direction: str | None = None
    flagged_at_hour: int | None = None
    consecutive_hit = 0

    for h in service_hours:
        share = float(curve.get(h, 0.0))
        cum_share = min(1.0, cum_share + share)
        act_h = float(hour_units.get(h, 0.0))
        is_completed = last_completed_hour is not None and h <= last_completed_hour

        exp_h, low_h, high_h = compute_cumulative_band(
            day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, share=share, cfg=cfg
        )
        cum_exp, cum_low, cum_high = compute_cumulative_band(
            day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, share=cum_share, cfg=cfg
        )

        dir_h: str | None = None
        cum_miss_pct: float | None = None
        if is_completed:
            completed_hours += 1
            cum_actual += act_h
            actual_in_completed = cum_actual
            expected_in_completed = cum_exp
            elapsed_share = cum_share
            if cum_exp > 0:
                cum_miss_pct = round(100.0 * (cum_actual - cum_exp) / cum_exp, 2)

            pct_ok = cum_exp >= cfg.min_expected_for_pct_check
            above_band = cum_actual > cum_high
            below_band = cum_actual < cum_low
            above_pct = pct_ok and ((cum_actual - cum_exp) / cum_exp > cfg.outlier_pct_threshold)
            below_pct = pct_ok and ((cum_exp - cum_actual) / cum_exp > cfg.outlier_pct_threshold)

            if above_band or above_pct:
                dir_h = "above"
                consec_above += 1
                consec_below = 0
            elif below_band or below_pct:
                dir_h = "below"
                consec_below += 1
                consec_above = 0
            else:
                consec_above = 0
                consec_below = 0

            if flagged_direction is None:
                if consec_above >= cfg.consecutive_hours_required:
                    flagged_direction = "above"
                    flagged_at_hour = h
                    consecutive_hit = consec_above
                elif consec_below >= cfg.consecutive_hours_required:
                    flagged_direction = "below"
                    flagged_at_hour = h
                    consecutive_hit = consec_below
            elif dir_h == flagged_direction:
                consecutive_hit = max(consec_above, consec_below)
        else:
            # Never evaluate partial or future hours!
            pass

        hourly_rows.append({
            "hour": h,
            "label": f"{h:02d}:00",
            "share": round(share, 4),
            "completed": is_completed,
            "actual_units": round(act_h, 2) if is_completed else None,
            "expected_units": exp_h,
            "band_low_units": low_h,
            "band_high_units": high_h,
            "cum_actual_units": round(cum_actual, 2) if is_completed else None,
            "cum_expected_units": cum_exp,
            "cum_band_low_units": cum_low,
            "cum_band_high_units": cum_high,
            "cum_miss_pct": cum_miss_pct,
            "off_track_direction": dir_h,
            "outlier_triggered_here": (flagged_at_hour == h),
        })

    # If zero orders have arrived at all, do NOT cry "Outlier (below) -100%" or slash the morning plan.
    no_orders_logged = order_count == 0 and actual_in_completed <= 0.0
    if no_orders_logged:
        is_outlier = False
        flagged_direction = None
        flagged_at_hour = None
        consecutive_hit = 0
    else:
        is_outlier = flagged_direction is not None
    final_miss_pct = (
        round(100.0 * (actual_in_completed - expected_in_completed) / expected_in_completed, 2)
        if expected_in_completed > 0 and completed_hours > 0 and not no_orders_logged
        else 0.0
    )

    # Bounded empirical-Bayes shrunk correction on rest-of-day forecast ONLY
    total_actual_so_far = round(actual_in_completed + outside_units, 2)
    morning_remaining = max(0.0, float(day_p50) - expected_in_completed)
    raw_ratio = (actual_in_completed / expected_in_completed) if expected_in_completed > 0 and completed_hours > 0 else 1.0
    k = cfg.shrinkage_prior_share

    if completed_hours == 0 or expected_in_completed <= 0:
        shrunk_mult = 1.0
    else:
        unclipped = (elapsed_share * raw_ratio + k * 1.0) / (elapsed_share + k)
        shrunk_mult = max(cfg.correction_min, min(cfg.correction_max, unclipped))

    # Only apply revision when an outlier is active; otherwise keep morning plan intact
    applied_mult = round(shrunk_mult, 4) if is_outlier else 1.0
    new_remaining = round(morning_remaining * applied_mult, 2)
    new_day_p50 = (
        round(total_actual_so_far + new_remaining, 2)
        if completed_hours > 0 and not no_orders_logged
        else round(float(day_p50), 2)
    )

    # Confidence level from completed hours, elapsed share, and order count
    if no_orders_logged:
        confidence = "low"
        confidence_reason = "No served/billed orders logged yet for completed hours — keeping the morning plan unchanged."
    elif (
        completed_hours < cfg.low_conf_min_completed_hours
        or elapsed_share < cfg.low_conf_min_elapsed_share
        or order_count < cfg.low_conf_min_orders
    ):
        confidence = "low"
        confidence_reason = "Little completed-hour data so far — correction stays strongly shrunk toward 1.0 (close to morning plan)."
    elif elapsed_share >= cfg.high_conf_min_elapsed_share and order_count >= cfg.high_conf_min_orders:
        confidence = "high"
        confidence_reason = "Substantial completed-hour share and order volume available."
    else:
        confidence = "medium"
        confidence_reason = "Moderate completed-hour volume; correction is shrunk toward the morning forecast."

    return {
        "completed_hours": completed_hours,
        "last_completed_hour": last_completed_hour,
        "elapsed_share": round(elapsed_share, 4),
        "actual_so_far_service_hours": round(actual_in_completed, 2),
        "outside_service_hours_units": outside_units,
        "outside_service_hours_revenue_inr": outside_rev,
        "outside_service_hours": outside_hours,
        "total_actual_so_far": total_actual_so_far,
        "expected_so_far": round(expected_in_completed, 2),
        "miss_pct": final_miss_pct,
        "is_outlier": is_outlier,
        "outlier_direction": flagged_direction,
        "flagged_at_hour": flagged_at_hour,
        "consecutive_off_track_hours": consecutive_hit,
        "raw_ratio": round(raw_ratio, 4),
        "shrunk_multiplier_uncapped_flag": round(shrunk_mult, 4),
        "applied_multiplier": applied_mult,
        "morning_day_forecast_p50": round(float(day_p50), 2),
        "morning_day_forecast_p10": round(float(day_p10), 2),
        "morning_day_forecast_p90": round(float(day_p90), 2),
        "morning_remaining_units": round(morning_remaining, 2),
        "revised_remaining_units": new_remaining,
        "revised_day_forecast_p50": new_day_p50,
        "confidence": confidence,
        "confidence_reason": confidence_reason,
        "formula": (
            f"clip(({elapsed_share:.3f} × {raw_ratio:.3f} + {k:.2f} × 1.0) / "
            f"({elapsed_share:.3f} + {k:.2f}), {cfg.correction_min:.2f}, {cfg.correction_max:.2f}) = {shrunk_mult:.3f}"
        ),
        "hourly": hourly_rows,
    }
