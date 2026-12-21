"""Reproducible synthetic inventory, supplier, PO, and transfer simulation (Stage 2).

STRICT ANTI-LEAKAGE GUARANTEE:
- Opening stock, reorder points, safety stock, and storage capacities are sized
  strictly from raw historical demand at or BEFORE each snapshot origin date
  (previous 28 days) multiplied by standardized illustrative recipes (``recipes.csv``).
- This module NEVER reads forecast backtest files or post-origin realized demand.
- ``scenario_labels`` is written solely for testing and evaluation. No optimizer,
  forecast model, or agent may read it.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json
from src.inventory import sim_config as sc
from src.inventory.schema import SCHEMA_TABLES_ORDER, create_schema
from src.inventory.validate import validate_simulation_tables

logger = get_logger("kitcheniq.simulation")


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km between two latitude/longitude points."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _round_up_to_pack(qty: float, pack_size: float) -> float:
    """Round quantity up to the nearest positive multiple of ``pack_size``."""
    return round(math.ceil(max(0.0, qty) / pack_size - 1e-12) * pack_size, 6)


def _round_down_to_pack(qty: float, pack_size: float) -> float:
    """Round quantity down to the nearest multiple of ``pack_size``."""
    return round(math.floor(max(0.0, qty) / pack_size + 1e-12) * pack_size, 6)


def compute_pre_origin_consumption(
    raw_sales: pd.DataFrame,
    recipes: pd.DataFrame,
    origin: str | pd.Timestamp,
    lookback_days: int = sc.CONSUMPTION_LOOKBACK_DAYS,
) -> pd.DataFrame:
    """Compute average daily ingredient consumption strictly BEFORE/ON ``origin``.

    Parameters
    ----------
    raw_sales:
        Raw sales table containing ``date``, ``outlet_id``, ``menu_item_id``,
        and ``demand_quantity``.
    recipes:
        Recipe table containing ``menu_item_id``, ``ingredient_id``,
        ``qty_per_serving``.
    origin:
        Snapshot origin date (inclusive upper bound; no later date is ever read).
    lookback_days:
        Number of calendar days ending on ``origin`` (default 28).
    """
    origin_ts = pd.Timestamp(origin)
    window_start = origin_ts - pd.Timedelta(days=lookback_days)

    # Anti-leakage filter: strictly <= origin_ts and > origin_ts - lookback_days.
    hist = raw_sales.loc[
        (raw_sales["date"] > window_start) & (raw_sales["date"] <= origin_ts),
        ["date", "outlet_id", "menu_item_id", "demand_quantity"],
    ].copy()
    if hist.empty:
        raise ValueError(f"No historical rows found in ({window_start.date()}, {origin_ts.date()}].")
    if hist["date"].max() > origin_ts:
        raise AssertionError("Temporal leakage detected: date > origin in pre-origin window.")

    merged = hist.merge(
        recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]],
        on="menu_item_id",
        how="inner",
        validate="many_to_many",
    )
    merged["consumed_qty"] = merged["demand_quantity"].astype(float) * merged["qty_per_serving"].astype(float)

    n_days = int(hist["date"].nunique())
    daily = (
        merged.groupby(["outlet_id", "ingredient_id"], as_index=False)["consumed_qty"]
        .sum()
        .rename(columns={"consumed_qty": "lookback_total_qty"})
    )
    daily["lookback_days"] = n_days
    daily["avg_daily_consumption"] = daily["lookback_total_qty"] / float(n_days)
    daily["snapshot_origin"] = origin_ts.strftime("%Y-%m-%d")
    return daily


def _build_outlets_table(raw_sales: pd.DataFrame) -> pd.DataFrame:
    cols = ["outlet_id", "outlet_name", "city", "location", "location_type", "seating_capacity"]
    outlets = raw_sales[cols].drop_duplicates().sort_values("outlet_id").reset_index(drop=True)
    outlets["fictional_lat"] = outlets["outlet_id"].map(lambda x: sc.FICTIONAL_OUTLET_COORDS[x][0])
    outlets["fictional_lon"] = outlets["outlet_id"].map(lambda x: sc.FICTIONAL_OUTLET_COORDS[x][1])
    outlets["is_synthetic"] = 1
    return outlets


def _build_ingredients_table(ingredients_master: pd.DataFrame) -> pd.DataFrame:
    df = ingredients_master[["ingredient_id", "ingredient_name", "unit"]].copy().sort_values("ingredient_id").reset_index(drop=True)
    missing_specs = sorted(set(df["ingredient_id"]) - set(sc.INGREDIENT_SPECS))
    if missing_specs:
        raise ValueError(f"Missing INGREDIENT_SPECS entries for: {missing_specs}")
    df["storage_category"] = df["ingredient_id"].map(lambda x: sc.INGREDIENT_SPECS[x].storage_category)
    df["shelf_life_days"] = df["ingredient_id"].map(lambda x: sc.INGREDIENT_SPECS[x].shelf_life_days).astype(int)
    df["perishability_class"] = df["ingredient_id"].map(lambda x: sc.INGREDIENT_SPECS[x].perishability_class)
    df["default_unit_cost"] = df["ingredient_id"].map(lambda x: sc.INGREDIENT_SPECS[x].unit_cost_inr).astype(float)
    df["is_synthetic"] = 1
    return df


def _build_transfer_costs_table(outlets: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    recs = outlets.to_dict("records")
    for src in recs:
        for dst in recs:
            if src["outlet_id"] == dst["outlet_id"]:
                continue
            dist = _haversine_km(
                float(src["fictional_lat"]),
                float(src["fictional_lon"]),
                float(dst["fictional_lat"]),
                float(dst["fictional_lon"]),
            )
            cold_chain_allowed = 1  # Refrigerated van available between Nagpur outlets
            fixed_cost = round(
                sc.TRANSFER_FIXED_COST_INR + (sc.TRANSFER_COLD_CHAIN_SURCHARGE_INR if cold_chain_allowed else 0.0),
                2,
            )
            cost_per_unit = round(
                sc.TRANSFER_BASE_HANDLING_PER_UNIT_INR + dist * sc.TRANSFER_COST_PER_KM_PER_UNIT_INR,
                2,
            )
            lead_time_days = 0 if dist <= sc.TRANSFER_SAME_DAY_KM_THRESHOLD else 1
            rows.append(
                {
                    "from_outlet_id": src["outlet_id"],
                    "to_outlet_id": dst["outlet_id"],
                    "distance_km": round(dist, 3),
                    "cost_per_unit": cost_per_unit,
                    "fixed_cost": fixed_cost,
                    "lead_time_days": lead_time_days,
                    "cold_chain_allowed": cold_chain_allowed,
                    "is_synthetic": 1,
                }
            )
    return pd.DataFrame(rows).sort_values(["from_outlet_id", "to_outlet_id"]).reset_index(drop=True)


def _build_suppliers_tables(
    ingredients: pd.DataFrame,
    base_consumption: pd.DataFrame,
    rng: np.random.Generator,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    ing_unit_map = dict(zip(ingredients["ingredient_id"], ingredients["unit"]))
    cons_map = dict(
        zip(
            zip(base_consumption["outlet_id"], base_consumption["ingredient_id"]),
            base_consumption["avg_daily_consumption"],
        )
    )

    sup_rows: list[dict[str, Any]] = []
    item_rows: list[dict[str, Any]] = []
    for sup in sc.SUPPLIER_CATALOG:
        sup_id = str(sup["supplier_id"])
        sup_rows.append(
            {
                "supplier_id": sup_id,
                "supplier_name": str(sup["supplier_name"]),
                "city": str(sup["city"]),
                "cold_chain_capable": int(sup["cold_chain_capable"]),
                "reliability": float(sup["reliability"]),
                "payment_terms_days": int(sup["payment_terms_days"]),
                "is_synthetic": 1,
            }
        )
        for outlet_id in sup["outlets"]:  # type: ignore[union-attr]
            for ing_id in sup["ingredients"]:  # type: ignore[union-attr]
                spec = sc.INGREDIENT_SPECS[ing_id]
                # Price varies slightly by supplier around default cost.
                price_mult = float(rng.uniform(0.94, 1.08))
                unit_price = round(spec.unit_cost_inr * price_mult, 2)
                avg_daily = float(cons_map.get((outlet_id, ing_id), 0.0))
                raw_cap = max(spec.min_order_qty * 6.0, avg_daily * 25.0)
                max_cap = _round_up_to_pack(raw_cap, spec.pack_size)
                sup_rel = float(np.clip(float(sup["reliability"]) + float(rng.uniform(-0.03, 0.02)), 0.70, 0.99))
                item_rows.append(
                    {
                        "supplier_id": sup_id,
                        "outlet_id": str(outlet_id),
                        "ingredient_id": str(ing_id),
                        "unit_price": unit_price,
                        "unit": ing_unit_map[ing_id],
                        "min_order_qty": float(spec.min_order_qty),
                        "pack_size": float(spec.pack_size),
                        "lead_time_days_mean": float(sup["lead_time_days_mean"]),
                        "lead_time_days_sd": float(sup["lead_time_days_sd"]),
                        "reliability": round(sup_rel, 4),
                        "delivery_days_of_week": str(sup["delivery_days_of_week"]),
                        "max_supply_capacity": float(max_cap),
                        "is_single_source": 0,  # filled below
                        "is_synthetic": 1,
                    }
                )

    suppliers_df = pd.DataFrame(sup_rows).sort_values("supplier_id").reset_index(drop=True)
    items_df = pd.DataFrame(item_rows).sort_values(["supplier_id", "outlet_id", "ingredient_id"]).reset_index(drop=True)
    counts = items_df.groupby(["outlet_id", "ingredient_id"])["supplier_id"].transform("nunique")
    items_df["is_single_source"] = (counts == 1).astype(int)
    return suppliers_df, items_df


def _build_storage_capacity_table(
    outlets: pd.DataFrame,
    ingredients: pd.DataFrame,
    earliest_consumption: pd.DataFrame,
) -> pd.DataFrame:
    """Size outlet storage capacity strictly from earliest origin pre-origin history."""
    df = earliest_consumption.merge(
        ingredients[["ingredient_id", "storage_category"]],
        on="ingredient_id",
        how="left",
        validate="many_to_one",
    )
    rows: list[dict[str, Any]] = []
    for outlet_id in sorted(outlets["outlet_id"].tolist()):
        for cat in ("ambient", "chilled", "frozen"):
            sub = df.loc[(df["outlet_id"] == outlet_id) & (df["storage_category"] == cat)]
            total_daily = float(sub["avg_daily_consumption"].sum())
            cap = max(
                sc.MIN_CATEGORY_CAPACITY[cat],
                total_daily * sc.CAPACITY_DAYS_MULTIPLIER[cat],
            )
            rows.append(
                {
                    "outlet_id": outlet_id,
                    "storage_category": cat,
                    "max_capacity_qty": round(cap, 2),
                    "capacity_unit": "kg_or_L_equiv",
                    "is_synthetic": 1,
                }
            )
    return pd.DataFrame(rows).sort_values(["outlet_id", "storage_category"]).reset_index(drop=True)


def run_simulation(
    *,
    seed: int = sc.DEFAULT_SEED,
    origins: tuple[str, ...] = sc.SNAPSHOT_ORIGINS,
    scenario_probs: dict[str, float] = sc.SCENARIO_PROBABILITIES,
    write_outputs: bool = True,
    out_dir: Path = config.SIMULATED_DATA_DIR,
    sqlite_path: Path = config.SIMULATED_SQLITE_PATH,
) -> tuple[dict[str, pd.DataFrame], dict[str, Any]]:
    """Generate all Stage 2 synthetic operational tables deterministically."""
    if not math.isclose(sum(scenario_probs.values()), 1.0, abs_tol=1e-9):
        raise ValueError(f"SCENARIO_PROBABILITIES must sum to 1.0, got {sum(scenario_probs.values())}")

    rng = np.random.default_rng(seed)

    raw_sales = read_csv_safe(
        config.RAW_SALES_CSV,
        usecols=[
            "date", "outlet_id", "outlet_name", "city", "location", "location_type",
            "seating_capacity", "menu_item_id", "demand_quantity",
        ],
        parse_dates=["date"],
    )
    ingredients_master = read_csv_safe(config.INGREDIENTS_CSV)
    recipes = read_csv_safe(config.RECIPES_CSV)

    outlets = _build_outlets_table(raw_sales)
    ingredients = _build_ingredients_table(ingredients_master)
    transfer_costs = _build_transfer_costs_table(outlets)
    policy_df = pd.DataFrame(sc.POLICY_PARAMETERS)

    policy_map = {str(r["param_name"]): float(r["param_value"]) for r in sc.POLICY_PARAMETERS if r["param_type"] in ("float", "int")}

    # Pre-compute strictly pre-origin 28-day consumption for every snapshot origin.
    consumption_by_origin: dict[str, pd.DataFrame] = {}
    for origin in origins:
        consumption_by_origin[origin] = compute_pre_origin_consumption(
            raw_sales, recipes, origin, lookback_days=sc.CONSUMPTION_LOOKBACK_DAYS
        )

    earliest_cons = consumption_by_origin[origins[0]]
    storage_capacity = _build_storage_capacity_table(outlets, ingredients, earliest_cons)
    suppliers, supplier_items = _build_suppliers_tables(ingredients, earliest_cons, rng)

    scenario_names = list(scenario_probs.keys())
    scenario_weights = [scenario_probs[k] for k in scenario_names]

    ing_records = ingredients.set_index("ingredient_id").to_dict("index")
    outlet_ids = sorted(outlets["outlet_id"].tolist())
    ing_ids = sorted(ingredients["ingredient_id"].tolist())

    # Pre-index supplier items by (outlet_id, ingredient_id) for deterministic lookup.
    si_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"]):
        si_groups[(str(oid), str(iid))] = grp.sort_values("supplier_id").to_dict("records")

    batch_rows: list[dict[str, Any]] = []
    po_rows: list[dict[str, Any]] = []
    deliv_rows: list[dict[str, Any]] = []
    label_rows: list[dict[str, Any]] = []

    po_counter = 1
    deliv_counter = 1

    for origin in origins:
        origin_ts = pd.Timestamp(origin)
        cons_df = consumption_by_origin[origin]
        cons_map = dict(
            zip(zip(cons_df["outlet_id"], cons_df["ingredient_id"]), cons_df["avg_daily_consumption"])
        )

        # Draw scenario labels deterministically for all (outlet, ingredient) pairs.
        n_pairs = len(outlet_ids) * len(ing_ids)
        drawn_scenarios = rng.choice(scenario_names, size=n_pairs, replace=True, p=scenario_weights)
        pair_idx = 0

        for outlet_id in outlet_ids:
            for ing_id in ing_ids:
                scenario_type = str(drawn_scenarios[pair_idx])
                pair_idx += 1

                ing_info = ing_records[ing_id]
                spec = sc.INGREDIENT_SPECS[ing_id]
                unit = str(ing_info["unit"])
                storage_cat = str(ing_info["storage_category"])
                shelf_life = int(ing_info["shelf_life_days"])
                perish = str(ing_info["perishability_class"])
                unit_cost = float(ing_info["default_unit_cost"])

                avg_daily = float(cons_map.get((outlet_id, ing_id), 0.0))
                ss_days = float(policy_map[f"safety_stock_days_{perish}_perish"])
                safety_stock = round(avg_daily * ss_days, 3)

                candidates = si_groups[(outlet_id, ing_id)]
                chosen_si = candidates[int(rng.integers(0, len(candidates)))]
                lead_mean = float(chosen_si["lead_time_days_mean"])
                reorder_point = round(safety_stock + avg_daily * lead_mean, 3)

                item_max_cap = round(
                    max(sc.ITEM_MIN_CAPACITY_QTY, avg_daily * sc.ITEM_MAX_CAPACITY_DAYS[storage_cat]),
                    3,
                )

                low_c, high_c = sc.COVER_DAYS_BY_SCENARIO[scenario_type]
                target_cover = float(rng.uniform(low_c, high_c))

                if avg_daily <= 0.0:
                    # Seasonal zero-demand ingredient (e.g., Cold Coffee in winter).
                    total_qty = 0.0
                    proc_date = origin_ts - pd.Timedelta(days=min(5, max(1, shelf_life // 2)))
                    exp_date = proc_date + pd.Timedelta(days=shelf_life)
                    batch_rows.append(
                        {
                            "snapshot_origin": origin,
                            "outlet_id": outlet_id,
                            "ingredient_id": ing_id,
                            "batch_id": f"B_{origin.replace('-', '')}_{outlet_id}_{ing_id}_01",
                            "available_qty": 0.0,
                            "reserved_qty": 0.0,
                            "available_to_use_qty": 0.0,
                            "unit": unit,
                            "procurement_date": proc_date.strftime("%Y-%m-%d"),
                            "expiry_date": exp_date.strftime("%Y-%m-%d"),
                            "shelf_life_days": shelf_life,
                            "storage_category": storage_cat,
                            "reorder_point": reorder_point,
                            "safety_stock": safety_stock,
                            "max_storage_capacity": item_max_cap,
                            "unit_cost": unit_cost,
                            "wastage_qty": 0.0,
                            "is_synthetic": 1,
                        }
                    )
                    actual_cover = 0.0
                else:
                    total_qty = round(avg_daily * target_cover, 3)
                    # Split into 2 or 3 batches with distinct procurement/expiry dates for FEFO.
                    n_batches = 2 if shelf_life <= 10 else 3
                    raw_weights = rng.uniform(0.25, 1.0, size=n_batches)
                    raw_weights = raw_weights / raw_weights.sum()
                    batch_qtys = [round(total_qty * float(w), 3) for w in raw_weights]
                    # Fix rounding remainder on the last batch.
                    batch_qtys[-1] = round(max(0.0, total_qty - sum(batch_qtys[:-1])), 3)

                    for b_idx, b_qty in enumerate(batch_qtys):
                        # Oldest batch (b_idx == 0) has least remaining shelf life.
                        if scenario_type == "near_expiry" and b_idx == 0:
                            days_left = int(
                                rng.integers(
                                    sc.NEAR_EXPIRY_DAYS_LEFT_RANGE[0],
                                    min(sc.NEAR_EXPIRY_DAYS_LEFT_RANGE[1], max(1, shelf_life - 1)) + 1,
                                )
                            )
                            exp_date = origin_ts + pd.Timedelta(days=days_left)
                            proc_date = exp_date - pd.Timedelta(days=shelf_life)
                        else:
                            age_frac = (0.55 - 0.20 * b_idx) if n_batches == 3 else (0.50 - 0.30 * b_idx)
                            age_days = max(1, min(shelf_life - 2, int(round(shelf_life * max(0.08, age_frac)))))
                            proc_date = origin_ts - pd.Timedelta(days=age_days)
                            exp_date = proc_date + pd.Timedelta(days=shelf_life)

                        res_frac = float(rng.uniform(*sc.RESERVED_FRACTION_RANGE))
                        reserved = round(b_qty * res_frac, 3)
                        available_to_use = round(max(0.0, b_qty - reserved), 3)
                        wastage = round(b_qty * float(rng.uniform(*sc.WASTAGE_FRACTION_RANGE)), 3)

                        batch_rows.append(
                            {
                                "snapshot_origin": origin,
                                "outlet_id": outlet_id,
                                "ingredient_id": ing_id,
                                "batch_id": f"B_{origin.replace('-', '')}_{outlet_id}_{ing_id}_{b_idx + 1:02d}",
                                "available_qty": b_qty,
                                "reserved_qty": reserved,
                                "available_to_use_qty": available_to_use,
                                "unit": unit,
                                "procurement_date": proc_date.strftime("%Y-%m-%d"),
                                "expiry_date": exp_date.strftime("%Y-%m-%d"),
                                "shelf_life_days": shelf_life,
                                "storage_category": storage_cat,
                                "reorder_point": reorder_point,
                                "safety_stock": safety_stock,
                                "max_storage_capacity": item_max_cap,
                                "unit_cost": unit_cost,
                                "wastage_qty": wastage,
                                "is_synthetic": 1,
                            }
                        )
                    actual_cover = round(total_qty / avg_daily, 3)

                # Create pending purchase orders & scheduled deliveries where operationally realistic.
                create_po = False
                po_status = "on_time"
                if scenario_type == "delayed_delivery" and avg_daily > 0:
                    create_po = True
                    po_status = "delayed"
                elif scenario_type == "shortage_prone" and avg_daily > 0:
                    create_po = True
                    po_status = str(rng.choice(["on_time", "delayed", "partially_delivered"], p=[0.40, 0.30, 0.30]))
                elif scenario_type == "normal" and avg_daily > 0 and float(rng.random()) < 0.22:
                    create_po = True
                    po_status = str(rng.choice(["on_time", "delayed", "partially_delivered"], p=[0.60, 0.20, 0.20]))

                if create_po:
                    pack = float(chosen_si["pack_size"])
                    moq = float(chosen_si["min_order_qty"])
                    max_cap_sup = float(chosen_si["max_supply_capacity"])
                    raw_order = max(moq, avg_daily * float(rng.uniform(2.5, 4.5)))
                    ordered_qty = _round_up_to_pack(raw_order, pack)
                    if ordered_qty > max_cap_sup:
                        ordered_qty = _round_down_to_pack(max_cap_sup, pack)
                    # Guarantee MOQ & pack-size even for edge cases.
                    if ordered_qty < moq:
                        ordered_qty = _round_up_to_pack(moq, pack)

                    # Ensure partially delivered can have at least 2 packs.
                    if po_status == "partially_delivered" and ordered_qty < 2.0 * pack:
                        ordered_qty = min(_round_down_to_pack(max_cap_sup, pack), round(2.0 * pack, 6))
                        if ordered_qty < 2.0 * pack:
                            po_status = "on_time"

                    if po_status == "partially_delivered":
                        n_packs = int(round(ordered_qty / pack))
                        deliv_packs = int(rng.integers(1, n_packs))
                        delivered_qty = round(deliv_packs * pack, 6)
                        remaining_qty = round(ordered_qty - delivered_qty, 6)
                        delay_days = int(rng.integers(0, 2))
                        deliv_status = "partial_remaining"
                    elif po_status == "delayed":
                        delivered_qty = 0.0
                        remaining_qty = ordered_qty
                        delay_days = int(rng.integers(1, 4))
                        deliv_status = "delayed"
                    else:
                        delivered_qty = 0.0
                        remaining_qty = ordered_qty
                        delay_days = 0
                        deliv_status = "scheduled_on_time"

                    lead_days = max(1, int(round(float(chosen_si["lead_time_days_mean"]))))
                    order_date = origin_ts - pd.Timedelta(days=int(rng.integers(1, lead_days + 2)))
                    expected_date = order_date + pd.Timedelta(days=lead_days)
                    scheduled_date = max(origin_ts + pd.Timedelta(days=1), expected_date) + pd.Timedelta(days=delay_days)
                    po_id = f"PO_{origin.replace('-', '')}_{po_counter:04d}"
                    po_counter += 1
                    unit_price = float(chosen_si["unit_price"])

                    po_rows.append(
                        {
                            "po_id": po_id,
                            "snapshot_origin": origin,
                            "supplier_id": str(chosen_si["supplier_id"]),
                            "outlet_id": outlet_id,
                            "ingredient_id": ing_id,
                            "order_date": order_date.strftime("%Y-%m-%d"),
                            "expected_delivery_date": expected_date.strftime("%Y-%m-%d"),
                            "ordered_qty": ordered_qty,
                            "delivered_qty": delivered_qty,
                            "remaining_qty": remaining_qty,
                            "unit": unit,
                            "unit_price": unit_price,
                            "total_cost": round(ordered_qty * unit_price, 2),
                            "pack_size": pack,
                            "min_order_qty": moq,
                            "status": po_status,
                            "delay_days": delay_days,
                            "is_synthetic": 1,
                        }
                    )
                    deliv_rows.append(
                        {
                            "delivery_id": f"DEL_{origin.replace('-', '')}_{deliv_counter:04d}",
                            "po_id": po_id,
                            "snapshot_origin": origin,
                            "supplier_id": str(chosen_si["supplier_id"]),
                            "outlet_id": outlet_id,
                            "ingredient_id": ing_id,
                            "scheduled_date": scheduled_date.strftime("%Y-%m-%d"),
                            "expected_qty": remaining_qty,
                            "unit": unit,
                            "delivery_status": deliv_status,
                            "delay_days": delay_days,
                            "is_synthetic": 1,
                        }
                    )
                    deliv_counter += 1

                note = (
                    "Zero pre-origin 28d consumption (seasonal item inactive); zero stock initialized."
                    if avg_daily <= 0.0
                    else f"Pre-origin 28d mean={avg_daily:.3f} {unit}/day; stress-test scenario={scenario_type}."
                )
                label_rows.append(
                    {
                        "snapshot_origin": origin,
                        "outlet_id": outlet_id,
                        "ingredient_id": ing_id,
                        "scenario_type": scenario_type,
                        "target_cover_days": round(target_cover, 3),
                        "pre_origin_daily_consumption": round(avg_daily, 4),
                        "actual_opening_cover_days": actual_cover,
                        "notes": note,
                        "is_test_only": 1,
                    }
                )

    tables: dict[str, pd.DataFrame] = {
        "outlets": outlets,
        "ingredients": ingredients,
        "storage_capacity": storage_capacity,
        "suppliers": suppliers,
        "supplier_items": supplier_items,
        "transfer_costs": transfer_costs,
        "policy_parameters": policy_df,
        "inventory_batches": pd.DataFrame(batch_rows),
        "pending_purchase_orders": pd.DataFrame(po_rows),
        "scheduled_deliveries": pd.DataFrame(deliv_rows),
        "scenario_labels": pd.DataFrame(label_rows),
    }

    report = validate_simulation_tables(tables)

    if write_outputs:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in SCHEMA_TABLES_ORDER:
            tables[name].to_csv(out_dir / f"{name}.csv", index=False)

        if sqlite_path.exists():
            sqlite_path.unlink()
        with sqlite3.connect(sqlite_path) as conn:
            create_schema(conn)
            for name in SCHEMA_TABLES_ORDER:
                tables[name].to_sql(name, conn, if_exists="append", index=False)
                cnt = int(pd.read_sql(f'SELECT COUNT(*) AS n FROM "{name}"', conn)["n"].iloc[0])
                if cnt != len(tables[name]):
                    raise AssertionError(f"SQLite row count mismatch for {name}: {cnt} != {len(tables[name])}")
            fk_errors = conn.execute("PRAGMA foreign_key_check;").fetchall()
            if fk_errors:
                raise AssertionError(f"SQLite foreign key check failed: {fk_errors[:5]}")
            conn.commit()

        metadata = {
            "stage": "Stage 2 — Synthetic Inventory & Supplier Simulation",
            "seed": seed,
            "origins": list(origins),
            "lookback_days": sc.CONSUMPTION_LOOKBACK_DAYS,
            "configured_scenario_probabilities": scenario_probs,
            "row_counts": {name: int(len(tables[name])) for name in SCHEMA_TABLES_ORDER},
            "validation_summary": report,
            "table_sha256": {
                name: hashlib.sha256((out_dir / f"{name}.csv").read_bytes()).hexdigest()
                for name in SCHEMA_TABLES_ORDER
            },
            "disclaimers": [
                config.SYNTHETIC_DATA_NOTE,
                config.HISTORICAL_BACKTEST_NOTE,
                config.RECIPE_ASSUMPTION_NOTE,
                "All opening stock, reorder points, safety stock, and storage capacities use pre-origin 28-day raw consumption only.",
                "scenario_labels is strictly for testing and evaluation; no model, optimizer, or agent may read it.",
            ],
        }
        write_json(metadata, out_dir / "simulation_metadata.json")
        logger.info(
            "Simulation complete (seed=%d): %d batches, %d POs, %d deliveries | all_passed=%s",
            seed,
            len(tables["inventory_batches"]),
            len(tables["pending_purchase_orders"]),
            len(tables["scheduled_deliveries"]),
            report["all_passed"],
        )

    return tables, report


if __name__ == "__main__":
    _, summary = run_simulation()
    print(f"All validation rules passed: {summary['all_passed']} (failed={summary['failed_rules']}/{summary['total_rules']})")
    for chk in summary["checks"]:
        mark = "PASS" if chk["passed"] else "FAIL"
        print(f"  [{mark}] {chk['rule']}: violations={chk['violations']} {chk['detail']}")
