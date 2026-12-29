"""Stage 8 Step 2: Shortage risk & Today's Actions reusing the EXACT frozen baseline_sS rule.

Reuses:
  - ``policy_parameters.csv`` safety stock days per perishability class
  - ``src.inventory.warmup_config`` cycle days & max cycle shelf-life fraction
  - Primary supplier from ``supplier_items.csv`` (lowest ``unit_price``, tie-break ``supplier_id``)
  - ``rop = avg_daily_p50 * (ss_days + lead_time_mean)``
  - ``s_max = rop + avg_daily_p50 * target_cycle``
  - ``ip = estimated_stock_unexpired + on_order_qty`` (draft + approved + sent ONLY!)
  - If ``ip <= rop``: ``ord_qty = pack_round_up(max(moq, s_max - ip))`` (capped by supply capacity).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any, Literal

import pandas as pd

from src import config
from src.forecasting.expiry_offers import compute_expiry_offers
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.inventory import warmup_config as wc
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger


def _round_up_pack(qty: float, pack: float) -> float:
    return round(math.ceil(max(0.0, qty) / pack - 1e-12) * pack, 6)


def _round_down_pack(qty: float, pack: float) -> float:
    return round(math.floor(max(0.0, qty) / pack + 1e-12) * pack, 6)


def compute_shortage_risk_and_actions(
    *,
    outlet_id: str,
    ledger: StockLedger,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    forecast_df: pd.DataFrame | None = None,
    approvals_db_path=None,
) -> dict[str, Any]:
    """Compute live shortage risk & Today's Actions from the shared FEFO ledger."""
    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    if not ledger.has_stock_data(outlet_id):
        return {
            "ledger_initialized": False,
            "outlet_id": outlet_id,
            "message": "No stock ledger opening count found for this outlet. Load the demo opening count or record opening stock in Stock Ledger.",
            "items": [],
            "actions_to_order": [],
            "expiry_offers": {"stock_available": False, "offers": [], "expired_excluded_count": 0},
        }

    if forecast_df is None:
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        if not fc_path.exists():
            return {
                "ledger_initialized": True,
                "outlet_id": outlet_id,
                "message": f"Missing live forecast CSV for mode='{mode}'.",
                "items": [],
                "actions_to_order": [],
                "expiry_offers": {"stock_available": False, "offers": [], "expired_excluded_count": 0},
            }
        forecast_df = read_csv_safe(fc_path)

    balances = ledger.get_estimated_balances(outlet_id, as_of_date=today_d.isoformat())
    bal_map = {b["ingredient_id"]: b for b in balances}

    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id").to_dict("index")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    policy_map = {str(r.param_name): float(r.param_value) for r in policy_df.itertuples(index=False) if str(r.param_type) in ("float", "int")}
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    sup_master = read_csv_safe(config.SIMULATED_DATA_DIR / "suppliers.csv").set_index("supplier_id")["supplier_name"].to_dict()
    recipes = read_csv_safe(config.RECIPES_CSV)

    primary_si: dict[str, pd.Series] = {}
    for iid, grp in supplier_items.loc[supplier_items["outlet_id"] == outlet_id].groupby("ingredient_id"):
        primary_si[str(iid)] = grp.sort_values(["unit_price", "supplier_id"]).iloc[0]

    fc_o = forecast_df.loc[forecast_df["outlet_id"] == outlet_id].copy()
    fc_o["p50"] = fc_o["p50"].astype(float)
    fc_ing = fc_o[["date", "menu_item_id", "p50"]].merge(
        recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]],
        on="menu_item_id",
        how="inner",
    )
    fc_ing["need"] = fc_ing["p50"] * fc_ing["qty_per_serving"].astype(float)
    daily_need_map = fc_ing.groupby(["ingredient_id", "date"])["need"].sum().to_dict()
    horizon_dates = sorted(fc_o["date"].astype(str).unique().tolist())
    n_days = max(1, len(horizon_dates))

    # Compute base Expiry Offers over the base forecast FIRST (no recursion!).
    batches_df = ledger.get_batches_df(outlet_id)
    expiry_res = compute_expiry_offers_from_df(
        outlet_id=outlet_id,
        batches_df=batches_df,
        today=today_d,
        forecast_df=forecast_df,
        sqlite_path=approvals_db_path,
    )

    # Count extra ingredient use from APPROVED, UNEXPIRED, IN-STOCK offers ONCE per (dish_id, date).
    # Base forecast DataFrame (fc_o["p50"]) stays strictly untouched.
    unexp_stock_map = {str(b["ingredient_id"]): max(0.0, float(b["estimated_stock_qty"])) for b in balances}
    recipes_by_dish: dict[str, list[tuple[str, float]]] = {}
    for r in recipes.itertuples(index=False):
        recipes_by_dish.setdefault(str(r.menu_item_id), []).append(
            (str(r.ingredient_id), float(r.qty_per_serving))
        )

    dish_p50_map: dict[tuple[str, str], float] = {
        (str(r.menu_item_id), str(r.date)): float(r.p50)
        for r in fc_o[["menu_item_id", "date", "p50"]].itertuples(index=False)
    }

    # Deduplicate approved unexpired offers by dish_id (highest net benefit wins) so a dish never counts twice.
    approved_offer_by_dish: dict[str, dict[str, Any]] = {}
    for off in expiry_res.get("offers", []):
        if str(off.get("action_type")) != "offer" or str(off.get("status")) != "approved":
            continue
        exp_str = str(off.get("expiry_date", ""))[:10]
        try:
            exp_d = date.fromisoformat(exp_str)
        except ValueError:
            continue
        if (exp_d - today_d).days < 0 or int(off.get("days_left", -1)) < 0:
            continue
        did = str(off.get("dish_id", ""))
        reqs = recipes_by_dish.get(did, [])
        if not reqs:
            continue
        # Out-of-stock dishes cannot generate extra offer demand.
        can_make = min(
            math.floor(unexp_stock_map.get(i_id, 0.0) / q + 1e-9)
            for i_id, q in reqs
            if q > 0
        )
        if can_make < 1:
            continue
        prev = approved_offer_by_dish.get(did)
        if prev is None or float(off.get("estimated_rupees_saved_inr", 0.0)) > float(
            prev.get("estimated_rupees_saved_inr", 0.0)
        ):
            approved_offer_by_dish[did] = off

    offer_extra_need_map: dict[tuple[str, str], float] = {}
    uplift_frac = float(expiry_res.get("uplift_assumption_pct", 30.0)) / 100.0
    offer_demand_dishes: list[str] = []
    for did, off in approved_offer_by_dish.items():
        offer_demand_dishes.append(did)
        exp_str = str(off["expiry_date"])[:10]
        normal_before_exp = max(float(off.get("normal_plates_before_expiry", 0.0)), 1e-6)
        extra_total = max(0.0, float(off.get("extra_plates_needed", 0.0)))
        if extra_total <= 0.0:
            continue
        for ds in horizon_dates:
            if ds < today_d.isoformat() or ds > exp_str:
                continue
            p50_d = dish_p50_map.get((did, ds), 0.0)
            if p50_d <= 0.0:
                continue
            extra_d = min(p50_d * uplift_frac, extra_total * (p50_d / normal_before_exp))
            for i_id, q in recipes_by_dish[did]:
                add_q = extra_d * q
                key = (i_id, ds)
                daily_need_map[key] = float(daily_need_map.get(key, 0.0)) + add_q
                offer_extra_need_map[key] = float(offer_extra_need_map.get(key, 0.0)) + add_q

    items: list[dict[str, Any]] = []
    actions_to_order: list[dict[str, Any]] = []

    for iid in sorted(ing_meta.keys()):
        im = ing_meta[iid]
        b = bal_map.get(iid)
        est_stock = float(b["estimated_stock_qty"]) if b else 0.0
        on_order = float(b["on_order_qty"]) if b else 0.0
        inv_pos = est_stock + on_order

        per_day_needs = [float(daily_need_map.get((iid, ds), 0.0)) for ds in horizon_dates]
        per_day_offer_extra = [float(offer_extra_need_map.get((iid, ds), 0.0)) for ds in horizon_dates]
        avg_daily = sum(per_day_needs) / float(n_days)
        avg_daily_offer_extra = sum(per_day_offer_extra) / float(n_days)
        if avg_daily <= 0.0:
            continue

        perish = str(im["perishability_class"])
        sl = int(im["shelf_life_days"])
        ss_days = float(policy_map[f"safety_stock_days_{perish}_perish"])
        cyc_days = min(
            float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]),
            max(1.0, sl * wc.MAX_CYCLE_SHELF_LIFE_FRAC),
        )
        si_r = primary_si[iid]
        lt_mean = float(si_r["lead_time_days_mean"])
        lt_days_ceil = max(1, int(math.ceil(lt_mean)))
        sup_id = str(si_r["supplier_id"])
        pack = float(si_r["pack_size"])
        moq = float(si_r["min_order_qty"])
        max_cap = float(si_r["max_supply_capacity"])
        unit_price = float(si_r["unit_price"])

        # Exact frozen baseline_sS rule!
        rop = avg_daily * (ss_days + lt_mean)
        s_max = rop + avg_daily * cyc_days
        need_before_arrival = sum(per_day_needs[: min(lt_days_ceil, len(per_day_needs))])
        shortage_before_arrival = max(0.0, need_before_arrival - est_stock)
        days_of_cover = est_stock / avg_daily if avg_daily > 0 else 999.0

        if shortage_before_arrival > 0.0:
            risk_class = "critical"
        elif inv_pos <= rop:
            risk_class = "high"
        elif days_of_cover < (ss_days + lt_mean + 1.0):
            risk_class = "medium"
        else:
            risk_class = "low"

        suggested_qty = 0.0
        if inv_pos <= rop:
            raw_ord = max(moq, s_max - inv_pos)
            ord_q = _round_up_pack(raw_ord, pack)
            if ord_q > max_cap:
                ord_q = _round_down_pack(max_cap, pack)
            if ord_q < moq:
                ord_q = _round_up_pack(moq, pack)
            suggested_qty = round(ord_q, 3)

        eta_date = (today_d + timedelta(days=lt_days_ceil)).isoformat()
        row = {
            "outlet_id": outlet_id,
            "ingredient_id": iid,
            "ingredient_name": str(im["ingredient_name"]),
            "unit": str(im["unit"]),
            "stock_label": "Estimated stock",
            "estimated_stock_qty": round(est_stock, 3),
            "on_order_qty": round(on_order, 3),
            "inventory_position_qty": round(inv_pos, 3),
            "avg_daily_p50_need": round(avg_daily, 3),
            "approved_offer_extra_need_daily": round(avg_daily_offer_extra, 3),
            "approved_offer_extra_need_horizon": round(sum(per_day_offer_extra), 3),
            "days_of_cover": round(days_of_cover, 2),
            "lead_time_days_mean": lt_mean,
            "reorder_point_s": round(rop, 3),
            "order_up_to_S": round(s_max, 3),
            "shortage_before_arrival": round(shortage_before_arrival, 3),
            "risk_class": risk_class,
            "suggested_order_qty": suggested_qty,
            "supplier_id": sup_id,
            "supplier_name": str(sup_master.get(sup_id, sup_id)),
            "unit_price_inr": unit_price,
            "estimated_po_cost_inr": round(suggested_qty * unit_price, 2),
            "expected_arrival_date": eta_date,
            "rule": "baseline_sS (reused verbatim; subtracts draft+approved+sent on-order)",
        }
        items.append(row)
        if suggested_qty > 0.0:
            actions_to_order.append(row)

    rank_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    items.sort(key=lambda x: (rank_order[x["risk_class"]], -x["shortage_before_arrival"], x["days_of_cover"]))
    actions_to_order.sort(key=lambda x: (rank_order[x["risk_class"]], -x["shortage_before_arrival"], x["days_of_cover"]))

    return {
        "ledger_initialized": True,
        "today": today_d.isoformat(),
        "outlet_id": outlet_id,
        "stock_label": "Estimated stock (FEFO batch ledger)",
        "ordering_rule": "baseline_sS (reused verbatim from policy_parameters.csv + warmup_config.py)",
        "approved_offer_demand_included": len(offer_demand_dishes),
        "approved_offer_dish_ids": sorted(offer_demand_dishes),
        "items": items,
        "actions_to_order": actions_to_order,
        "expiry_offers": expiry_res,
    }


def compute_expiry_offers_from_df(
    *,
    outlet_id: str,
    batches_df: pd.DataFrame,
    today: date,
    forecast_df: pd.DataFrame,
    sqlite_path=None,
) -> dict[str, Any]:
    """Run ``compute_expiry_offers`` directly over an in-memory ledger batches DataFrame."""
    import tempfile
    from pathlib import Path

    if batches_df.empty:
        return {
            "stock_available": False,
            "message": "No stock batches in ledger.",
            "expired_excluded_count": 0,
            "expired_excluded": [],
            "offers": [],
            "discount_policy_pct": 15.0,
            "uplift_assumption_pct": 30.0,
            "setup_cost_inr": 250.0,
        }
    keep_cols = [c for c in ("outlet_id", "ingredient_id", "available_qty", "expiry_date", "batch_id", "batch_label") if c in batches_df.columns]
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as tmp:
        batches_df[keep_cols].to_csv(tmp, index=False)
        tmp_path = Path(tmp.name)
    try:
        res = compute_expiry_offers(
            outlet_id=outlet_id,
            today=today,
            stock_path=tmp_path,
            forecast_df=forecast_df,
            sqlite_path=sqlite_path,
        )
        res["stock_source"] = "shared_fefo_stock_ledger"
        return res
    finally:
        tmp_path.unlink(missing_ok=True)
