"""Deterministic, read-only What-If simulation tools with explicit assumptions & pre-computed totals."""

from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger

MAX_DEMAND_PCT_MIN = -80.0
MAX_DEMAND_PCT_MAX = 200.0
POLICY_MAX_DISCOUNT_PCT = 25.0
DEFAULT_OFFER_SETUP_COST_INR = 250.0


def _load_forecast_for_outlet(outlet_id: str, mode: Literal["synthetic", "uploaded"]) -> tuple[pd.DataFrame, str]:
    src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
    fc_path = src_dir / "live_forecast_today.csv"
    if not fc_path.exists():
        raise FileNotFoundError(f"Live forecast file missing for mode='{mode}': {fc_path.name}")
    df = read_csv_safe(fc_path)
    sub = df.loc[df["outlet_id"].astype(str) == outlet_id].copy()
    for col in ("p10", "p50", "p90", "regular_price", "revenue_p10_inr", "revenue_p50_inr", "revenue_p90_inr"):
        sub[col] = sub[col].astype(float)
    return sub, f"{mode}:live_forecast_today.csv"


def _resolve_ingredient(query: str) -> dict[str, Any] | None:
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    q = (query or "").strip().lower()
    if not q:
        return None
    for r in ing.itertuples(index=False):
        if str(r.ingredient_id).lower() == q or str(r.ingredient_name).lower() == q:
            return r._asdict()
    for r in ing.itertuples(index=False):
        if q in str(r.ingredient_name).lower() or q in str(r.ingredient_id).lower():
            return r._asdict()
    return None


def _resolve_dish(fc_o: pd.DataFrame, query: str) -> dict[str, Any] | None:
    q = (query or "").strip().lower()
    if not q:
        return None
    uniq = fc_o[["menu_item_id", "menu_item_name", "regular_price"]].drop_duplicates()
    for r in uniq.itertuples(index=False):
        if str(r.menu_item_id).lower() == q or str(r.menu_item_name).lower() == q:
            return r._asdict()
    for r in uniq.itertuples(index=False):
        if q in str(r.menu_item_name).lower():
            return r._asdict()
    return None


def what_if_ingredient_unavailable(
    *,
    outlet_id: str,
    ingredient_query: str,
    days: int = 1,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
) -> dict[str, Any]:
    """Affected dishes, forecast plates/revenue at risk, and honest substitute availability check."""
    ing_row = _resolve_ingredient(ingredient_query)
    if ing_row is None:
        return {
            "found": False,
            "error": f"No ingredient matching '{ingredient_query}' was found in ingredients.csv.",
            "sources": ["data/simulated/ingredients.csv"],
        }
    n_days = max(1, min(7, int(days)))
    iid = str(ing_row["ingredient_id"])
    iname = str(ing_row["ingredient_name"])
    recipes = read_csv_safe(config.RECIPES_CSV)
    affected_mids = sorted(recipes.loc[recipes["ingredient_id"].astype(str) == iid, "menu_item_id"].astype(str).unique().tolist())

    fc_o, fc_src = _load_forecast_for_outlet(outlet_id, mode)
    dates = sorted(fc_o["date"].astype(str).unique().tolist())[:n_days]
    win = fc_o.loc[fc_o["date"].astype(str).isin(dates) & fc_o["menu_item_id"].astype(str).isin(affected_mids)]

    by_dish = []
    for (mid, mname), grp in win.groupby(["menu_item_id", "menu_item_name"]):
        by_dish.append({
            "menu_item_id": str(mid),
            "menu_item_name": str(mname),
            "plates_p50_at_risk": round(float(grp["p50"].sum()), 1),
            "revenue_p50_at_risk_inr": round(float(grp["revenue_p50_inr"].sum()), 2),
        })
    by_dish.sort(key=lambda x: -x["revenue_p50_at_risk_inr"])

    total_p50 = round(float(win["p50"].sum()), 1)
    total_p10 = round(float(win["p10"].sum()), 1)
    total_p90 = round(float(win["p90"].sum()), 1)
    total_rev_p50 = round(float(win["revenue_p50_inr"].sum()), 2)
    total_rev_p10 = round(float(win["revenue_p10_inr"].sum()), 2)
    total_rev_p90 = round(float(win["revenue_p90_inr"].sum()), 2)
    all_win_rev = float(fc_o.loc[fc_o["date"].astype(str).isin(dates), "revenue_p50_inr"].sum())
    pct_rev_at_risk = round(100.0 * total_rev_p50 / all_win_rev, 1) if all_win_rev > 0 else 0.0

    return {
        "found": True,
        "scenario": "ingredient_unavailable",
        "outlet_id": outlet_id,
        "ingredient_id": iid,
        "ingredient_name": iname,
        "days": n_days,
        "dates": dates,
        "affected_dish_count": len(by_dish),
        "affected_dishes": by_dish,
        "total_plates_p50_at_risk": total_p50,
        "total_plates_p10_at_risk": total_p10,
        "total_plates_p90_at_risk": total_p90,
        "total_revenue_p50_at_risk_inr": total_rev_p50,
        "total_revenue_p10_at_risk_inr": total_rev_p10,
        "total_revenue_p90_at_risk_inr": total_rev_p90,
        "pct_of_outlet_revenue_at_risk": pct_rev_at_risk,
        "substitutes_available": False,
        "substitutes_note": "No substitute or alternate ingredient mapping exists in the dataset; KitchenIQ will not invent substitutes.",
        "assumptions": [
            f"Assumes {iname} is completely unavailable for {n_days} day(s) ({dates[0]} to {dates[-1]}).",
            "Assumes every dish using this ingredient in standardized recipes.csv cannot be served.",
            "Uses regular-price P50 forecast (does not assume customers switch to other dishes).",
        ],
        "sources": [fc_src, "data/processed/recipes.csv", "data/simulated/ingredients.csv"],
        "next_step": {"label": "Check Orders / Stock", "screen": "orders"},
    }


def what_if_supplier_delayed(
    *,
    outlet_id: str,
    query: str,
    delay_days: int,
    ledger: StockLedger,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
) -> dict[str, Any]:
    """Impact of delaying a supplier/ingredient by N days: shortage qty, backup supplier & affected dishes."""
    d_days = max(1, min(14, int(delay_days)))
    today_d = today if today is not None else date.today()
    si = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    sup_df = read_csv_safe(config.SIMULATED_DATA_DIR / "suppliers.csv").set_index("supplier_id")
    ing_row = _resolve_ingredient(query)

    if ing_row is None:
        # Try matching supplier name or ID; inspect top consumed ingredient supplied by them
        ql = (query or "").strip().lower()
        sup_match = None
        for sid, sdata in sup_df.to_dict("index").items():
            if ql == sid.lower() or ql in str(sdata["supplier_name"]).lower():
                sup_match = sid
                break
        if sup_match is None:
            return {
                "found": False,
                "error": f"No ingredient or supplier matching '{query}' was found.",
                "sources": ["data/simulated/suppliers.csv", "data/simulated/ingredients.csv"],
            }
        supplied_ids = sorted(si.loc[(si["supplier_id"] == sup_match) & (si["outlet_id"] == outlet_id), "ingredient_id"].astype(str).unique().tolist())
        if not supplied_ids:
            return {"found": False, "error": f"{sup_match} supplies no ingredients to {outlet_id}."}
        # Pick the lowest-cover ingredient supplied by this supplier
        fc_o, _ = _load_forecast_for_outlet(outlet_id, mode)
        recipes = read_csv_safe(config.RECIPES_CSV)
        ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id")
        bal_map = {b["ingredient_id"]: b["estimated_stock_qty"] for b in ledger.get_estimated_balances(outlet_id, as_of_date=today_d.isoformat())}
        best_iid = supplied_ids[0]
        best_cover = 9e9
        for cand in supplied_ids:
            r_sub = recipes.loc[recipes["ingredient_id"] == cand]
            j = fc_o[["date", "menu_item_id", "p50"]].merge(r_sub[["menu_item_id", "qty_per_serving"]], on="menu_item_id")
            avg_d = float((j["p50"] * j["qty_per_serving"].astype(float)).sum()) / max(1, fc_o["date"].nunique())
            cover = float(bal_map.get(cand, 0.0)) / avg_d if avg_d > 0 else 9e9
            if cover < best_cover:
                best_cover = cover
                best_iid = cand
        ing_row = {"ingredient_id": best_iid, **ing_df.loc[best_iid].to_dict()}

    iid = str(ing_row["ingredient_id"])
    iname = str(ing_row["ingredient_name"])
    unit = str(ing_row["unit"])

    fc_o, fc_src = _load_forecast_for_outlet(outlet_id, mode)
    recipes = read_csv_safe(config.RECIPES_CSV)
    r_sub = recipes.loc[recipes["ingredient_id"] == iid]
    j = fc_o[["date", "menu_item_id", "p50"]].merge(r_sub[["menu_item_id", "qty_per_serving"]], on="menu_item_id")
    n_fc_days = max(1, int(fc_o["date"].nunique()))
    avg_daily_need = round(float((j["p50"] * j["qty_per_serving"].astype(float)).sum()) / n_fc_days, 3)

    bal = {b["ingredient_id"]: b for b in ledger.get_estimated_balances(outlet_id, as_of_date=today_d.isoformat())}.get(iid)
    usable_stock = round(float(bal["estimated_stock_qty"]), 3) if bal else 0.0
    days_of_cover = round(usable_stock / avg_daily_need, 2) if avg_daily_need > 0 else 999.0

    # Primary & backup suppliers
    cands = si.loc[(si["outlet_id"] == outlet_id) & (si["ingredient_id"] == iid)].sort_values(["unit_price", "supplier_id"])
    primary = cands.iloc[0]
    prim_lt = float(primary["lead_time_days_mean"])
    new_lt = round(prim_lt + d_days, 1)
    need_during_delayed_lt = round(avg_daily_need * new_lt, 2)
    shortage_qty = round(max(0.0, need_during_delayed_lt - usable_stock), 2)
    uncovered_days = round(max(0.0, new_lt - days_of_cover), 2)

    backups = []
    for br in cands.iloc[1:].itertuples(index=False):
        sid = str(br.supplier_id)
        backups.append({
            "supplier_id": sid,
            "supplier_name": str(sup_df.loc[sid, "supplier_name"]),
            "unit_price_inr": round(float(br.unit_price), 2),
            "price_diff_vs_primary_inr": round(float(br.unit_price) - float(primary["unit_price"]), 2),
            "lead_time_days_mean": float(br.lead_time_days_mean),
            "reliability": float(br.reliability),
        })

    return {
        "found": True,
        "scenario": "supplier_delayed",
        "outlet_id": outlet_id,
        "ingredient_id": iid,
        "ingredient_name": iname,
        "unit": unit,
        "delay_days": d_days,
        "primary_supplier_id": str(primary["supplier_id"]),
        "primary_supplier_name": str(sup_df.loc[str(primary["supplier_id"]), "supplier_name"]),
        "normal_lead_time_days": prim_lt,
        "delayed_lead_time_days": new_lt,
        "current_usable_stock": usable_stock,
        "avg_daily_p50_need": avg_daily_need,
        "days_of_cover": days_of_cover,
        "need_during_delayed_wait": need_during_delayed_lt,
        "projected_shortage_qty": shortage_qty,
        "projected_uncovered_days": uncovered_days,
        "backup_suppliers_count": len(backups),
        "backup_suppliers": backups,
        "single_source_risk": len(backups) == 0,
        "new_eta_date": (today_d + timedelta(days=int(math.ceil(new_lt)))).isoformat(),
        "assumptions": [
            f"Adds a +{d_days} day delay to primary supplier lead time ({prim_lt}d → {new_lt}d).",
            "Assumes steady average daily P50 consumption from the 7-day forecast and standardized recipes.csv.",
            "Does not assume emergency inter-outlet transfers or menu substitutions.",
        ],
        "sources": [fc_src, "data/simulated/supplier_items.csv", "data/simulated/suppliers.csv", "data/simulated/ledger_v1.sqlite"],
        "next_step": {"label": "Review Orders & Suppliers", "screen": "orders"},
    }


def what_if_demand_change(
    *,
    outlet_id: str,
    pct_change: float,
    ledger: StockLedger,
    days: int = 1,
    dish_query: str | None = None,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
) -> dict[str, Any]:
    """Scale P50 demand by pct_change% and report new totals plus ingredients flipping short."""
    pct = max(MAX_DEMAND_PCT_MIN, min(MAX_DEMAND_PCT_MAX, float(pct_change)))
    n_days = max(1, min(7, int(days)))
    factor = 1.0 + (pct / 100.0)
    today_d = today if today is not None else date.today()

    fc_o, fc_src = _load_forecast_for_outlet(outlet_id, mode)
    dates = sorted(fc_o["date"].astype(str).unique().tolist())[:n_days]
    win = fc_o.loc[fc_o["date"].astype(str).isin(dates)].copy()

    scope = f"All dishes ({outlet_id})"
    if dish_query:
        dish = _resolve_dish(fc_o, dish_query)
        if dish is None:
            return {"found": False, "error": f"No dish matching '{dish_query}' found."}
        win = win.loc[win["menu_item_id"].astype(str) == str(dish["menu_item_id"])]
        scope = str(dish["menu_item_name"])

    base_units = round(float(win["p50"].sum()), 1)
    new_units = round(base_units * factor, 1)
    delta_units = round(new_units - base_units, 1)
    base_rev = round(float(win["revenue_p50_inr"].sum()), 2)
    new_rev = round(base_rev * factor, 2)
    delta_rev = round(new_rev - base_rev, 2)

    # Check ingredient shortages against current usable ledger stock (if loaded)
    recipes = read_csv_safe(config.RECIPES_CSV)
    stock_loaded = ledger.has_stock_data(outlet_id)
    new_shortages = []
    if stock_loaded:
        bal_map = {b["ingredient_id"]: b for b in ledger.get_estimated_balances(outlet_id, as_of_date=today_d.isoformat())}
        j = win[["menu_item_id", "p50"]].merge(
            recipes[["menu_item_id", "ingredient_id", "ingredient_name", "qty_per_serving", "unit"]],
            on="menu_item_id",
        )
        j["new_need"] = j["p50"] * factor * j["qty_per_serving"].astype(float)
        agg = j.groupby(["ingredient_id", "ingredient_name", "unit"], as_index=False)["new_need"].sum()
        for r in agg.itertuples(index=False):
            iid = str(r.ingredient_id)
            need_f = float(r.new_need)
            have = float(bal_map.get(iid, {}).get("estimated_stock_qty", 0.0))
            if need_f > have:
                new_shortages.append({
                    "ingredient_id": iid,
                    "ingredient_name": str(r.ingredient_name),
                    "unit": str(r.unit),
                    "scaled_need": round(need_f, 2),
                    "current_usable_stock": round(have, 2),
                    "gap_qty": round(need_f - have, 2),
                })
        new_shortages.sort(key=lambda x: -x["gap_qty"])

    return {
        "found": True,
        "scenario": "demand_change",
        "outlet_id": outlet_id,
        "scope": scope,
        "days": n_days,
        "dates": dates,
        "pct_change": round(pct, 1),
        "baseline_units_p50": base_units,
        "scaled_units_p50": new_units,
        "delta_units": delta_units,
        "baseline_revenue_p50_inr": base_rev,
        "scaled_revenue_p50_inr": new_rev,
        "delta_revenue_inr": delta_rev,
        "stock_loaded": stock_loaded,
        "shortage_ingredient_count": len(new_shortages),
        "shortage_ingredients": new_shortages[:8],
        "assumptions": [
            f"Uniformly scales P50 forecast by {pct:+.1f}% across {scope} for {n_days} day(s).",
            "Assumes unchanged menu prices, recipes, and current stock (no incoming POs assumed).",
        ],
        "sources": [fc_src, "data/processed/recipes.csv", "data/simulated/ledger_v1.sqlite"],
        "next_step": {"label": "Open Stock & Prep", "screen": "stock"},
    }


def what_if_offer_applied(
    *,
    outlet_id: str,
    dish_query: str,
    ledger: StockLedger,
    discount_pct: float = 15.0,
    uplift_pct: float = 30.0,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
) -> dict[str, Any]:
    """What-if dish offer economics (excludes sunk expiring ingredient cost; labels uplift as assumed)."""
    disc = max(0.0, min(POLICY_MAX_DISCOUNT_PCT, float(discount_pct)))
    uplift = max(0.0, min(200.0, float(uplift_pct)))
    today_d = today if today is not None else date.today()
    fc_o, fc_src = _load_forecast_for_outlet(outlet_id, mode)
    dish = _resolve_dish(fc_o, dish_query)
    if dish is None:
        return {"found": False, "error": f"No dish matching '{dish_query}' found for {outlet_id}."}

    mid = str(dish["menu_item_id"])
    mname = str(dish["menu_item_name"])
    reg_price = float(dish["regular_price"])
    today_str = str(fc_o["date"].astype(str).min())
    normal_plates = float(fc_o.loc[(fc_o["menu_item_id"] == mid) & (fc_o["date"].astype(str) == today_str), "p50"].sum())

    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id")
    r_sub = recipes.loc[recipes["menu_item_id"] == mid]
    recipe_cost = float(sum(float(r.qty_per_serving) * float(ing_df.loc[str(r.ingredient_id), "default_unit_cost"]) for r in r_sub.itertuples(index=False)))

    # Standard offer formula (matching expiry_offers.py style using full recipe cost on extra plates)
    disc_price = round(reg_price * (1.0 - disc / 100.0), 2)
    disc_amt = round(reg_price - disc_price, 2)
    extra_plates = round(normal_plates * (uplift / 100.0), 1)
    unit_contrib = disc_price - recipe_cost
    net_benefit = round(extra_plates * unit_contrib - normal_plates * disc_amt - DEFAULT_OFFER_SETUP_COST_INR, 2)
    be_uplift = None
    if normal_plates > 0 and unit_contrib > 0:
        be_uplift = round(100.0 * (normal_plates * disc_amt + DEFAULT_OFFER_SETUP_COST_INR) / (normal_plates * unit_contrib), 1)

    return {
        "found": True,
        "scenario": "offer_applied",
        "outlet_id": outlet_id,
        "menu_item_id": mid,
        "menu_item_name": mname,
        "date": today_str,
        "regular_price_inr": round(reg_price, 2),
        "discount_pct": round(disc, 1),
        "policy_max_discount_pct": POLICY_MAX_DISCOUNT_PCT,
        "discounted_price_inr": disc_price,
        "recipe_cost_per_plate_inr": round(recipe_cost, 2),
        "assumed_uplift_pct": round(uplift, 1),
        "normal_plates_p50": round(normal_plates, 1),
        "extra_plates_assumed": extra_plates,
        "total_plates_with_offer": round(normal_plates + extra_plates, 1),
        "setup_cost_inr": DEFAULT_OFFER_SETUP_COST_INR,
        "estimated_net_benefit_inr": net_benefit,
        "breakeven_uplift_pct": be_uplift,
        "profitable": net_benefit > 0.0,
        "assumptions": [
            f"Discount {disc:.1f}% (within policy max {POLICY_MAX_DISCOUNT_PCT:.0f}%) and +{uplift:.1f}% uplift are SIMULATED ASSUMPTIONS, not validated elasticity.",
            f"Includes ₹{DEFAULT_OFFER_SETUP_COST_INR:.0f} fixed setup cost and full recipe cost per extra plate.",
            "Does not guarantee extra ingredients are in stock — check Expiry Offers on Stock before approving.",
        ],
        "sources": [fc_src, "data/processed/recipes.csv", "data/simulated/ingredients.csv"],
        "next_step": {"label": "Review Offers in Stock", "screen": "stock"},
    }
