"""Option B follow-up (v3_fixed): Strictly causal ``baseline_sS`` replay & consistent in-transit accounting.

DOES NOT modify frozen ``opt_config.py``, ``engine.py``, ``evaluate.py``, or ``warmup_config.py``.
DOES NOT tune parameters or change the ``(s, S)`` ordering rule.

Fixes two accounting/causality flaws identified in the Option B audit:
  1. **Causal ``on_order_now`` tracking (no future arrival leakage):**
     - On day ``h`` (``0..6``), a PO (pre-origin or in-horizon) affects physical stock ONLY on
       its actual arrival day ``h == arr_off``.
     - On day ``h``, a PO is included in ``on_order_now`` if and only if it has NOT yet arrived
       (``arr_off > h`` — including ``arr_off >= h_days``, i.e. arriving after day 7!).
     - For pre-origin POs still open on day ``h``, ``on_order_now`` uses the decision-time
       ``remaining_qty`` from ``pending_purchase_orders_v3_{dataset}.csv`` — NEVER the future
       ``actual_remaining_delivered_qty`` or future ``actual_arrival_date``.
  2. **Consistent post-day-7 in-transit accounting:**
     - Pre-origin POs arriving after day 7 (``arr_off >= h_days``, unexpired on arrival) are
       included in ``on_order_now`` for ``baseline_sS`` AND in end-of-horizon ``in_transit_credit_inr``
       identically across all 3 policies (``do_nothing``, ``baseline_sS``, ``proposed_heuristic``).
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
    sample_menu_and_ingredient_demand,
)
from src.optimization import opt_config as oc
from src.optimization.engine import compute_unit_stockout_penalties
from src.optimization.evaluate import _aggregate_policy_rows, _round_down_pack, _round_up_pack
from src.optimization.models import Recommendation
from src.optimization.run_v3 import generate_v3_heuristic_recs

logger = get_logger("kitcheniq.evaluate_v3")


def _sample_po_level_arrivals_v3(
    decision_pos: pd.DataFrame,
    supplier_items: pd.DataFrame,
    *,
    origin: str,
    start_ts: pd.Timestamp,
    n_sims: int,
    rng: np.random.Generator,
    overdue_delay_range: tuple[int, int] = (0, 3),
) -> list[dict[str, Any]]:
    """Sample per-PO arrival offsets & delivered quantities using ONE delay draw + ONE qty draw."""
    sub = decision_pos.loc[decision_pos["snapshot_origin"] == origin]
    if sub.empty:
        return []

    si_lookup = supplier_items.set_index(["supplier_id", "outlet_id", "ingredient_id"])[
        ["lead_time_days_sd", "reliability"]
    ].to_dict("index")

    records: list[dict[str, Any]] = []
    for row in sub.itertuples(index=False):
        rem_qty = float(row.remaining_qty)
        if rem_qty <= 0.0:
            continue
        is_overdue = int(row.is_overdue) == 1
        sup_meta = si_lookup.get(
            (str(row.supplier_id), str(row.outlet_id), str(row.ingredient_id)),
            {"lead_time_days_sd": 0.5, "reliability": 0.90},
        )
        lt_sd = float(sup_meta["lead_time_days_sd"])
        reliability = float(sup_meta["reliability"])

        if is_overdue:
            low_d, high_d = overdue_delay_range
            arr_offs = rng.integers(low_d, high_d + 1, size=n_sims).astype(int)
        else:
            exp_ts = pd.Timestamp(row.expected_delivery_date)
            base_off = max(0, int((exp_ts - start_ts).days))
            unrel = rng.random(size=n_sims) > reliability
            jitter = np.rint(rng.normal(0.0, lt_sd, size=n_sims)).astype(int)
            late = rng.integers(
                rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[0],
                rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[1] + 1,
                size=n_sims,
            )
            single_delay = np.where(unrel, late, np.maximum(0, jitter))
            arr_offs = np.maximum(0, base_off + single_delay).astype(int)

        partial_prob = (1.0 - reliability) * rc.PARTIAL_FILL_PROB_WHEN_UNRELIABLE
        partial_flag = rng.random(size=n_sims) < partial_prob
        fill_frac = np.where(
            partial_flag,
            rng.uniform(*rc.PARTIAL_FILL_FRACTION_RANGE, size=n_sims),
            1.0,
        )
        records.append({
            "po_id": str(row.po_id),
            "outlet_id": str(row.outlet_id),
            "ingredient_id": str(row.ingredient_id),
            "decision_remaining_qty": rem_qty,
            "arr_offs": arr_offs,
            "delivered_qtys": rem_qty * fill_frac,
        })
    return records


def _eval_arrivals_to_po_records(
    eval_arrivals: pd.DataFrame,
    decision_pos: pd.DataFrame,
    *,
    origin: str,
    start_ts: pd.Timestamp,
    n_sims: int,
) -> list[dict[str, Any]]:
    """Build deterministic per-PO records pairing decision-time remaining_qty with eval-only arrival.

    Strict anti-leakage separation:
      - ``decision_remaining_qty`` comes from ``pending_purchase_orders_v3_{dataset}.csv`` (used in ``on_order_now``).
      - ``arr_offs`` and ``delivered_qtys`` come from ``po_actual_arrivals_eval_v3_{dataset}.csv`` (used ONLY
        when ``arr_off == h`` hits physical stock, or ``arr_off >= h_days`` for end-of-horizon in-transit credit).
    """
    ea_o = eval_arrivals.loc[eval_arrivals["snapshot_origin"] == origin]
    if ea_o.empty:
        return []
    dp_o = decision_pos.loc[decision_pos["snapshot_origin"] == origin]
    rem_map = dict(zip(dp_o["po_id"].astype(str), dp_o["remaining_qty"].astype(float)))
    records: list[dict[str, Any]] = []
    for r in ea_o.itertuples(index=False):
        po_id = str(r.po_id)
        if po_id not in rem_map:
            continue
        off = int((pd.Timestamp(r.actual_arrival_date) - start_ts).days)
        if off < 0:
            raise AssertionError(
                f"AUDIT FAIL: PO {po_id} has actual_arrival_date={r.actual_arrival_date} <= origin={origin}"
            )
        records.append({
            "po_id": po_id,
            "outlet_id": str(r.outlet_id),
            "ingredient_id": str(r.ingredient_id),
            "decision_remaining_qty": float(rem_map[po_id]),
            "arr_offs": np.full(n_sims, off, dtype=int),
            "delivered_qtys": np.full(n_sims, float(r.actual_remaining_delivered_qty), dtype=np.float64),
        })
    return records


def simulate_policy_paths_causal_v3(
    *,
    policy: str,
    origin: str,
    dates: list[pd.Timestamp],
    outlet_ids: list[str],
    ingredient_ids: list[str],
    ing_meta: pd.DataFrame,
    opening_batches: pd.DataFrame,
    demand_paths: np.ndarray,
    pre_origin_po_records: list[dict[str, Any]],
    supplier_items: pd.DataFrame,
    policy_map: dict[str, float],
    recs_origin: list[Recommendation],
    penalties: dict[str, float],
    base_p50_ing_daily: np.ndarray,
    crn_po_jitters: dict[tuple[str, str], np.ndarray],
    crn_po_unrel: dict[tuple[str, str], np.ndarray],
    crn_po_extra_delay: dict[tuple[str, str], np.ndarray],
    record_orders: bool = False,
) -> dict[str, Any]:
    """Run strictly causal vectorized 7-day FEFO simulation for one policy & origin.

    Identical ``(s, S)`` ordering rule, cost parameters, and CRN draws as frozen ``evaluate.py``,
    with causal ``on_order_now`` tracking and consistent post-day-7 in-transit credit.
    """
    n_sims, h_days, n_outlets, n_ings = demand_paths.shape
    start_ts = dates[0]

    sl_map = dict(zip(ing_meta["ingredient_id"], ing_meta["shelf_life_days"].astype(int)))
    cost_map = dict(zip(ing_meta["ingredient_id"], ing_meta["default_unit_cost"].astype(float)))
    perish_map = dict(zip(ing_meta["ingredient_id"], ing_meta["perishability_class"]))
    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}

    # Group pre-origin POs by (outlet_id, ingredient_id)
    po_by_oi: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rec in pre_origin_po_records:
        po_by_oi.setdefault((rec["outlet_id"], rec["ingredient_id"]), []).append(rec)

    primary_si: dict[tuple[str, str], Any] = {}
    for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"]):
        primary_si[(str(oid), str(iid))] = grp.sort_values(["unit_price", "supplier_id"]).iloc[0]

    # Pre-index proposed transfers & POs (promotions strictly excluded!)
    tr_out = np.zeros((n_sims, h_days, n_outlets, n_ings), dtype=np.float64)
    tr_in = np.zeros((n_sims, h_days, n_outlets, n_ings), dtype=np.float64)
    prop_po_arr = np.zeros((n_sims, h_days, n_outlets, n_ings), dtype=np.float64)
    prop_po_in_transit = np.zeros((n_sims, n_outlets, n_ings), dtype=np.float64)
    total_transfer_cost = 0.0
    total_prop_po_cost = 0.0

    if policy == "proposed_heuristic":
        for rec in recs_origin:
            if rec.type == "transfer":
                d_i, r_i, ii = o_idx[rec.counterparty_id], o_idx[rec.outlet_id], i_idx[rec.ingredient_id]
                arr_off = max(0, min(h_days - 1, int((pd.Timestamp(rec.arrival_date) - start_ts).days)))
                tr_out[:, 0, d_i, ii] += rec.quantity
                tr_in[:, arr_off, r_i, ii] += rec.quantity
                total_transfer_cost += rec.cost_inr
            elif rec.type == "purchase_order":
                r_i, ii = o_idx[rec.outlet_id], i_idx[rec.ingredient_id]
                arr_off = max(0, int((pd.Timestamp(rec.arrival_date) - start_ts).days))
                key = (rec.outlet_id, rec.ingredient_id)
                eff_off = np.maximum(
                    0,
                    arr_off + crn_po_jitters[key][:n_sims] + np.where(crn_po_unrel[key][:n_sims], crn_po_extra_delay[key][:n_sims], 0),
                )
                in_win = eff_off < h_days
                if np.any(in_win):
                    np.add.at(prop_po_arr, (np.nonzero(in_win)[0], eff_off[in_win], r_i, ii), rec.quantity)
                beyond = eff_off >= h_days
                if np.any(beyond) and sl_map[rec.ingredient_id] > 0:
                    prop_po_in_transit[beyond, r_i, ii] += rec.quantity
                total_prop_po_cost += rec.cost_inr

    # Pre-index opening batches
    b_o = opening_batches.loc[opening_batches["snapshot_origin"] == origin].copy()
    b_o["exp_ts"] = pd.to_datetime(b_o["expiry_date"])
    grouped_b = {(str(o), str(ig)): grp.sort_values("exp_ts") for (o, ig), grp in b_o.groupby(["outlet_id", "ingredient_id"])}

    sum_dem = sum_unmet = sum_holding_cost = sum_waste_qty = sum_waste_cost = 0.0
    sum_salvage_qty = sum_salvage_credit = sum_in_transit_qty = sum_in_transit_credit = 0.0
    sum_penalty_cost = stockout_case_count = 0.0
    sum_proc_cost = float(total_prop_po_cost)
    placed_orders: list[dict[str, Any]] = []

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

            # Build per-PO arrivals & post-horizon in-transit for THIS (oid, iid)
            oi_pos = po_by_oi.get((oid, iid), [])
            pre_arr_oi = np.zeros((n_sims, h_days), dtype=np.float64)
            pre_it_oi = np.zeros(n_sims, dtype=np.float64)
            # Precompute causal on-order per day h: PO contributes decision_remaining_qty iff arr_off > h
            pre_on_order_by_h = np.zeros((n_sims, h_days), dtype=np.float64)
            for p_rec in oi_pos:
                a_offs = p_rec["arr_offs"]
                d_qtys = p_rec["delivered_qtys"]
                dec_rem = float(p_rec["decision_remaining_qty"])
                in_win = (a_offs >= 0) & (a_offs < h_days)
                if np.any(in_win):
                    sims_in = np.nonzero(in_win)[0]
                    np.add.at(pre_arr_oi, (sims_in, a_offs[in_win]), d_qtys[in_win])
                beyond = a_offs >= h_days
                if np.any(beyond) and shelf_life > 0:
                    pre_it_oi[beyond] += d_qtys[beyond]
                for h in range(h_days):
                    still_open = a_offs > h
                    if np.any(still_open):
                        pre_on_order_by_h[still_open, h] += dec_rem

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
            arr_base = pre_arr_oi + tr_in[:, :, oi, ii] + prop_po_arr[:, :, oi, ii]
            outbound = tr_out[:, :, oi, ii]

            dyn_arr = np.zeros((n_sims, h_days), dtype=np.float64)
            dyn_in_transit = np.zeros(n_sims, dtype=np.float64)
            # Track in-horizon baseline orders as list of (arr_off_array, ord_qty_array) — no fixed horizon clip!
            open_dyn_orders: list[tuple[np.ndarray, np.ndarray]] = []

            si_row = primary_si[(oid, iid)]
            lt_mean = float(si_row["lead_time_days_mean"])
            base_lt = max(1, int(math.ceil(lt_mean)))
            pack, moq, max_cap, unit_price = (
                float(si_row["pack_size"]),
                float(si_row["min_order_qty"]),
                float(si_row["max_supply_capacity"]),
                float(si_row["unit_price"]),
            )
            key = (oid, iid)
            jit_all = crn_po_jitters[key][:n_sims]
            unrel_all = crn_po_unrel[key][:n_sims]
            exd_all = crn_po_extra_delay[key][:n_sims]

            avg_daily_fc = float(np.mean(base_p50_ing_daily[:, oi, ii]))
            rop_val = avg_daily_fc * (ss_days + lt_mean)
            s_max_val = rop_val + avg_daily_fc * target_cycle

            expired_tot = np.zeros(n_sims, dtype=np.float64)
            unmet_tot = np.zeros(n_sims, dtype=np.float64)
            so_any = np.zeros(n_sims, dtype=bool)
            end_stock_days_sum = np.zeros(n_sims, dtype=np.float64)
            proc_cost_oi = np.zeros(n_sims, dtype=np.float64)

            for h in range(h_days):
                # 1. Actual arrivals & outbound transfers hit stock ONLY on day h
                stock_sorted[:, arr_slots[h]] += arr_base[:, h] + dyn_arr[:, h]
                if np.any(outbound[:, h] > 0.0):
                    rem_out = outbound[:, h].copy()
                    for col in range(n_slots):
                        if not np.any(rem_out > 0.0):
                            break
                        take = np.minimum(stock_sorted[:, col], rem_out)
                        stock_sorted[:, col] -= take
                        rem_out -= take

                # 2. Remove expired stock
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

                # 4. Causal baseline (s, S) reorder check (knows ONLY arrivals <= h!)
                if policy == "baseline_sS" and avg_daily_fc > 0.0:
                    on_order_now = pre_on_order_by_h[:, h].copy()
                    for ord_arr_off, ord_q_vec in open_dyn_orders:
                        still_open = ord_arr_off > h
                        if np.any(still_open):
                            on_order_now[still_open] += ord_q_vec[still_open]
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
                        # Only triggered sims actually have an open order
                        active_arr_off = np.where(trigger, eff_arr, -1)
                        open_dyn_orders.append((active_arr_off, ord_qty))
                        for s_i in np.nonzero(trigger)[0]:
                            a_idx = int(eff_arr[s_i])
                            if a_idx < h_days:
                                dyn_arr[s_i, a_idx] += ord_qty[s_i]
                            elif shelf_life > 0:
                                dyn_in_transit[s_i] += ord_qty[s_i]
                        if record_orders:
                            placed_orders.append({
                                "origin": origin,
                                "outlet_id": oid,
                                "ingredient_id": iid,
                                "day_h": int(h),
                                "mean_qty": round(float(ord_qty.mean()), 6),
                                "sim0_qty": round(float(ord_qty[0]), 6),
                                "n_sims_triggered": int(trigger.sum()),
                            })

            end_unexpired_mask = exp_sorted >= (h_days - 1)
            end_unexpired_qty = stock_sorted[:, end_unexpired_mask].sum(axis=1)
            # Consistent across ALL 3 policies: pre-origin still-in-transit + policy orders still in transit.
            in_transit_end_qty = pre_it_oi + prop_po_in_transit[:, oi, ii] + dyn_in_transit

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
            stockout_case_count += float(so_any.mean())

    tot_no_sal = sum_holding_cost + sum_proc_cost + total_transfer_cost + sum_waste_cost + sum_penalty_cost
    tot_with_sal = tot_no_sal - sum_salvage_credit
    tot_with_both = tot_with_sal - sum_in_transit_credit
    out: dict[str, Any] = {
        "policy": policy,
        "origin": origin,
        "demand_qty": sum_dem,
        "unmet_demand_qty": sum_unmet,
        "stockout_cases": stockout_case_count,
        "n_cases": len(outlet_ids) * len(ingredient_ids),
        "service_level_pct": 100.0 * (1.0 - sum_unmet / max(sum_dem, 1e-9)) if sum_dem > 0.0 else 100.0,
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
        "total_cost_no_salvage_inr": tot_no_sal,
        "total_cost_with_salvage_inr": tot_with_sal,
        "total_cost_with_salvage_and_intransit_inr": tot_with_both,
    }
    if record_orders:
        out["placed_orders"] = placed_orders
    return out


def evaluate_v3_fixed(dataset: str = "warmup") -> dict[str, Any]:
    """Run strictly causal CRN evaluation for v3 and save ``*_v3_fixed_{dataset}.*`` outputs."""
    recs, feas_df, penalties = generate_v3_heuristic_recs(dataset=dataset, write_outputs=False)
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")
    decision_pos = read_csv_safe(config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{dataset}.csv")
    eval_arrivals = read_csv_safe(config.SIMULATED_DATA_DIR / f"po_actual_arrivals_eval_v3_{dataset}.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    recipes = read_csv_safe(config.RECIPES_CSV)
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])

    policy_map = {str(r["param_name"]): float(r["param_value"]) for _, r in policy_df.iterrows() if str(r["param_type"]) in ("float", "int")}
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

    crn_po_jitters, crn_po_unrel, crn_po_extra = {}, {}, {}
    for oid in outlet_ids:
        for iid in ingredient_ids:
            best_r = supplier_items.loc[(supplier_items["outlet_id"] == oid) & (supplier_items["ingredient_id"] == iid)].sort_values(["unit_price", "supplier_id"]).iloc[0]
            crn_po_jitters[(oid, iid)] = np.rint(rng_sup.normal(0.0, float(best_r["lead_time_days_sd"]), size=n_sims_mc)).astype(int)
            crn_po_unrel[(oid, iid)] = rng_sup.random(size=n_sims_mc) > float(best_r["reliability"])
            crn_po_extra[(oid, iid)] = rng_sup.integers(rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[0], rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[1] + 1, size=n_sims_mc)

    real_rows = {p: [] for p in ("do_nothing", "baseline_sS", "proposed_heuristic")}
    mc_rows = {p: [] for p in ("do_nothing", "baseline_sS", "proposed_heuristic")}
    dummy_res = np.zeros((oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids)))

    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        start_ts = dates[0]
        act_dem = sub["demand_quantity"].to_numpy(float).reshape(oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        p50_dem = sub["p50"].to_numpy(float).reshape(oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        am = sub["is_active"].to_numpy(bool).reshape(oc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        _, real_ing = sample_menu_and_ingredient_demand(act_dem, am, dummy_res, recipe_matrix, n_sims=1, rng=rng_dem, deterministic=True)
        _, mc_ing = sample_menu_and_ingredient_demand(p50_dem, am, res_tensor, recipe_matrix, n_sims=n_sims_mc, rng=rng_dem, horizon_scales=h_scales)
        _, p50_ing = sample_menu_and_ingredient_demand(p50_dem, am, dummy_res, recipe_matrix, n_sims=1, rng=rng_dem, deterministic=True)
        base_p50_daily = p50_ing[0]

        real_po_recs = _eval_arrivals_to_po_records(
            eval_arrivals, decision_pos, origin=origin, start_ts=start_ts, n_sims=n_sims_mc
        )
        mc_po_recs = _sample_po_level_arrivals_v3(
            decision_pos, supplier_items, origin=origin, start_ts=start_ts,
            n_sims=n_sims_mc, rng=np.random.default_rng(oc.EVAL_SEED + 500),
        )
        recs_o = [r for r in recs if r.origin == origin]

        for pol in ("do_nothing", "baseline_sS", "proposed_heuristic"):
            real_rows[pol].append(simulate_policy_paths_causal_v3(
                policy=pol, origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
                ing_meta=ing_meta, opening_batches=batches,
                demand_paths=np.repeat(real_ing, n_sims_mc, axis=0),
                pre_origin_po_records=real_po_recs,
                supplier_items=supplier_items, policy_map=policy_map, recs_origin=recs_o,
                penalties=penalties, base_p50_ing_daily=base_p50_daily,
                crn_po_jitters=crn_po_jitters, crn_po_unrel=crn_po_unrel, crn_po_extra_delay=crn_po_extra,
            ))
            mc_rows[pol].append(simulate_policy_paths_causal_v3(
                policy=pol, origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
                ing_meta=ing_meta, opening_batches=batches,
                demand_paths=mc_ing,
                pre_origin_po_records=mc_po_recs,
                supplier_items=supplier_items, policy_map=policy_map, recs_origin=recs_o,
                penalties=penalties, base_p50_ing_daily=base_p50_daily,
                crn_po_jitters=crn_po_jitters, crn_po_unrel=crn_po_unrel, crn_po_extra_delay=crn_po_extra,
            ))

    primary = [_aggregate_policy_rows(real_rows[p], 1.0) for p in ("do_nothing", "baseline_sS", "proposed_heuristic")]
    secondary = [_aggregate_policy_rows(mc_rows[p], 1.0) for p in ("do_nothing", "baseline_sS", "proposed_heuristic")]
    sens_rows, rankings_both = [], {}
    for mult in oc.STOCKOUT_PENALTY_SENSITIVITY_MULTS:
        aggs = [_aggregate_policy_rows(real_rows[p], mult) for p in ("do_nothing", "baseline_sS", "proposed_heuristic")]
        rankings_both[f"{mult}x"] = [x["policy"] for x in sorted(aggs, key=lambda x: x["total_cost_with_salvage_and_intransit_inr"])]
        for x in aggs:
            sens_rows.append({
                "penalty_mult": mult,
                "policy": x["policy"],
                "total_cost_no_salvage_inr": x["total_cost_no_salvage_inr"],
                "salvage_credit_inr": x["salvage_credit_inr"],
                "total_cost_with_salvage_inr": x["total_cost_with_salvage_inr"],
                "in_transit_credit_inr": x["in_transit_credit_inr"],
                "total_cost_with_salvage_and_intransit_inr": x["total_cost_with_salvage_and_intransit_inr"],
            })

    payload = {
        "dataset": dataset,
        "fix_note": (
            "Causal baseline_sS replay (evaluate_v3.py): on day h, POs hit stock only when arr_off == h; "
            "on_order_now includes only POs with arr_off > h (incl. > day 7) using decision-time remaining_qty; "
            "pre-origin POs arriving after day 7 are credited in in_transit_credit_inr identically across all 3 policies."
        ),
        "primary_realized": primary,
        "secondary_mc": secondary,
        "sensitivity": sens_rows,
        "rankings_with_salvage_and_intransit": rankings_both,
        "ranking_changed_with_both": len({tuple(v) for v in rankings_both.values()}) > 1,
    }
    write_json(payload, config.PROCESSED_DATA_DIR / f"optimization_eval_v3_fixed_{dataset}.json")
    pd.DataFrame(primary).to_csv(config.PROCESSED_DATA_DIR / f"policy_comparison_realized_v3_fixed_{dataset}.csv", index=False)
    pd.DataFrame(sens_rows).to_csv(config.PROCESSED_DATA_DIR / f"policy_sensitivity_v3_fixed_{dataset}.csv", index=False)
    return payload


if __name__ == "__main__":
    for ds in ("warmup", "stress"):
        out = evaluate_v3_fixed(dataset=ds)
        print(f"\n=== OPT EVAL V3 FIXED ({ds.upper()}) ===")
        print(pd.DataFrame(out["primary_realized"])[["policy","stockout_freq_pct","service_level_pct","expiry_waste_qty","salvage_credit_inr","in_transit_credit_inr","total_cost_no_salvage_inr","total_cost_with_salvage_inr","total_cost_with_salvage_and_intransit_inr"]].to_string(index=False))
        print("Sensitivity (0.5x / 1.0x / 2.0x):")
        print(pd.DataFrame(out["sensitivity"]).to_string(index=False))
        print("Rankings (on-hand+in-transit):", out["rankings_with_salvage_and_intransit"], "changed?", out["ranking_changed_with_both"])
