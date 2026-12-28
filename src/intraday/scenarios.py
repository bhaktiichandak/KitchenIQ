"""Phase 1b Scenario-Based Noon View builder (read-only, zero LLM math).

Whenever >= 2 completed service hours exist with orders logged, presents TWO equal-prominence
scenarios side by side:
  1. ``back_to_normal`` — morning forecast for the remaining hours.
  2. ``pace_continues`` — shrunk rest-of-day correction (**ASSUMPTION, NOT a forecast**).

Neither scenario mutates the plan, stock, orders, or trained model.
Costly actions (expiry offers, emergency transfers, urgent purchases) are gated behind the
frozen 6h hard alert (``a_current_consec6_or``) OR an explicit manager-choice toggle.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src import config
from src.intraday.config import DEFAULT_CONFIG, IntradayConfig
from src.intraday.hourly import compute_cumulative_band
from src.intraday.noon_preregister_config import (
    DEFAULT_NO_WINNER_DISPLAY,
    SAME_DAY_UNMODELLED_NOTE,
    SOFT_VIEW_DEFAULT_SHRINKAGE_K,
    SOFT_VIEW_MIN_COMPLETED_HOURS,
)

PHASE1B_EVAL_PATH: Path = config.PROJECT_ROOT / "reports" / "intraday" / "phase1b_noon_eval.json"

NOON_HONESTY_NOTE: str = (
    "Detection and correction are limited within one day. "
    "Results are on synthetic data and are best-case. "
    "No cause is claimed for demand changes. "
    "No real QR orders have been tested."
)


def load_noon_display_policy(eval_path: Path = PHASE1B_EVAL_PATH) -> dict[str, Any]:
    """Read the pre-registered Seed A decision outcome without modifying any frozen rule."""
    if not eval_path.exists():
        return {
            "display_mode": DEFAULT_NO_WINNER_DISPLAY,
            "selected_candidate_id": None,
            "shrinkage_k": SOFT_VIEW_DEFAULT_SHRINKAGE_K,
            "source": "default_fallback_no_eval_file",
        }
    try:
        data = json.loads(eval_path.read_text(encoding="utf-8"))
        dec = data.get("decision_outcome") or {}
        mode = str(dec.get("default_display_mode") or DEFAULT_NO_WINNER_DISPLAY)
        winner_id = dec.get("selected_on_seed_a")
        k = SOFT_VIEW_DEFAULT_SHRINKAGE_K
        if winner_id:
            cand = (data.get("seed_a_calibrate") or {}).get("candidates", {}).get(winner_id, {})
            k = float((cand.get("candidate") or {}).get("shrinkage_k", SOFT_VIEW_DEFAULT_SHRINKAGE_K))
        return {
            "display_mode": mode,
            "selected_candidate_id": winner_id,
            "shrinkage_k": k,
            "source": "phase1b_noon_eval.json",
        }
    except Exception:
        return {
            "display_mode": DEFAULT_NO_WINNER_DISPLAY,
            "selected_candidate_id": None,
            "shrinkage_k": SOFT_VIEW_DEFAULT_SHRINKAGE_K,
            "source": "default_fallback_read_error",
        }


def _estimate_runout_hour_local(
    *,
    usable_qty: float,
    remaining_hours: list[int],
    curve: dict[int, float],
    remaining_share_total: float,
    ing_need_remaining: float,
) -> int | None:
    if remaining_share_total <= 0 or ing_need_remaining <= 0:
        return None
    if usable_qty <= 0:
        return remaining_hours[0] if remaining_hours else None
    cum_need = 0.0
    for h in remaining_hours:
        cum_need += ing_need_remaining * (float(curve.get(h, 0.0)) / remaining_share_total)
        if cum_need > usable_qty:
            return h
    return None


def _build_scenario_shortages(
    *,
    ing_need_map: dict[str, float],
    bal_map: dict[str, dict[str, Any]],
    ing_meta: dict[str, dict[str, Any]],
    primary_lt: dict[str, tuple[str, float]],
    rem_hours: list[int],
    rem_share_total: float,
    curve: dict[int, float],
    stock_loaded: bool,
) -> list[dict[str, Any]]:
    if not stock_loaded:
        return []
    remaining_hours_today = len(rem_hours)
    rows: list[dict[str, Any]] = []
    for iid in sorted(ing_need_map.keys()):
        if iid not in ing_meta:
            continue
        need = round(float(ing_need_map[iid]), 3)
        b = bal_map.get(iid)
        usable = max(0.0, float(b["estimated_stock_qty"])) if b else 0.0
        runout_h = _estimate_runout_hour_local(
            usable_qty=usable,
            remaining_hours=rem_hours,
            curve=curve,
            remaining_share_total=rem_share_total,
            ing_need_remaining=need,
        )
        if runout_h is not None or usable < need:
            gap = round(max(0.0, need - usable), 3)
            sup_id, lt_days = primary_lt.get(iid, ("N/A", 1.5))
            can_arrive_today = (lt_days * 24.0) <= float(remaining_hours_today)
            rows.append({
                "ingredient_id": iid,
                "ingredient_name": str(ing_meta[iid]["ingredient_name"]),
                "unit": str(ing_meta[iid]["unit"]),
                "usable_stock_qty": round(usable, 3),
                "remaining_need": need,
                "shortfall_qty": gap,
                "estimated_runout_hour": f"{runout_h:02d}:00" if runout_h is not None else None,
                "primary_supplier_id": sup_id,
                "lead_time_days": lt_days,
                "can_arrive_today": can_arrive_today,
                "same_day_note": None if can_arrive_today else SAME_DAY_UNMODELLED_NOTE,
            })
    rows.sort(key=lambda x: (x["estimated_runout_hour"] or "99:99", -x["shortfall_qty"]))
    return rows


def build_noon_scenarios(
    *,
    eval_res: dict[str, Any],
    day_df_records: list[dict[str, Any]],
    dish_hour_units: dict[tuple[str, int], float],
    recipes_rows: list[tuple[str, str, float]],
    bal_map: dict[str, dict[str, Any]],
    ing_meta: dict[str, dict[str, Any]],
    primary_lt: dict[str, tuple[str, float]],
    rem_hours: list[int],
    rem_share_total: float,
    curve: dict[int, float],
    stock_loaded: bool,
    order_count: int,
    last_completed_hour: int | None,
    urgent_order_drafts: list[dict[str, Any]],
    expiry_offer_suggestions: list[dict[str, Any]],
    emergency_transfer_suggestions: list[dict[str, Any]],
    cfg: IntradayConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Build equal-prominence 'back_to_normal' vs 'pace_continues' noon scenarios payload."""
    policy = load_noon_display_policy()
    completed_hours = int(eval_res.get("completed_hours") or 0)
    elapsed_share = float(eval_res.get("elapsed_share") or 0.0)
    actual_so_far = float(eval_res.get("actual_so_far_service_hours") or 0.0)
    outside_units = float(eval_res.get("outside_service_hours_units") or 0.0)
    total_actual_so_far = round(actual_so_far + outside_units, 2)
    day_p50 = float(eval_res.get("morning_day_forecast_p50") or 0.0)
    day_p10 = float(eval_res.get("morning_day_forecast_p10") or 0.0)
    day_p90 = float(eval_res.get("morning_day_forecast_p90") or 0.0)
    morning_rem = float(eval_res.get("morning_remaining_units") or 0.0)
    raw_ratio = float(eval_res.get("raw_ratio") or 1.0)
    hard_alert_active = bool(eval_res.get("is_outlier"))

    active = (completed_hours >= SOFT_VIEW_MIN_COMPLETED_HOURS) and (order_count > 0)
    k = float(policy["shrinkage_k"])
    unclipped = (elapsed_share * raw_ratio + k * 1.0) / (elapsed_share + k) if (elapsed_share + k) > 0 else 1.0
    pace_mult = round(max(cfg.correction_min, min(cfg.correction_max, unclipped)), 4) if active else 1.0
    pace_rem = round(morning_rem * pace_mult, 2)

    # Remaining 80% uncertainty band for both scenarios (scaled around remaining forecast)
    rem_exp_b, rem_lo_b, rem_hi_b = compute_cumulative_band(
        day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, share=rem_share_total, cfg=cfg
    )
    rem_exp_p, rem_lo_p, rem_hi_p = compute_cumulative_band(
        day_p50=day_p50 * pace_mult,
        day_p10=day_p10 * pace_mult,
        day_p90=day_p90 * pace_mult,
        share=rem_share_total,
        cfg=cfg,
    )

    # Per-dish remaining prep under both scenarios
    morn_dish_rem: dict[str, float] = {}
    pace_dish_rem: dict[str, float] = {}
    morn_prep: list[dict[str, Any]] = []
    pace_prep: list[dict[str, Any]] = []
    for r in day_df_records:
        mid = str(r["menu_item_id"])
        mname = str(r["menu_item_name"])
        d_p50 = float(r["p50"])
        m_rem = round(d_p50 * rem_share_total, 1)
        if active:
            dish_act = sum(
                q for (m_k, h_k), q in dish_hour_units.items()
                if m_k == mid and (last_completed_hour is not None and h_k <= last_completed_hour)
            )
            dish_exp = d_p50 * elapsed_share
            dish_ratio = (dish_act / dish_exp) if dish_exp >= 1.0 else pace_mult
            w = cfg.dish_extra_shrinkage_weight
            dm = max(cfg.correction_min, min(cfg.correction_max, (elapsed_share * dish_ratio + w * pace_mult) / (elapsed_share + w)))
            p_rem = round(m_rem * dm, 1)
        else:
            dm = 1.0
            p_rem = m_rem
        morn_dish_rem[mid] = m_rem
        pace_dish_rem[mid] = p_rem
        morn_prep.append({"menu_item_id": mid, "menu_item_name": mname, "remaining_plates": m_rem})
        pace_prep.append({
            "menu_item_id": mid,
            "menu_item_name": mname,
            "remaining_plates": p_rem,
            "delta_vs_morning": round(p_rem - m_rem, 1),
            "dish_multiplier": round(dm, 3),
        })

    morn_prep.sort(key=lambda x: -x["remaining_plates"])
    pace_prep.sort(key=lambda x: (-abs(x["delta_vs_morning"]), -x["remaining_plates"]))

    ing_morn: dict[str, float] = {}
    ing_pace: dict[str, float] = {}
    for mid, iid, q_ps in recipes_rows:
        ing_morn[iid] = ing_morn.get(iid, 0.0) + morn_dish_rem.get(mid, 0.0) * q_ps
        ing_pace[iid] = ing_pace.get(iid, 0.0) + pace_dish_rem.get(mid, 0.0) * q_ps

    shortages_morn = _build_scenario_shortages(
        ing_need_map=ing_morn, bal_map=bal_map, ing_meta=ing_meta, primary_lt=primary_lt,
        rem_hours=rem_hours, rem_share_total=rem_share_total, curve=curve, stock_loaded=stock_loaded,
    )
    shortages_pace = _build_scenario_shortages(
        ing_need_map=ing_pace, bal_map=bal_map, ing_meta=ing_meta, primary_lt=primary_lt,
        rem_hours=rem_hours, rem_share_total=rem_share_total, curve=curve, stock_loaded=stock_loaded,
    )

    # Low-regret suggestions allowed in soft view (never execute or change stock/orders)
    low_regret: list[dict[str, Any]] = []
    if active and (shortages_pace or shortages_morn):
        seen_names = list(dict.fromkeys([s["ingredient_name"] for s in (shortages_pace + shortages_morn)[:4]]))
        low_regret.append({
            "action_type": "check_stock",
            "title": "Check physical stock count",
            "detail": f"Verify on-hand quantity for: {', '.join(seen_names)}.",
            "risk_level": "low_regret",
        })
        low_regret.append({
            "action_type": "prepare_draft_order",
            "title": "Prepare a draft supplier order (no send)",
            "detail": "Draft only in Orders for tomorrow's replenishment. Manager approval is still required before sending.",
            "risk_level": "low_regret",
        })

    # Same-day feasibility check count across both scenarios
    any_cannot_arrive = any(not s["can_arrive_today"] for s in (shortages_morn + shortages_pace))

    # Gated costly actions — ONLY surfaced by default when hard alert (6h) has fired!
    # Frontend may reveal them under an explicit "Show costly options (manager choice)" toggle.
    costly_count = len(expiry_offer_suggestions) + len(emergency_transfer_suggestions) + len(urgent_order_drafts)

    return {
        "active": active,
        "inactive_reason": (
            None
            if active
            else (
                "No served/billed orders logged yet."
                if order_count == 0
                else f"Needs at least {SOFT_VIEW_MIN_COMPLETED_HOURS} completed service hours (currently {completed_hours})."
            )
        ),
        "display_mode": policy["display_mode"],
        "selected_candidate_id": policy["selected_candidate_id"],
        "hard_alert_active": hard_alert_active,
        "hard_alert_rule": f"a_current_consec6_or ({cfg.consecutive_hours_required} consecutive completed hours)",
        "shrinkage_k": k,
        "formula": (
            f"clip(({elapsed_share:.3f} × {raw_ratio:.3f} + {k:.2f} × 1.0) / "
            f"({elapsed_share:.3f} + {k:.2f}), {cfg.correction_min:.2f}, {cfg.correction_max:.2f}) = {pace_mult:.3f}"
        ),
        "back_to_normal": {
            "label": "Back to Normal",
            "badge": "Morning forecast",
            "is_assumption": False,
            "multiplier": 1.0,
            "remaining_units": round(morning_rem, 2),
            "remaining_band_low": rem_lo_b,
            "remaining_band_high": rem_hi_b,
            "day_total_p50": round(total_actual_so_far + morning_rem, 2) if active else round(day_p50, 2),
            "prep_rows": morn_prep[:8],
            "shortages_count": len(shortages_morn),
            "shortages": shortages_morn[:8],
        },
        "pace_continues": {
            "label": "Pace Continues",
            "badge": "ASSUMPTION — NOT a forecast",
            "is_assumption": True,
            "assumption_note": "Assumes the current shrunk pace continues unchanged for the rest of the day. Not a trained model forecast.",
            "multiplier": pace_mult,
            "remaining_units": pace_rem,
            "remaining_band_low": rem_lo_p,
            "remaining_band_high": rem_hi_p,
            "day_total_p50": round(total_actual_so_far + pace_rem, 2) if active else round(day_p50, 2),
            "prep_rows": pace_prep[:8],
            "shortages_count": len(shortages_pace),
            "shortages": shortages_pace[:8],
        },
        "low_regret_suggestions": low_regret,
        "costly_actions_unlocked_by_hard_alert": hard_alert_active,
        "costly_actions_count": costly_count,
        "costly_actions_gate_reason": (
            None
            if hard_alert_active
            else "Costly actions (expiry offers, emergency transfers, urgent purchases) are hidden until the 6-hour hard alert fires, unless a manager chooses to review them."
        ),
        "same_day_supply_infeasible": any_cannot_arrive,
        "same_day_unmodelled_note": SAME_DAY_UNMODELLED_NOTE,
        "honesty_note": NOON_HONESTY_NOTE,
    }
