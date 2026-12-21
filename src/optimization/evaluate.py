"""Stage 4 Common-Random-Numbers (CRN) policy evaluation & sensitivity analysis.

Compares three policies under identical conditions (promotions EXCLUDED from headline):
  1. ``do_nothing`` — opening stock + existing scheduled deliveries only.
  2. ``baseline_sS`` — frozen continuous-review (s, S) policy during the 7-day horizon.
  3. ``proposed_heuristic`` — proposed transfers + POs applied as if approved.

All numbers are **simulations on synthetic data** (historical backtest replay;
upstream forecasts **use realized weather, so results are optimistic**).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json
from src.inventory import risk_config as rc
from src.inventory import warmup_config as wc
from src.inventory.risk import (
    _parse_bool,
    build_recipe_matrix,
    build_residual_tensor,
    load_validation_and_test_residuals,
    sample_delivery_arrivals,
    sample_menu_and_ingredient_demand,
)
from src.optimization import opt_config as oc
from src.optimization.engine import compute_unit_stockout_penalties, generate_recommendations
from src.optimization.models import Recommendation

logger = get_logger("kitcheniq.opt_eval")


def _round_up_pack(qty: float, pack: float) -> float:
    return round(math.ceil(max(0.0, qty) / pack - 1e-12) * pack, 6)


def _round_down_pack(qty: float, pack: float) -> float:
    return round(math.floor(max(0.0, qty) / pack + 1e-12) * pack, 6)


def _simulate_policy_paths(
    *,
    policy: str,
    origin: str,
    dates: list[pd.Timestamp],
    outlet_ids: list[str],
    ingredient_ids: list[str],
    ing_meta: pd.DataFrame,
    opening_batches: pd.DataFrame,
    demand_paths: np.ndarray,
    base_scheduled_arrivals: np.ndarray,
    base_scheduled_in_transit: np.ndarray,
    supplier_items: pd.DataFrame,
    transfer_costs: pd.DataFrame,
    policy_map: dict[str, float],
    recs_origin: list[Recommendation],
    penalties: dict[str, float],
    base_p50_ing_daily: np.ndarray,
    crn_po_jitters: dict[tuple[str, str], np.ndarray],
    crn_po_unrel: dict[tuple[str, str], np.ndarray],
    crn_po_extra_delay: dict[tuple[str, str], np.ndarray],
) -> dict[str, Any]:
    """Run vectorized 7-day FEFO simulation for one policy & origin with CRN draws."""
    n_sims, h_days, n_outlets, n_ings = demand_paths.shape
    start_ts = dates[0]

    sl_map = dict(zip(ing_meta["ingredient_id"], ing_meta["shelf_life_days"].astype(int)))
    cost_map = dict(zip(ing_meta["ingredient_id"], ing_meta["default_unit_cost"].astype(float)))
    perish_map = dict(zip(ing_meta["ingredient_id"], ing_meta["perishability_class"]))

    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}

    # Primary supplier lookup for baseline (s, S) policy (lowest unit_price).
    primary_si: dict[tuple[str, str], Any] = {}
    for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"]):
        best_r = grp.sort_values(["unit_price", "supplier_id"]).iloc[0]
        primary_si[(str(oid), str(iid))] = best_r

    # Pre-index proposed transfers & POs (promotions strictly excluded!).
    tr_out = np.zeros((n_sims, h_days, n_outlets, n_ings), dtype=np.float64)
    tr_in = np.zeros((n_sims, h_days, n_outlets, n_ings), dtype=np.float64)
    prop_po_arr = np.zeros((n_sims, h_days, n_outlets, n_ings), dtype=np.float64)
    prop_po_in_transit = np.zeros((n_sims, n_outlets, n_ings), dtype=np.float64)
    total_transfer_cost = 0.0
    total_prop_po_cost = 0.0

    sl_map = dict(zip(ing_meta["ingredient_id"], ing_meta["shelf_life_days"].astype(int)))

    if policy == "proposed_heuristic":
        for rec in recs_origin:
            if rec.type == "transfer":
                d_i = o_idx[rec.counterparty_id]
                r_i = o_idx[rec.outlet_id]
                ii = i_idx[rec.ingredient_id]
                arr_off = max(0, min(h_days - 1, int((pd.Timestamp(rec.arrival_date) - start_ts).days)))
                tr_out[:, 0, d_i, ii] += rec.quantity
                tr_in[:, arr_off, r_i, ii] += rec.quantity
                total_transfer_cost += rec.cost_inr
            elif rec.type == "purchase_order":
                r_i = o_idx[rec.outlet_id]
                ii = i_idx[rec.ingredient_id]
                arr_off = max(0, int((pd.Timestamp(rec.arrival_date) - start_ts).days))
                key = (rec.outlet_id, rec.ingredient_id)
                jit = crn_po_jitters[key][:n_sims]
                unrel = crn_po_unrel[key][:n_sims]
                exd = crn_po_extra_delay[key][:n_sims]
                eff_off = np.maximum(0, arr_off + jit + np.where(unrel, exd, 0))
                in_win = eff_off < h_days
                if np.any(in_win):
                    sims_in = np.nonzero(in_win)[0]
                    np.add.at(prop_po_arr, (sims_in, eff_off[in_win], r_i, ii), rec.quantity)
                # Exclude cancelled/failed orders and items that would be expired on arrival (shelf_life > 0).
                beyond = eff_off >= h_days
                if np.any(beyond) and sl_map[rec.ingredient_id] > 0:
                    prop_po_in_transit[beyond, r_i, ii] += rec.quantity
                total_prop_po_cost += rec.cost_inr

    # Pre-index opening batches
    b_o = opening_batches.loc[opening_batches["snapshot_origin"] == origin].copy()
    b_o["exp_ts"] = pd.to_datetime(b_o["expiry_date"])
    grouped_b = {(str(o), str(ig)): grp.sort_values("exp_ts") for (o, ig), grp in b_o.groupby(["outlet_id", "ingredient_id"])}

    # Accumulators (averaged across sims for cost report)
    sum_dem = 0.0
    sum_unmet = 0.0
    sum_holding_cost = 0.0
    sum_proc_cost = float(total_prop_po_cost)
    sum_waste_qty = 0.0
    sum_waste_cost = 0.0
    sum_salvage_qty = 0.0
    sum_salvage_credit = 0.0
    sum_in_transit_qty = 0.0
    sum_in_transit_credit = 0.0
    sum_penalty_cost = 0.0
    stockout_cases_prob: dict[tuple[str, str], float] = {}
    stockout_case_count = 0.0

    for oi, oid in enumerate(outlet_ids):
        for ii, iid in enumerate(ingredient_ids):
            shelf_life = int(sl_map[iid])
            u_cost = float(cost_map[iid])
            u_pen = float(penalties[iid])
            perish = str(perish_map[iid])
            ss_days = float(policy_map[f"safety_stock_days_{perish}_perish"])
            target_cycle = min(
                float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]),
                max(1.0, shelf_life * wc.MAX_CYCLE_SHELF_LIFE_FRAC),
            )

            b_df = grouped_b.get((oid, iid))
            if b_df is not None and not b_df.empty:
                init_qtys = b_df["available_to_use_qty"].to_numpy(dtype=np.float64)
                init_exp_offs = (b_df["exp_ts"] - start_ts).dt.days.to_numpy(dtype=int)
            else:
                init_qtys = np.zeros(0, dtype=np.float64)
                init_exp_offs = np.zeros(0, dtype=int)

            n_init = len(init_qtys)
            n_slots = n_init + h_days
            stock = np.zeros((n_sims, n_slots), dtype=np.float64)
            exp_offs = np.empty(n_slots, dtype=int)
            if n_init > 0:
                stock[:, :n_init] = init_qtys[None, :]
                exp_offs[:n_init] = init_exp_offs
            for h in range(h_days):
                exp_offs[n_init + h] = h + shelf_life

            fefo_order = np.argsort(exp_offs, kind="stable")
            exp_sorted = exp_offs[fefo_order]
            stock_sorted = stock[:, fefo_order]
            arr_slots = [int(np.nonzero(fefo_order == (n_init + h))[0][0]) for h in range(h_days)]

            dem = demand_paths[:, :, oi, ii]
            arr_base = base_scheduled_arrivals[:, :, oi, ii] + tr_in[:, :, oi, ii] + prop_po_arr[:, :, oi, ii]
            outbound = tr_out[:, :, oi, ii]

            # Dynamic (s, S) orders during the horizon for baseline_sS policy
            dyn_arr = np.zeros((n_sims, h_days), dtype=np.float64)
            dyn_in_transit = np.zeros(n_sims, dtype=np.float64)
            on_order_rem = np.zeros(n_sims, dtype=np.float64)
            si_row = primary_si[(oid, iid)]
            lt_mean = float(si_row["lead_time_days_mean"])
            base_lt = max(1, int(math.ceil(lt_mean)))
            pack = float(si_row["pack_size"])
            moq = float(si_row["min_order_qty"])
            max_cap = float(si_row["max_supply_capacity"])
            unit_price = float(si_row["unit_price"])
            key = (oid, iid)
            jit_all = crn_po_jitters[key][:n_sims]
            unrel_all = crn_po_unrel[key][:n_sims]
            exd_all = crn_po_extra_delay[key][:n_sims]

            # Track scheduled arrivals of baseline POs per sim
            in_transit_po_arr = np.zeros((n_sims, h_days + 10), dtype=np.float64)
            if policy == "baseline_sS":
                # Seed with existing scheduled deliveries remaining balance
                for h in range(h_days):
                    in_transit_po_arr[:, h] += base_scheduled_arrivals[:, h, oi, ii]

            avg_daily_fc = float(np.mean(base_p50_ing_daily[:, oi, ii]))
            rop_val = avg_daily_fc * (ss_days + lt_mean)
            s_max_val = rop_val + avg_daily_fc * target_cycle

            expired_tot = np.zeros(n_sims, dtype=np.float64)
            unmet_tot = np.zeros(n_sims, dtype=np.float64)
            so_any = np.zeros(n_sims, dtype=bool)
            end_stock_days_sum = np.zeros(n_sims, dtype=np.float64)
            proc_cost_oi = np.zeros(n_sims, dtype=np.float64)

            for h in range(h_days):
                # 1. Arrivals + outbound transfers
                stock_sorted[:, arr_slots[h]] += arr_base[:, h] + dyn_arr[:, h]
                if np.any(outbound[:, h] > 0.0):
                    rem_out = outbound[:, h].copy()
                    for col in range(n_slots):
                        if not np.any(rem_out > 0.0):
                            break
                        take = np.minimum(stock_sorted[:, col], rem_out)
                        stock_sorted[:, col] -= take
                        rem_out -= take

                # 2. Expiry removal
                exp_mask = exp_sorted < h
                if np.any(exp_mask):
                    expired_tot += stock_sorted[:, exp_mask].sum(axis=1)
                    stock_sorted[:, exp_mask] = 0.0

                # 3. Serve demand FEFO
                rem_dem = dem[:, h].copy()
                for col in range(n_slots):
                    if not np.any(rem_dem > 0.0):
                        break
                    take = np.minimum(stock_sorted[:, col], rem_dem)
                    stock_sorted[:, col] -= take
                    rem_dem -= take
                rem_dem = np.maximum(0.0, rem_dem)
                unmet_tot += rem_dem
                so_any |= rem_dem > rc.STOCKOUT_TOLERANCE

                day_end = stock_sorted.sum(axis=1)
                end_stock_days_sum += day_end

                # 4. Baseline (s, S) reorder check (only triggers when IP <= s)
                if policy == "baseline_sS" and avg_daily_fc > 0.0:
                    on_order_now = in_transit_po_arr[:, h + 1 :].sum(axis=1)
                    inv_pos = day_end + on_order_now
                    trigger = inv_pos <= rop_val
                    if np.any(trigger):
                        raw_ord = np.maximum(moq, s_max_val - inv_pos)
                        ord_qty = np.where(
                            trigger,
                            np.minimum(
                                _round_down_pack(max_cap, pack),
                                np.ceil(raw_ord / pack - 1e-12) * pack,
                            ),
                            0.0,
                        )
                        ord_qty = np.where(trigger & (ord_qty < moq), _round_up_pack(moq, pack), ord_qty)
                        proc_cost_oi += ord_qty * unit_price
                        eff_arr = np.maximum(h + 1, h + base_lt + jit_all + np.where(unrel_all, exd_all, 0))
                        for s_i in np.nonzero(trigger)[0]:
                            a_idx = int(eff_arr[s_i])
                            if a_idx < h_days:
                                dyn_arr[s_i, a_idx] += ord_qty[s_i]
                            elif shelf_life > 0:
                                # Ordered but not yet received at end of horizon (unexpired on arrival).
                                dyn_in_transit[s_i] += ord_qty[s_i]
                            if a_idx < in_transit_po_arr.shape[1]:
                                in_transit_po_arr[s_i, a_idx] += ord_qty[s_i]

            end_unexpired_mask = exp_sorted >= (h_days - 1)
            end_unexpired_qty = stock_sorted[:, end_unexpired_mask].sum(axis=1)
            # Identical rule across all 3 policies: pre-origin still-in-transit + policy orders still in transit.
            in_transit_end_qty = (
                base_scheduled_in_transit[:, oi, ii]
                + prop_po_in_transit[:, oi, ii]
                + dyn_in_transit
            )

            sum_dem += float(dem.sum(axis=1).mean())
            sum_unmet += float(unmet_tot.mean())
            sum_holding_cost += float((end_stock_days_sum * u_cost * oc.HOLDING_COST_RATE_PER_DAY).mean())
            sum_proc_cost += float(proc_cost_oi.mean())
            sum_waste_qty += float(expired_tot.mean())
            sum_waste_cost += float((expired_tot * u_cost * oc.EXPIRY_WASTE_COST_MULT).mean())
            sum_salvage_qty += float(end_unexpired_qty.mean())
            sum_salvage_credit += float((end_unexpired_qty * u_cost).mean())
            sum_in_transit_qty += float(in_transit_end_qty.mean())
            sum_in_transit_credit += float((in_transit_end_qty * u_cost).mean())
            sum_penalty_cost += float((unmet_tot * u_pen).mean())
            p_so = float(so_any.mean())
            stockout_cases_prob[(oid, iid)] = p_so
            stockout_case_count += p_so

    service_level = 100.0 * (1.0 - sum_unmet / max(sum_dem, 1e-9)) if sum_dem > 0.0 else 100.0
    total_cost_no_salvage = sum_holding_cost + sum_proc_cost + total_transfer_cost + sum_waste_cost + sum_penalty_cost
    total_cost_with_salvage = total_cost_no_salvage - sum_salvage_credit
    total_cost_with_salvage_and_intransit = total_cost_with_salvage - sum_in_transit_credit

    return {
        "policy": policy,
        "origin": origin,
        "demand_qty": sum_dem,
        "unmet_demand_qty": sum_unmet,
        "stockout_cases": stockout_case_count,
        "n_cases": len(outlet_ids) * len(ingredient_ids),
        "service_level_pct": service_level,
        "holding_cost_inr": sum_holding_cost,
        "procurement_cost_inr": sum_proc_cost,
        "transfer_cost_inr": float(total_transfer_cost),
        "expiry_waste_qty": sum_waste_qty,
        "expiry_waste_cost_inr": sum_waste_cost,
        "ending_unexpired_qty": sum_salvage_qty,
        "salvage_credit_inr": sum_salvage_credit,
        "in_transit_qty": sum_in_transit_qty,
        "in_transit_credit_inr": sum_in_transit_credit,
        "stockout_penalty_cost_inr": sum_penalty_cost,
        "total_simulated_cost_inr": total_cost_no_salvage,
        "total_cost_with_salvage_inr": total_cost_with_salvage,
        "total_cost_with_salvage_and_intransit_inr": total_cost_with_salvage_and_intransit,
        "stockout_prob_map": stockout_cases_prob,
    }


def _aggregate_policy_rows(rows: list[dict[str, Any]], penalty_mult: float = 1.0) -> dict[str, Any]:
    sum_dem = sum(r["demand_qty"] for r in rows)
    sum_unmet = sum(r["unmet_demand_qty"] for r in rows)
    sum_so = sum(r["stockout_cases"] for r in rows)
    n_cases = sum(r["n_cases"] for r in rows)
    hold = sum(r["holding_cost_inr"] for r in rows)
    proc = sum(r["procurement_cost_inr"] for r in rows)
    tr = sum(r["transfer_cost_inr"] for r in rows)
    wq = sum(r["expiry_waste_qty"] for r in rows)
    wc_inr = sum(r["expiry_waste_cost_inr"] for r in rows)
    sal_qty = sum(r["ending_unexpired_qty"] for r in rows)
    sal_inr = sum(r["salvage_credit_inr"] for r in rows)
    it_qty = sum(r["in_transit_qty"] for r in rows)
    it_inr = sum(r["in_transit_credit_inr"] for r in rows)
    pen = sum(r["stockout_penalty_cost_inr"] for r in rows) * penalty_mult
    tot_no_sal = hold + proc + tr + wc_inr + pen
    tot_with_sal = tot_no_sal - sal_inr
    tot_with_both = tot_with_sal - it_inr
    return {
        "policy": rows[0]["policy"],
        "stockout_freq_pct": round(100.0 * sum_so / max(1, n_cases), 2),
        "unmet_demand_qty": round(sum_unmet, 2),
        "service_level_pct": round(100.0 * (1.0 - sum_unmet / max(sum_dem, 1e-9)), 2),
        "holding_cost_inr": round(hold, 2),
        "procurement_cost_inr": round(proc, 2),
        "transfer_cost_inr": round(tr, 2),
        "expiry_waste_qty": round(wq, 2),
        "expiry_waste_cost_inr": round(wc_inr, 2),
        "ending_unexpired_qty": round(sal_qty, 2),
        "salvage_credit_inr": round(sal_inr, 2),
        "in_transit_qty": round(it_qty, 2),
        "in_transit_credit_inr": round(it_inr, 2),
        "stockout_penalty_cost_inr": round(pen, 2),
        "total_cost_no_salvage_inr": round(tot_no_sal, 2),
        "total_cost_with_salvage_inr": round(tot_with_sal, 2),
        "total_cost_with_salvage_and_intransit_inr": round(tot_with_both, 2),
        "total_simulated_cost_inr": round(tot_no_sal, 2),
    }


def run_stage4_and_evaluate(
    *,
    variant: str = "warmup_v2",
    write_outputs: bool = True,
) -> dict[str, Any]:
    """Generate recommendations and run CRN policy comparison + sensitivity."""
    recs, sup_scores, feas_df, penalties = generate_recommendations(
        variant=variant, write_outputs=write_outputs
    )
    suffix = "_v2" if variant == "warmup_v2" else ""
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches{suffix}.csv")
    deliveries = read_csv_safe(config.SIMULATED_DATA_DIR / f"scheduled_deliveries{suffix}.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    transfer_costs = read_csv_safe(config.SIMULATED_DATA_DIR / "transfer_costs.csv")
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    recipes = read_csv_safe(config.RECIPES_CSV)
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])

    policy_map = {
        str(r["param_name"]): float(r["param_value"])
        for _, r in policy_df.iterrows()
        if str(r["param_type"]) in ("float", "int")
    }

    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())
    recipe_matrix = build_recipe_matrix(recipes, menu_item_ids, ingredient_ids)

    val_res, _, _ = load_validation_and_test_residuals()
    res_tensor, _ = build_residual_tensor(val_res, outlet_ids, menu_item_ids, value_col="resid_p50")
    h_scales = np.array(rc.MEASURED_HORIZON_DISPERSION_RATIOS, dtype=np.float64)

    n_sims_mc = oc.EVAL_N_SIMS
    rng_dem = np.random.default_rng(oc.EVAL_SEED)
    rng_sup = np.random.default_rng(oc.EVAL_SEED + 1000)

    # Pre-generate CRN supplier draws once so ALL 3 policies share identical noise!
    crn_po_jitters: dict[tuple[str, str], np.ndarray] = {}
    crn_po_unrel: dict[tuple[str, str], np.ndarray] = {}
    crn_po_extra: dict[tuple[str, str], np.ndarray] = {}
    for oid in outlet_ids:
        for iid in ingredient_ids:
            si_sub = supplier_items.loc[(supplier_items["outlet_id"] == oid) & (supplier_items["ingredient_id"] == iid)]
            best_r = si_sub.sort_values(["unit_price", "supplier_id"]).iloc[0]
            crn_po_jitters[(oid, iid)] = np.rint(rng_sup.normal(0.0, float(best_r["lead_time_days_sd"]), size=n_sims_mc)).astype(int)
            crn_po_unrel[(oid, iid)] = rng_sup.random(size=n_sims_mc) > float(best_r["reliability"])
            crn_po_extra[(oid, iid)] = rng_sup.integers(rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[0], rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[1] + 1, size=n_sims_mc)

    realized_rows: dict[str, list[dict[str, Any]]] = {p: [] for p in ("do_nothing", "baseline_sS", "proposed_heuristic")}
    mc_rows: dict[str, list[dict[str, Any]]] = {p: [] for p in ("do_nothing", "baseline_sS", "proposed_heuristic")}
    dummy_res = np.zeros((oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids)), dtype=np.float64)

    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        act_dem = sub["demand_quantity"].to_numpy(dtype=np.float64).reshape(oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        p50_dem = sub["p50"].to_numpy(dtype=np.float64).reshape(oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        am = sub["is_active"].to_numpy(dtype=bool).reshape(oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        _, real_ing = sample_menu_and_ingredient_demand(act_dem, am, dummy_res, recipe_matrix, n_sims=1, rng=rng_dem, deterministic=True)
        _, mc_ing = sample_menu_and_ingredient_demand(p50_dem, am, res_tensor, recipe_matrix, n_sims=n_sims_mc, rng=rng_dem, horizon_scales=h_scales)
        _, p50_ing = sample_menu_and_ingredient_demand(p50_dem, am, dummy_res, recipe_matrix, n_sims=1, rng=rng_dem, deterministic=True)
        base_p50_daily = p50_ing[0]

        base_deliv_det = sample_delivery_arrivals(
            deliveries, supplier_items, origin=origin, dates=dates,
            outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            n_sims=1, rng=np.random.default_rng(0), deterministic=True,
        )
        # Sample extended horizon (h_days + 14) so pre-origin deliveries delayed past day 6
        # are captured accurately as in-transit at end of horizon across ALL 3 policies.
        ext_dates = list(pd.date_range(dates[0], periods=oc.HORIZON_DAYS + 14, freq="D"))
        base_deliv_ext = sample_delivery_arrivals(
            deliveries, supplier_items, origin=origin, dates=ext_dates,
            outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            n_sims=n_sims_mc, rng=np.random.default_rng(oc.EVAL_SEED + 500), deterministic=False,
        )
        base_deliv_mc = base_deliv_ext[:, :oc.HORIZON_DAYS, :, :]
        base_in_transit_mc = base_deliv_ext[:, oc.HORIZON_DAYS:, :, :].sum(axis=1)
        recs_o = [r for r in recs if r.origin == origin]

        for pol in ("do_nothing", "baseline_sS", "proposed_heuristic"):
            r_out = _simulate_policy_paths(
                policy=pol, origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
                ing_meta=ing_meta, opening_batches=batches,
                demand_paths=np.repeat(real_ing, n_sims_mc, axis=0),
                base_scheduled_arrivals=base_deliv_mc,
                base_scheduled_in_transit=base_in_transit_mc,
                supplier_items=supplier_items, transfer_costs=transfer_costs,
                policy_map=policy_map, recs_origin=recs_o, penalties=penalties,
                base_p50_ing_daily=base_p50_daily,
                crn_po_jitters=crn_po_jitters, crn_po_unrel=crn_po_unrel, crn_po_extra_delay=crn_po_extra,
            )
            realized_rows[pol].append(r_out)

            m_out = _simulate_policy_paths(
                policy=pol, origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
                ing_meta=ing_meta, opening_batches=batches,
                demand_paths=mc_ing,
                base_scheduled_arrivals=base_deliv_mc,
                base_scheduled_in_transit=base_in_transit_mc,
                supplier_items=supplier_items, transfer_costs=transfer_costs,
                policy_map=policy_map, recs_origin=recs_o, penalties=penalties,
                base_p50_ing_daily=base_p50_daily,
                crn_po_jitters=crn_po_jitters, crn_po_unrel=crn_po_unrel, crn_po_extra_delay=crn_po_extra,
            )
            mc_rows[pol].append(m_out)

    primary_realized = [_aggregate_policy_rows(realized_rows[p], 1.0) for p in ("do_nothing", "baseline_sS", "proposed_heuristic")]
    secondary_mc = [_aggregate_policy_rows(mc_rows[p], 1.0) for p in ("do_nothing", "baseline_sS", "proposed_heuristic")]

    # Sensitivity across 0.5x, 1.0x, 2.0x stock-out penalty multipliers (all 3 totals side by side)
    sens_rows: list[dict[str, Any]] = []
    rankings_no_sal: dict[str, list[str]] = {}
    rankings_with_sal: dict[str, list[str]] = {}
    rankings_with_both: dict[str, list[str]] = {}
    for mult in oc.STOCKOUT_PENALTY_SENSITIVITY_MULTS:
        aggs = [_aggregate_policy_rows(realized_rows[p], mult) for p in ("do_nothing", "baseline_sS", "proposed_heuristic")]
        rankings_no_sal[f"{mult}x"] = [x["policy"] for x in sorted(aggs, key=lambda x: x["total_cost_no_salvage_inr"])]
        rankings_with_sal[f"{mult}x"] = [x["policy"] for x in sorted(aggs, key=lambda x: x["total_cost_with_salvage_inr"])]
        rankings_with_both[f"{mult}x"] = [x["policy"] for x in sorted(aggs, key=lambda x: x["total_cost_with_salvage_and_intransit_inr"])]
        for x in aggs:
            sens_rows.append({
                "penalty_mult": mult,
                "policy": x["policy"],
                "total_cost_no_salvage_inr": x["total_cost_no_salvage_inr"],
                "salvage_credit_inr": x["salvage_credit_inr"],
                "total_cost_with_salvage_inr": x["total_cost_with_salvage_inr"],
                "in_transit_qty": x["in_transit_qty"],
                "in_transit_credit_inr": x["in_transit_credit_inr"],
                "total_cost_with_salvage_and_intransit_inr": x["total_cost_with_salvage_and_intransit_inr"],
                "stockout_penalty_cost_inr": x["stockout_penalty_cost_inr"],
                "total_simulated_cost_inr": x["total_cost_no_salvage_inr"],
            })

    # Mitigated vs unmitigated stock-out probability (re-run MC engine with proposed actions applied)
    unmitigated_mean_prob = float(np.mean([p for r in mc_rows["do_nothing"] for p in r["stockout_prob_map"].values()]))
    mitigated_mean_prob = float(np.mean([p for r in mc_rows["proposed_heuristic"] for p in r["stockout_prob_map"].values()]))
    baseline_mean_prob = float(np.mean([p for r in mc_rows["baseline_sS"] for p in r["stockout_prob_map"].values()]))

    feas_counts = {k: int(v) for k, v in feas_df["outcome"].value_counts().to_dict().items()}
    rec_counts = {k: int(v) for k, v in pd.Series([r.type for r in recs]).value_counts().to_dict().items()} if recs else {}

    # Promotions summary (strictly separate from headline comparison!)
    promos = [r for r in recs if r.type == "promotion"]
    promo_summary = {
        "count": len(promos),
        "total_waste_saved_qty_units": round(sum(r.quantity for r in promos), 2),
        "total_marketing_cost_inr": round(sum(r.cost_inr for r in promos), 2),
        "total_simulated_net_benefit_inr": round(sum(r.expected_benefit_inr for r in promos), 2),
        "note": "SIMULATED +30% uplift assumption; EXCLUDED from headline baseline comparison.",
    }

    ranking_changed_no_sal = len({tuple(v) for v in rankings_no_sal.values()}) > 1
    ranking_changed_with_sal = len({tuple(v) for v in rankings_with_sal.values()}) > 1
    ranking_changed_with_both = len({tuple(v) for v in rankings_with_both.values()}) > 1

    payload: dict[str, Any] = {
        "variant": variant,
        "rec_counts": rec_counts,
        "feasibility_counts": feas_counts,
        "unmitigated_vs_mitigated_mc_prob": {
            "unmitigated_do_nothing": round(unmitigated_mean_prob, 4),
            "baseline_sS": round(baseline_mean_prob, 4),
            "mitigated_proposed_heuristic": round(mitigated_mean_prob, 4),
        },
        "primary_realized_demand_eval": primary_realized,
        "secondary_mc_demand_eval": secondary_mc,
        "sensitivity_penalty_multipliers": sens_rows,
        "sensitivity_rankings_no_salvage": rankings_no_sal,
        "sensitivity_rankings_with_salvage": rankings_with_sal,
        "sensitivity_rankings_with_salvage_and_intransit": rankings_with_both,
        "sensitivity_rankings": rankings_with_both,
        "ranking_changed_no_salvage": ranking_changed_no_sal,
        "ranking_changed_with_salvage": ranking_changed_with_sal,
        "ranking_changed_with_salvage_and_intransit": ranking_changed_with_both,
        "ranking_changed_across_sensitivity": ranking_changed_with_both,
        "promotions_separate_section": promo_summary,
        "accounting_note": (
            "Both on-hand salvage credit and end-of-horizon in-transit credit (stock ordered but not yet received, "
            "excluding cancelled/failed orders and items expired on arrival, valued at default_unit_cost identically "
            "for all 3 policies) were added in evaluate.py AFTER inspecting initial Stage 4 results. "
            "opt_config.py, engine.py, and all recommendations were NOT changed."
        ),
        "disclaimers": [
            config.SYNTHETIC_DATA_NOTE,
            config.HISTORICAL_BACKTEST_NOTE,
            config.REALIZED_WEATHER_NOTE,
            config.RECIPE_ASSUMPTION_NOTE,
            "Stage 3 risk is unmitigated risk (no new orders, transfers, or promotions during horizon).",
            "No recommendations were executed; all records have status='proposed'.",
            "Promotions use SIMULATED +30% uplift and are kept OUT of headline policy comparison.",
        ],
    }

    if write_outputs:
        tag = "v2" if variant == "warmup_v2" else "v1"
        write_json(payload, config.PROCESSED_DATA_DIR / f"optimization_eval_{tag}.json")
        pd.DataFrame(primary_realized).to_csv(config.PROCESSED_DATA_DIR / f"policy_comparison_realized_{tag}.csv", index=False)
        pd.DataFrame(secondary_mc).to_csv(config.PROCESSED_DATA_DIR / f"policy_comparison_mc_{tag}.csv", index=False)
        pd.DataFrame(sens_rows).to_csv(config.PROCESSED_DATA_DIR / f"policy_sensitivity_{tag}.csv", index=False)
        logger.info("Stage 4 eval (%s) complete: rec_counts=%s | feas=%s", variant, rec_counts, feas_counts)

    return payload


if __name__ == "__main__":
    for var in ("warmup_v2", "stress_test_v1"):
        res = run_stage4_and_evaluate(variant=var, write_outputs=True)
        print(f"\n================ {var.upper()} ================")
        print("Rec counts:", res["rec_counts"])
        print("Feasibility:", res["feasibility_counts"])
        print("Unmitigated vs mitigated mean MC prob:", res["unmitigated_vs_mitigated_mc_prob"])
        print("PRIMARY (Realized demand, CRN supplier):")
        print(pd.DataFrame(res["primary_realized_demand_eval"]).to_string(index=False))
        print("SECONDARY (Monte Carlo demand, CRN supplier):")
        print(pd.DataFrame(res["secondary_mc_demand_eval"]).to_string(index=False))
        print("Sensitivity rankings:", res["sensitivity_rankings"], "changed?", res["ranking_changed_across_sensitivity"])
        print("Promotions (separate):", res["promotions_separate_section"])
