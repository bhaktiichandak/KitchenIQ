"""Stage 3b (v2): Policy-driven 28-day pre-origin warm-up inventory simulation.

DOES NOT modify or delete any Stage 2 ``stress_test_v1`` tables.
All policy parameters come from frozen ``src/inventory/warmup_config.py``
(committed in git BEFORE running this module).

STRICT ANTI-LEAKAGE:
- Only raw historical consumption on dates ``<= origin`` is read.
- Post-origin demand and forecast files are never read.
- ``scenario_labels_v2`` is written strictly for evaluation/testing.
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
from src.inventory import warmup_config as wc
from src.inventory.validate import validate_simulation_tables

logger = get_logger("kitcheniq.warmup_v2")


def _round_up_pack(qty: float, pack: float) -> float:
    return round(math.ceil(max(0.0, qty) / pack - 1e-12) * pack, 6)


def _round_down_pack(qty: float, pack: float) -> float:
    return round(math.floor(max(0.0, qty) / pack + 1e-12) * pack, 6)


def _daily_consumption_matrix(
    raw_sales: pd.DataFrame,
    recipes: pd.DataFrame,
    start_ts: pd.Timestamp,
    end_ts: pd.Timestamp,
) -> pd.DataFrame:
    """Compute exact daily ingredient consumption for ``(start_ts, end_ts]``."""
    sub = raw_sales.loc[
        (raw_sales["date"] > start_ts) & (raw_sales["date"] <= end_ts),
        ["date", "outlet_id", "menu_item_id", "demand_quantity"],
    ].copy()
    if sub.empty:
        raise ValueError(f"No raw_sales rows in ({start_ts.date()}, {end_ts.date()}].")
    if sub["date"].max() > end_ts:
        raise AssertionError("Temporal leakage detected in warm-up consumption window.")
    merged = sub.merge(
        recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]],
        on="menu_item_id",
        how="inner",
        validate="many_to_many",
    )
    merged["consumed_qty"] = merged["demand_quantity"].astype(float) * merged["qty_per_serving"].astype(float)
    return (
        merged.groupby(["date", "outlet_id", "ingredient_id"], as_index=False)["consumed_qty"]
        .sum()
    )


def _build_po_qty(raw_qty: float, moq: float, pack: float, max_cap: float) -> float:
    ordered = _round_up_pack(max(moq, raw_qty), pack)
    if ordered > max_cap:
        ordered = _round_down_pack(max_cap, pack)
    if ordered < moq:
        ordered = _round_up_pack(moq, pack)
    return round(ordered, 6)


def run_warmup_simulation(
    *,
    seed: int = wc.DEFAULT_SEED,
    origins: tuple[str, ...] = config.FORECAST_ORIGINS,
    scenario_probs: dict[str, float] = sc.SCENARIO_PROBABILITIES,
    write_outputs: bool = True,
    out_dir: Path = config.SIMULATED_DATA_DIR,
    sqlite_path: Path = config.SIMULATED_SQLITE_PATH,
) -> tuple[dict[str, pd.DataFrame], dict[str, Any]]:
    """Run deterministic 28-day pre-origin (s, S) warm-up simulation (v2)."""
    rng = np.random.default_rng(seed)

    # Read shared master tables (v1 untouched).
    outlets = read_csv_safe(out_dir / "outlets.csv")
    ingredients = read_csv_safe(out_dir / "ingredients.csv")
    storage_capacity = read_csv_safe(out_dir / "storage_capacity.csv")
    suppliers = read_csv_safe(out_dir / "suppliers.csv")
    supplier_items = read_csv_safe(out_dir / "supplier_items.csv")
    transfer_costs = read_csv_safe(out_dir / "transfer_costs.csv")
    policy_df = read_csv_safe(out_dir / "policy_parameters.csv")

    raw_sales = read_csv_safe(
        config.RAW_SALES_CSV,
        usecols=["date", "outlet_id", "menu_item_id", "demand_quantity"],
        parse_dates=["date"],
    )
    recipes = read_csv_safe(config.RECIPES_CSV)

    policy_map = {
        str(r["param_name"]): float(r["param_value"])
        for _, r in policy_df.iterrows()
        if str(r["param_type"]) in ("float", "int")
    }

    outlet_ids = sorted(outlets["outlet_id"].tolist())
    ing_ids = sorted(ingredients["ingredient_id"].tolist())
    ing_meta = ingredients.set_index("ingredient_id").to_dict("index")

    si_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"]):
        si_groups[(str(oid), str(iid))] = grp.sort_values("supplier_id").to_dict("records")

    scenario_names = list(scenario_probs.keys())
    scenario_weights = [scenario_probs[k] for k in scenario_names]

    batch_rows: list[dict[str, Any]] = []
    po_rows: list[dict[str, Any]] = []
    deliv_rows: list[dict[str, Any]] = []
    label_rows: list[dict[str, Any]] = []
    cons_audit_rows: list[dict[str, Any]] = []

    po_counter = 1
    deliv_counter = 1

    for origin in origins:
        origin_ts = pd.Timestamp(origin)
        warmup_start = origin_ts - pd.Timedelta(days=wc.WARMUP_DAYS)
        pre_warmup_start = warmup_start - pd.Timedelta(days=wc.PRE_WARMUP_LOOKBACK_DAYS)

        # Strictly pre-origin slices only.
        pre_cons_df = _daily_consumption_matrix(raw_sales, recipes, pre_warmup_start, warmup_start)
        warmup_cons_df = _daily_consumption_matrix(raw_sales, recipes, warmup_start, origin_ts)

        pre_avg_map = (
            pre_cons_df.groupby(["outlet_id", "ingredient_id"])["consumed_qty"].sum()
            / float(wc.PRE_WARMUP_LOOKBACK_DAYS)
        ).to_dict()

        warmup_dates = list(pd.date_range(warmup_start + pd.Timedelta(days=1), origin_ts, freq="D"))
        assert len(warmup_dates) == wc.WARMUP_DAYS
        date_to_idx = {d: i for i, d in enumerate(warmup_dates)}

        dem_lookup: dict[tuple[str, str], np.ndarray] = {}
        for (oid, iid), grp in warmup_cons_df.groupby(["outlet_id", "ingredient_id"]):
            arr = np.zeros(wc.WARMUP_DAYS, dtype=np.float64)
            for row in grp.itertuples(index=False):
                di = date_to_idx.get(pd.Timestamp(row.date))
                if di is not None:
                    arr[di] = float(row.consumed_qty)
            dem_lookup[(str(oid), str(iid))] = arr

        n_pairs = len(outlet_ids) * len(ing_ids)
        drawn_scenarios = rng.choice(scenario_names, size=n_pairs, replace=True, p=scenario_weights)
        pair_idx = 0

        for outlet_id in outlet_ids:
            for ing_id in ing_ids:
                scenario_type = str(drawn_scenarios[pair_idx])
                pair_idx += 1

                im = ing_meta[ing_id]
                unit = str(im["unit"])
                storage_cat = str(im["storage_category"])
                shelf_life = int(im["shelf_life_days"])
                perish = str(im["perishability_class"])
                unit_cost = float(im["default_unit_cost"])

                ss_days = float(policy_map[f"safety_stock_days_{perish}_perish"])
                target_cycle = min(
                    float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]),
                    max(1.0, shelf_life * wc.MAX_CYCLE_SHELF_LIFE_FRAC),
                )

                candidates = si_groups[(outlet_id, ing_id)]
                # Choose primary supplier deterministically by lowest unit price (natural baseline policy).
                primary_si = min(candidates, key=lambda r: (float(r["unit_price"]), str(r["supplier_id"])))
                lead_mean = float(primary_si["lead_time_days_mean"])
                lead_sd = float(primary_si["lead_time_days_sd"])
                reliability = float(primary_si["reliability"])
                pack = float(primary_si["pack_size"])
                moq = float(primary_si["min_order_qty"])
                max_cap_sup = float(primary_si["max_supply_capacity"])
                unit_price = float(primary_si["unit_price"])
                sup_id = str(primary_si["supplier_id"])

                # Baseline daily demand strictly BEFORE warm-up starts (no peeking inside warm-up).
                init_daily = float(pre_avg_map.get((outlet_id, ing_id), 0.0))
                dem_series = dem_lookup.get((outlet_id, ing_id), np.zeros(wc.WARMUP_DAYS, dtype=np.float64)).copy()

                # Causal demand shock for shortage_prone inside final days of warm-up.
                if scenario_type == "shortage_prone":
                    dem_series[-wc.SHORTAGE_DEMAND_SHOCK_DAYS :] *= wc.SHORTAGE_DEMAND_SHOCK_MULT

                # Initialize opening stock at day -28 using order-up-to level S (two staggered batches).
                init_S = init_daily * (ss_days + lead_mean + target_cycle)
                batches: list[dict[str, Any]] = []
                if init_S > 0.0:
                    b1_qty = round(init_S * 0.45, 6)
                    b2_qty = round(init_S - b1_qty, 6)
                    age1 = max(1, min(shelf_life - 1, int(round(shelf_life * 0.4))))
                    age2 = max(1, min(shelf_life - 1, int(round(shelf_life * 0.15))))
                    p1 = warmup_dates[0] - pd.Timedelta(days=age1)
                    p2 = warmup_dates[0] - pd.Timedelta(days=age2)
                    batches.append({"qty": b1_qty, "proc_date": p1, "exp_date": p1 + pd.Timedelta(days=shelf_life)})
                    batches.append({"qty": b2_qty, "proc_date": p2, "exp_date": p2 + pd.Timedelta(days=shelf_life)})

                init_stock = sum(float(b["qty"]) for b in batches)
                arrived_total = 0.0
                served_total = 0.0
                expired_total = 0.0
                unmet_total = 0.0

                # Track POs placed during warm-up: list of dicts
                open_pos: list[dict[str, Any]] = []
                history_obs: list[float] = [init_daily] * 7

                for t, cur_date in enumerate(warmup_dates):
                    # 1. Start-of-day deliveries arrive.
                    still_open: list[dict[str, Any]] = []
                    for po in open_pos:
                        if po["arrival_date"] <= cur_date and po["remaining_qty"] > 1e-9:
                            qty_in = po["remaining_qty"]
                            if po["partial_remaining"] > 1e-9 and not po["first_part_arrived"]:
                                # First partial tranche arrives today; remainder scheduled later.
                                first_qty = po["first_part_qty"]
                                batches.append({
                                    "qty": first_qty,
                                    "proc_date": cur_date,
                                    "exp_date": cur_date + pd.Timedelta(days=shelf_life),
                                })
                                arrived_total += first_qty
                                po["delivered_qty"] = round(po["delivered_qty"] + first_qty, 6)
                                po["remaining_qty"] = round(po["ordered_qty"] - po["delivered_qty"], 6)
                                po["first_part_arrived"] = True
                                po["arrival_date"] = cur_date + pd.Timedelta(days=po["second_part_delay"])
                                po["status"] = "partially_delivered"
                                po["delivery_status"] = "partial_remaining"
                                still_open.append(po)
                            else:
                                batches.append({
                                    "qty": qty_in,
                                    "proc_date": cur_date,
                                    "exp_date": cur_date + pd.Timedelta(days=shelf_life),
                                })
                                arrived_total += qty_in
                                po["delivered_qty"] = po["ordered_qty"]
                                po["remaining_qty"] = 0.0
                        else:
                            still_open.append(po)
                    open_pos = still_open

                    # 2. Remove expired batches (expiry_date < cur_date).
                    live_batches: list[dict[str, Any]] = []
                    for b in batches:
                        if b["exp_date"] < cur_date:
                            expired_total += float(b["qty"])
                        elif b["qty"] > 1e-9:
                            live_batches.append(b)
                    batches = live_batches

                    # 3. Serve actual pre-origin day's demand strictly FEFO.
                    batches.sort(key=lambda b: b["exp_date"])
                    rem_dem = float(dem_series[t])
                    for b in batches:
                        if rem_dem <= 1e-12:
                            break
                        take = min(float(b["qty"]), rem_dem)
                        b["qty"] = float(b["qty"]) - take
                        rem_dem -= take
                        served_total += take
                    if rem_dem > 1e-12:
                        unmet_total += rem_dem
                    batches = [b for b in batches if b["qty"] > 1e-9]

                    # 4. Update trailing average strictly from days <= cur_date.
                    history_obs.append(float(dem_series[t]))
                    avg_daily = float(np.mean(history_obs[-wc.PRE_WARMUP_LOOKBACK_DAYS :]))

                    # 5. Continuous-review (s, S) reorder decision.
                    ss = avg_daily * ss_days
                    rop = ss + avg_daily * lead_mean
                    order_up_to = rop + avg_daily * target_cycle

                    on_hand = sum(float(b["qty"]) for b in batches)
                    on_order = sum(float(p["remaining_qty"]) for p in open_pos)
                    inv_pos = on_hand + on_order

                    trigger_normal = (avg_daily > 0.0) and (inv_pos <= rop)
                    # Causal over-order perturbation for excess scenario (arrives near origin).
                    trigger_excess = (scenario_type == "excess") and (avg_daily > 0.0) and (t == wc.WARMUP_DAYS - 3)

                    if trigger_normal or trigger_excess:
                        if trigger_excess:
                            raw_order = avg_daily * float(rng.uniform(*wc.EXCESS_OVERORDER_DAYS_RANGE))
                        else:
                            raw_order = max(0.0, order_up_to - inv_pos)
                        ordered_qty = _build_po_qty(raw_order, moq, pack, max_cap_sup)

                        base_lead = max(1, int(round(lead_mean)))
                        lt_jitter = int(round(float(rng.normal(0.0, lead_sd))))
                        unreliable = bool(rng.random() > reliability)
                        extra_delay = int(rng.integers(wc.WARMUP_MISSED_EXTRA_DELAY_RANGE[0], wc.WARMUP_MISSED_EXTRA_DELAY_RANGE[1] + 1)) if unreliable else 0
                        if scenario_type == "shortage_prone" and t >= wc.WARMUP_DAYS - 10:
                            extra_delay += int(rng.integers(wc.SHORTAGE_EXTRA_DELAY_RANGE[0], wc.SHORTAGE_EXTRA_DELAY_RANGE[1] + 1))
                        if trigger_excess:
                            # Ensure accidental over-order lands before/on origin so excess is realized.
                            actual_lead = 1
                            extra_delay = 0
                            unreliable = False
                        else:
                            actual_lead = max(1, base_lead + lt_jitter) + extra_delay

                        expected_date = cur_date + pd.Timedelta(days=base_lead)
                        arrival_date = cur_date + pd.Timedelta(days=actual_lead)

                        partial_flag = (not trigger_excess) and unreliable and (float(rng.random()) < wc.WARMUP_PARTIAL_FILL_PROB_WHEN_UNRELIABLE) and (ordered_qty >= 2.0 * pack)
                        if partial_flag:
                            frac = float(rng.uniform(*wc.WARMUP_PARTIAL_FILL_FRACTION_RANGE))
                            first_packs = max(1, min(int(round(ordered_qty / pack)) - 1, int(round((ordered_qty * frac) / pack))))
                            first_qty = round(first_packs * pack, 6)
                            second_qty = round(ordered_qty - first_qty, 6)
                            second_delay = int(rng.integers(1, 4))
                        else:
                            first_qty = 0.0
                            second_qty = 0.0
                            second_delay = 0

                        po_status = "delayed" if extra_delay > 0 else "on_time"
                        deliv_status = "delayed" if extra_delay > 0 else "scheduled_on_time"

                        open_pos.append({
                            "order_date": cur_date,
                            "expected_date": expected_date,
                            "arrival_date": arrival_date,
                            "ordered_qty": ordered_qty,
                            "delivered_qty": 0.0,
                            "remaining_qty": ordered_qty,
                            "partial_remaining": second_qty,
                            "first_part_qty": first_qty,
                            "first_part_arrived": False,
                            "second_part_delay": second_delay,
                            "delay_days": max(0, int((arrival_date - expected_date).days)),
                            "status": po_status,
                            "delivery_status": deliv_status,
                        })

                # Exact end-of-warm-up conservation check (before final snapshot formatting).
                end_physical = sum(float(b["qty"]) for b in batches)
                cons_err = abs(end_physical - (init_stock + arrived_total - served_total - expired_total))
                cons_audit_rows.append({
                    "snapshot_origin": origin,
                    "outlet_id": outlet_id,
                    "ingredient_id": ing_id,
                    "init_stock": round(init_stock, 6),
                    "arrived_total": round(arrived_total, 6),
                    "served_total": round(served_total, 6),
                    "expired_total": round(expired_total, 6),
                    "unmet_total": round(unmet_total, 6),
                    "end_physical": round(end_physical, 6),
                    "conservation_error": float(cons_err),
                })

                # Causal perturbation for delayed_delivery at origin boundary.
                if scenario_type == "delayed_delivery" and avg_daily > 0.0:
                    extra = int(rng.integers(wc.DELAYED_PO_EXTRA_DAYS_RANGE[0], wc.DELAYED_PO_EXTRA_DAYS_RANGE[1] + 1))
                    if open_pos:
                        target_po = open_pos[0]
                        target_po["arrival_date"] = max(origin_ts + pd.Timedelta(days=1), target_po["arrival_date"]) + pd.Timedelta(days=extra)
                        target_po["delay_days"] = max(1, int((target_po["arrival_date"] - target_po["expected_date"]).days))
                        target_po["status"] = "delayed"
                        target_po["delivery_status"] = "delayed"
                    else:
                        # Create a delayed in-transit replenishment PO placed right before origin.
                        raw_order = max(moq, avg_daily * target_cycle)
                        ordered_qty = _build_po_qty(raw_order, moq, pack, max_cap_sup)
                        base_lead = max(1, int(round(lead_mean)))
                        order_date = origin_ts - pd.Timedelta(days=1)
                        expected_date = order_date + pd.Timedelta(days=base_lead)
                        arrival_date = max(origin_ts + pd.Timedelta(days=1), expected_date) + pd.Timedelta(days=extra)
                        open_pos.append({
                            "order_date": order_date,
                            "expected_date": expected_date,
                            "arrival_date": arrival_date,
                            "ordered_qty": ordered_qty,
                            "delivered_qty": 0.0,
                            "remaining_qty": ordered_qty,
                            "partial_remaining": 0.0,
                            "first_part_qty": 0.0,
                            "first_part_arrived": False,
                            "second_part_delay": 0,
                            "delay_days": max(1, int((arrival_date - expected_date).days)),
                            "status": "delayed",
                            "delivery_status": "delayed",
                        })

                # Causal perturbation for near_expiry: age oldest positive batch to 1..2 days left.
                if scenario_type == "near_expiry" and batches:
                    batches.sort(key=lambda b: b["exp_date"])
                    days_left = int(rng.integers(wc.NEAR_EXPIRY_DAYS_LEFT_RANGE[0], min(wc.NEAR_EXPIRY_DAYS_LEFT_RANGE[1], max(1, shelf_life - 1)) + 1))
                    new_exp = origin_ts + pd.Timedelta(days=days_left)
                    batches[0]["exp_date"] = new_exp
                    batches[0]["proc_date"] = new_exp - pd.Timedelta(days=shelf_life)

                # Compute final policy levels strictly from <= origin trailing average.
                final_avg = float(np.mean(history_obs[-wc.PRE_WARMUP_LOOKBACK_DAYS :]))
                final_ss = round(final_avg * ss_days, 3)
                final_rop = round(final_ss + final_avg * lead_mean, 3)
                item_max_cap = round(max(sc.ITEM_MIN_CAPACITY_QTY, final_avg * sc.ITEM_MAX_CAPACITY_DAYS[storage_cat]), 3)

                # Emit inventory_batches_v2 rows.
                if not batches:
                    proc_d = origin_ts - pd.Timedelta(days=min(5, max(1, shelf_life // 2)))
                    exp_d = proc_d + pd.Timedelta(days=shelf_life)
                    batch_rows.append({
                        "snapshot_origin": origin,
                        "outlet_id": outlet_id,
                        "ingredient_id": ing_id,
                        "batch_id": f"BV2_{origin.replace('-', '')}_{outlet_id}_{ing_id}_01",
                        "available_qty": 0.0,
                        "reserved_qty": 0.0,
                        "available_to_use_qty": 0.0,
                        "unit": unit,
                        "procurement_date": proc_d.strftime("%Y-%m-%d"),
                        "expiry_date": exp_d.strftime("%Y-%m-%d"),
                        "shelf_life_days": shelf_life,
                        "storage_category": storage_cat,
                        "reorder_point": final_rop,
                        "safety_stock": final_ss,
                        "max_storage_capacity": item_max_cap,
                        "unit_cost": unit_cost,
                        "wastage_qty": round(expired_total, 3),
                        "is_synthetic": 1,
                    })
                else:
                    batches.sort(key=lambda b: b["exp_date"])
                    for b_idx, b in enumerate(batches):
                        b_qty = round(float(b["qty"]), 3)
                        res_frac = float(rng.uniform(*wc.RESERVED_FRACTION_RANGE))
                        reserved = round(b_qty * res_frac, 3)
                        usable = round(max(0.0, b_qty - reserved), 3)
                        wastage_share = round(expired_total, 3) if b_idx == 0 else 0.0
                        batch_rows.append({
                            "snapshot_origin": origin,
                            "outlet_id": outlet_id,
                            "ingredient_id": ing_id,
                            "batch_id": f"BV2_{origin.replace('-', '')}_{outlet_id}_{ing_id}_{b_idx + 1:02d}",
                            "available_qty": b_qty,
                            "reserved_qty": reserved,
                            "available_to_use_qty": usable,
                            "unit": unit,
                            "procurement_date": b["proc_date"].strftime("%Y-%m-%d"),
                            "expiry_date": b["exp_date"].strftime("%Y-%m-%d"),
                            "shelf_life_days": shelf_life,
                            "storage_category": storage_cat,
                            "reorder_point": final_rop,
                            "safety_stock": final_ss,
                            "max_storage_capacity": item_max_cap,
                            "unit_cost": unit_cost,
                            "wastage_qty": wastage_share,
                            "is_synthetic": 1,
                        })

                # Emit in-transit POs & scheduled deliveries at origin.
                for po in open_pos:
                    if po["remaining_qty"] <= 1e-6:
                        continue
                    po_id = f"POV2_{origin.replace('-', '')}_{po_counter:04d}"
                    po_counter += 1
                    sched_d = max(origin_ts + pd.Timedelta(days=1), po["arrival_date"])
                    po_rows.append({
                        "po_id": po_id,
                        "snapshot_origin": origin,
                        "supplier_id": sup_id,
                        "outlet_id": outlet_id,
                        "ingredient_id": ing_id,
                        "order_date": po["order_date"].strftime("%Y-%m-%d"),
                        "expected_delivery_date": po["expected_date"].strftime("%Y-%m-%d"),
                        "ordered_qty": round(float(po["ordered_qty"]), 6),
                        "delivered_qty": round(float(po["delivered_qty"]), 6),
                        "remaining_qty": round(float(po["remaining_qty"]), 6),
                        "unit": unit,
                        "unit_price": unit_price,
                        "total_cost": round(float(po["ordered_qty"]) * unit_price, 2),
                        "pack_size": pack,
                        "min_order_qty": moq,
                        "status": str(po["status"]),
                        "delay_days": int(po["delay_days"]),
                        "is_synthetic": 1,
                    })
                    deliv_rows.append({
                        "delivery_id": f"DELV2_{origin.replace('-', '')}_{deliv_counter:04d}",
                        "po_id": po_id,
                        "snapshot_origin": origin,
                        "supplier_id": sup_id,
                        "outlet_id": outlet_id,
                        "ingredient_id": ing_id,
                        "scheduled_date": sched_d.strftime("%Y-%m-%d"),
                        "expected_qty": round(float(po["remaining_qty"]), 6),
                        "unit": unit,
                        "delivery_status": str(po["delivery_status"]),
                        "delay_days": int(po["delay_days"]),
                        "is_synthetic": 1,
                    })
                    deliv_counter += 1

                actual_cover = round(end_physical / final_avg, 3) if final_avg > 0.0 else 0.0
                target_cover = round(ss_days + lead_mean + target_cycle, 3)
                label_rows.append({
                    "snapshot_origin": origin,
                    "outlet_id": outlet_id,
                    "ingredient_id": ing_id,
                    "scenario_type": scenario_type,
                    "target_cover_days": target_cover,
                    "pre_origin_daily_consumption": round(final_avg, 4),
                    "actual_opening_cover_days": actual_cover,
                    "notes": f"Warm-up 28d (s,S) policy; open_pos={len(open_pos)}; scenario={scenario_type}.",
                    "is_test_only": 1,
                })

    v2_tables = {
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
    warmup_audit = pd.DataFrame(cons_audit_rows)

    report = validate_simulation_tables(v2_tables)
    max_warmup_cons_err = float(warmup_audit["conservation_error"].max())

    if write_outputs:
        write_map = {
            "inventory_batches_v2": v2_tables["inventory_batches"],
            "pending_purchase_orders_v2": v2_tables["pending_purchase_orders"],
            "scheduled_deliveries_v2": v2_tables["scheduled_deliveries"],
            "scenario_labels_v2": v2_tables["scenario_labels"],
            "warmup_conservation_v2": warmup_audit,
        }
        for name, df in write_map.items():
            df.to_csv(out_dir / f"{name}.csv", index=False)

        with sqlite3.connect(sqlite_path) as conn:
            for name, df in write_map.items():
                df.to_sql(name, conn, if_exists="replace", index=False)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_batches_v2_origin_oi ON inventory_batches_v2 (snapshot_origin, outlet_id, ingredient_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pos_v2_origin ON pending_purchase_orders_v2 (snapshot_origin, outlet_id, ingredient_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_deliv_v2_origin_date ON scheduled_deliveries_v2 (snapshot_origin, scheduled_date);")
            conn.commit()

        meta = {
            "stage": "Stage 3b — Warm-Up Policy-Driven Inventory Simulation (v2)",
            "seed": seed,
            "origins": list(origins),
            "warmup_days": wc.WARMUP_DAYS,
            "pre_warmup_lookback_days": wc.PRE_WARMUP_LOOKBACK_DAYS,
            "frozen_policy_config": {
                "target_cycle_days_by_perish": wc.TARGET_CYCLE_DAYS_BY_PERISH,
                "max_cycle_shelf_life_frac": wc.MAX_CYCLE_SHELF_LIFE_FRAC,
                "shortage_demand_shock_days": wc.SHORTAGE_DEMAND_SHOCK_DAYS,
                "shortage_demand_shock_mult": wc.SHORTAGE_DEMAND_SHOCK_MULT,
                "delayed_po_extra_days_range": list(wc.DELAYED_PO_EXTRA_DAYS_RANGE),
                "excess_overorder_days_range": list(wc.EXCESS_OVERORDER_DAYS_RANGE),
                "near_expiry_days_left_range": list(wc.NEAR_EXPIRY_DAYS_LEFT_RANGE),
            },
            "row_counts": {k: int(len(v)) for k, v in write_map.items()},
            "max_warmup_conservation_error": max_warmup_cons_err,
            "validation_summary": report,
            "table_sha256": {
                k: hashlib.sha256((out_dir / f"{k}.csv").read_bytes()).hexdigest()
                for k in write_map
            },
            "disclaimers": [
                config.SYNTHETIC_DATA_NOTE,
                config.HISTORICAL_BACKTEST_NOTE,
                config.RECIPE_ASSUMPTION_NOTE,
                "v1 tables are preserved untouched as stress_test_v1.",
                "scenario_labels_v2 is strictly for testing and evaluation; no model, optimizer, or agent may read it.",
            ],
        }
        write_json(meta, out_dir / "simulation_v2_metadata.json")
        logger.info(
            "Warm-up v2 complete (seed=%d): %d batches, %d POs, %d deliveries | max_cons_err=%.2e | all_passed=%s",
            seed,
            len(v2_tables["inventory_batches"]),
            len(v2_tables["pending_purchase_orders"]),
            len(v2_tables["scheduled_deliveries"]),
            max_warmup_cons_err,
            report["all_passed"],
        )

    return {**v2_tables, "warmup_conservation_v2": warmup_audit}, report


if __name__ == "__main__":
    tables, summary = run_warmup_simulation()
    print(f"All validation rules passed: {summary['all_passed']} (failed={summary['failed_rules']}/{summary['total_rules']})")
    print(f"Max warm-up conservation error: {tables['warmup_conservation_v2']['conservation_error'].max():.3e}")
    for chk in summary["checks"]:
        mark = "PASS" if chk["passed"] else "FAIL"
        print(f"  [{mark}] {chk['rule']}: violations={chk['violations']} {chk['detail']}")
