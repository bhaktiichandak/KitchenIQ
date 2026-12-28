"""Critical-ratio (newsvendor) prep suggestion with strict [P10, P90] clipping and shelf-life cap.

NEVER extrapolates below P10 or above P90. Shows complete arithmetic on every dish.
Does NOT modify the frozen ``baseline_sS`` ordering policy.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from src import config
from src.io_utils import read_csv_safe
from src.uncertainty.config import DEFAULT_UNCERTAINTY_CONFIG, UncertaintyConfig


def interpolate_quantile_clipped(
    *,
    q: float,
    p10: float,
    p50: float,
    p90: float,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> tuple[float, float, bool, str | None]:
    """Piecewise linear quantile interpolation strictly clipped to ``[0.10, 0.90]`` (ZERO extrapolation)."""
    clipped = False
    clip_reason: str | None = None
    if q < cfg.min_quantile:
        q_eff = cfg.min_quantile
        clipped = True
        clip_reason = "below_p10_clipped_no_extrapolation"
    elif q > cfg.max_quantile:
        q_eff = cfg.max_quantile
        clipped = True
        clip_reason = "above_p90_clipped_no_extrapolation"
    else:
        q_eff = float(q)

    lo = float(p10)
    mid = max(lo, float(p50))
    hi = max(mid, float(p90))
    if q_eff <= 0.50:
        frac = (q_eff - 0.10) / 0.40
        val = lo + frac * (mid - lo)
    else:
        frac = (q_eff - 0.50) / 0.40
        val = mid + frac * (hi - mid)
    return round(max(0.0, val), 2), round(q_eff, 4), clipped, clip_reason


def compute_dish_cost_and_shelf_life() -> dict[str, dict[str, Any]]:
    """Compute synthetic recipe cost and limiting raw-ingredient shelf life L_m per menu_item_id."""
    recipes = read_csv_safe(config.RECIPES_CSV)
    ings = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    cost_map = {str(r.ingredient_id): float(r.default_unit_cost) for r in ings.itertuples(index=False)}
    shelf_map = {str(r.ingredient_id): int(r.shelf_life_days) for r in ings.itertuples(index=False)}

    out: dict[str, dict[str, Any]] = {}
    for mid, grp in recipes.groupby("menu_item_id"):
        rcost = 0.0
        min_shelf = 999
        limiting_iid = ""
        for r in grp.itertuples(index=False):
            iid = str(r.ingredient_id)
            rcost += float(r.qty_per_serving) * cost_map.get(iid, 0.0)
            sl = shelf_map.get(iid, 999)
            if sl < min_shelf:
                min_shelf = sl
                limiting_iid = iid
        out[str(mid)] = {
            "recipe_cost_inr": round(rcost, 2),
            "limiting_shelf_life_days": int(min_shelf if min_shelf < 999 else 7),
            "limiting_ingredient_id": limiting_iid,
        }
    return out


def compute_critical_ratio_suggestion(
    *,
    menu_item_id: str,
    menu_item_name: str,
    regular_price_inr: float,
    recipe_cost_inr: float,
    p10: float,
    p50: float,
    p90: float,
    limiting_shelf_life_days: int,
    salvage_fraction: float | None = None,
    apply_shelf_life_cap: bool = True,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> dict[str, Any]:
    """Compute one dish's critical-ratio prep suggestion with clipping and shelf-life cap."""
    salv = cfg.default_salvage_fraction if salvage_fraction is None else float(salvage_fraction)
    price = max(0.0, float(regular_price_inr))
    rcost = max(0.0, float(recipe_cost_inr))
    unit_gm = max(0.0, price - rcost)
    cost_unsold = max(0.0, rcost * (1.0 - salv))
    denom = unit_gm + cost_unsold

    if denom <= 1e-9 or unit_gm <= 0.0:
        return {
            "status": "not_computable",
            "menu_item_id": menu_item_id,
            "menu_item_name": menu_item_name,
            "regular_price_inr": round(price, 2),
            "recipe_cost_inr": round(rcost, 2),
            "unit_gross_margin_inr": round(unit_gm, 2),
            "cost_of_unsold_inr": round(cost_unsold, 2),
            "raw_critical_ratio": None,
            "effective_quantile": None,
            "clipped": False,
            "clip_reason": None,
            "suggested_qty_uncapped": None,
            "shelf_life_cap_qty": None,
            "shelf_life_capped": False,
            "suggested_qty": None,
            "arithmetic": f"Refused: non-positive gross margin (price ₹{price:.2f}, recipe cost ₹{rcost:.2f}).",
        }

    raw_cr = unit_gm / denom
    qty_uncapped, q_eff, clipped, clip_reason = interpolate_quantile_clipped(
        q=raw_cr, p10=p10, p50=p50, p90=p90, cfg=cfg
    )
    cap_qty = round(max(0.0, float(limiting_shelf_life_days) * max(0.0, float(p50))), 2)
    shelf_capped = False
    final_qty = qty_uncapped
    if apply_shelf_life_cap and qty_uncapped > cap_qty:
        final_qty = cap_qty
        shelf_capped = True

    clip_txt = f" [CLIPPED to {q_eff:.2f}; no extrapolation]" if clipped else ""
    cap_txt = f" → capped at {cap_qty:.1f} (L={limiting_shelf_life_days}d × P50)" if shelf_capped else ""
    arith = (
        f"GM ₹{unit_gm:.2f} / (₹{unit_gm:.2f} + ₹{cost_unsold:.2f}) = {raw_cr:.3f}{clip_txt} "
        f"→ q={q_eff:.2f} on [P10={p10:.1f}, P50={p50:.1f}, P90={p90:.1f}] = {qty_uncapped:.1f} plates{cap_txt}."
    )
    return {
        "status": "proposed",
        "menu_item_id": menu_item_id,
        "menu_item_name": menu_item_name,
        "regular_price_inr": round(price, 2),
        "recipe_cost_inr": round(rcost, 2),
        "unit_gross_margin_inr": round(unit_gm, 2),
        "cost_of_unsold_inr": round(cost_unsold, 2),
        "salvage_fraction": round(salv, 2),
        "raw_critical_ratio": round(raw_cr, 4),
        "effective_quantile": q_eff,
        "clipped": clipped,
        "clip_reason": clip_reason,
        "p10": round(float(p10), 2),
        "p50": round(float(p50), 2),
        "p90": round(float(p90), 2),
        "limiting_shelf_life_days": int(limiting_shelf_life_days),
        "suggested_qty_uncapped": qty_uncapped,
        "shelf_life_cap_qty": cap_qty,
        "shelf_life_capped": shelf_capped,
        "suggested_qty": final_qty,
        "arithmetic": arith,
    }


def build_outlet_critical_ratio_plan(
    *,
    day_df: pd.DataFrame,
    salvage_fraction: float | None = None,
    apply_shelf_life_cap: bool = True,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> list[dict[str, Any]]:
    """Build critical-ratio prep suggestions for every dish in ``day_df``."""
    meta = compute_dish_cost_and_shelf_life()
    rows = []
    for r in day_df.itertuples(index=False):
        mid = str(r.menu_item_id)
        dm = meta.get(mid, {"recipe_cost_inr": 0.0, "limiting_shelf_life_days": 7})
        rows.append(
            compute_critical_ratio_suggestion(
                menu_item_id=mid,
                menu_item_name=str(r.menu_item_name),
                regular_price_inr=float(r.regular_price),
                recipe_cost_inr=float(dm["recipe_cost_inr"]),
                p10=float(r.p10),
                p50=float(r.p50),
                p90=float(r.p90),
                limiting_shelf_life_days=int(dm["limiting_shelf_life_days"]),
                salvage_fraction=salvage_fraction,
                apply_shelf_life_cap=apply_shelf_life_cap,
                cfg=cfg,
            )
        )
    rows.sort(key=lambda x: -float(x.get("p50") or 0.0))
    return rows
