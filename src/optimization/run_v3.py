"""Stage 3c (v3): Runner executing UNCHANGED Stage 4 engine & evaluate logic on v3 snapshots.

Zero changes to ``opt_config.py``, ``engine.py``, or ``evaluate.py``.
Decision code receives ONLY ``pending_purchase_orders_v3_{ds}.csv`` (adapted to the
engine's expected ``expected_qty`` column via ``remaining_qty`` — NEVER ``actual_arrival_date``!).
Evaluation replay reads ``po_actual_arrivals_eval_v3_{ds}.csv`` strictly for realized evaluation.
"""

from __future__ import annotations

import math
import sqlite3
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
from src.inventory.risk_v3 import sample_decision_time_arrivals_v3
from src.optimization import opt_config as oc
from src.optimization.engine import compute_unit_stockout_penalties, generate_recommendations
from src.optimization.evaluate import _aggregate_policy_rows, _simulate_policy_paths
from src.optimization.models import Recommendation

logger = get_logger("kitcheniq.run_v3")


def _decision_pos_to_engine_deliveries(decision_pos: pd.DataFrame) -> pd.DataFrame:
    """Expose ONLY decision-time PO fields (expected_delivery_date/origin+1, remaining_qty)."""
    origin_ts = pd.to_datetime(decision_pos["snapshot_origin"])
    exp_ts = pd.to_datetime(decision_pos["expected_delivery_date"])
    # For overdue POs, baseline decision-time earliest ETA is origin + 1d (NO actual arrival leak!).
    sched_known = exp_ts.where(exp_ts > origin_ts, origin_ts + pd.Timedelta(days=1))
    return pd.DataFrame({
        "delivery_id": decision_pos["po_id"],
        "po_id": decision_pos["po_id"],
        "snapshot_origin": decision_pos["snapshot_origin"],
        "supplier_id": decision_pos["supplier_id"],
        "outlet_id": decision_pos["outlet_id"],
        "ingredient_id": decision_pos["ingredient_id"],
        "scheduled_date": sched_known.dt.strftime("%Y-%m-%d"),
        "expected_qty": decision_pos["remaining_qty"].astype(float),
        "unit": decision_pos["unit"],
    })


def generate_v3_heuristic_recs(
    *,
    dataset: str = "warmup",
    batches_df: pd.DataFrame | None = None,
    decision_pos_df: pd.DataFrame | None = None,
    risk_df: pd.DataFrame | None = None,
    write_outputs: bool = True,
) -> tuple[list[Recommendation], pd.DataFrame, dict[str, float]]:
    """Call UNCHANGED Stage 4 ``generate_recommendations`` with leakage-free v3 inputs."""
    if batches_df is None:
        batches_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")
    if decision_pos_df is None:
        decision_pos_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{dataset}.csv")
    if risk_df is None:
        risk_df = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv")

    variant = "warmup_v2" if dataset == "warmup" else "stress_test_v1"
    known_deliv = _decision_pos_to_engine_deliveries(decision_pos_df)
    recs, _, feas_df, penalties = generate_recommendations(
        variant=variant,
        batches_df=batches_df,
        deliveries_df=known_deliv,
        risk_df=risk_df,
        write_outputs=False,
    )
    if write_outputs:
        rows = []
        for r in recs:
            d = r.model_dump()
            d["constraints_applied"] = "; ".join(d["constraints_applied"])
            d["evidence_refs"] = "; ".join(d["evidence_refs"])
            rows.append(d)
        df = pd.DataFrame(rows) if rows else pd.DataFrame(columns=list(Recommendation.model_fields.keys()))
        df.to_csv(config.PROCESSED_DATA_DIR / f"recommendations_v3_{dataset}.csv", index=False)
        feas_df.to_csv(config.PROCESSED_DATA_DIR / f"feasibility_summary_v3_{dataset}.csv", index=False)
        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            df.to_sql(f"recommendations_v3_{dataset}", conn, if_exists="replace", index=False)
            conn.commit()
    return recs, feas_df, penalties


def build_v3_baseline_day0_recs(
    *,
    dataset: str = "warmup",
    batches_df: pd.DataFrame | None = None,
    decision_pos_df: pd.DataFrame | None = None,
    risk_df: pd.DataFrame | None = None,
    write_outputs: bool = True,
) -> list[Recommendation]:
    """Day-0 ``baseline_sS`` adapter using strictly decision-time v3 inputs."""
    if batches_df is None:
        batches_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")
    if decision_pos_df is None:
        decision_pos_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{dataset}.csv")
    if risk_df is None:
        risk_df = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv")

    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    recipes = read_csv_safe(config.RECIPES_CSV)
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"]).drop(columns=["demand_quantity"], errors="ignore")
    bt["is_active"] = _parse_bool(bt["is_active"])

    policy_map = {str(r["param_name"]): float(r["param_value"]) for _, r in policy_df.iterrows() if str(r["param_type"]) in ("float", "int")}
    ing_info = ing_meta.set_index("ingredient_id").to_dict("index")
    risk_map = {(str(r.origin), str(r.outlet_id), str(r.ingredient_id)): float(r.stockout_prob_horizon) for r in risk_df.itertuples(index=False)}
    primary_si = {(str(oid), str(iid)): grp.sort_values(["unit_price", "supplier_id"]).iloc[0] for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"])}

    recs: list[Recommendation] = []
    counter = 1
    variant = "warmup_v2" if dataset == "warmup" else "stress_test_v1"

    for origin in config.FORECAST_ORIGINS:
        origin_ts = pd.Timestamp(origin)
        fc_o = bt.loc[bt["origin"] == origin_ts].copy()
        det = fc_o.merge(recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]], on="menu_item_id", how="inner")
        det["p50_qty"] = det["p50"].astype(float) * det["qty_per_serving"].astype(float)
        avg_daily_map = (det.groupby(["outlet_id", "ingredient_id"])["p50_qty"].sum() / 7.0).to_dict()

        b_o = batches_df.loc[batches_df["snapshot_origin"] == origin].copy()
        b_o["exp_ts"] = pd.to_datetime(b_o["expiry_date"])
        b_o = b_o.loc[b_o["exp_ts"] >= origin_ts]
        on_hand_map = b_o.groupby(["outlet_id", "ingredient_id"])["available_to_use_qty"].sum().to_dict()

        p_o = decision_pos_df.loc[decision_pos_df["snapshot_origin"] == origin]
        on_order_map = p_o.groupby(["outlet_id", "ingredient_id"])["remaining_qty"].sum().to_dict() if not p_o.empty else {}

        for oid in sorted(fc_o["outlet_id"].unique().tolist()):
            for iid in sorted(ing_meta["ingredient_id"].unique().tolist()):
                avg_d = float(avg_daily_map.get((oid, iid), 0.0))
                if avg_d <= 0.0:
                    continue
                im = ing_info[iid]
                perish = str(im["perishability_class"])
                sl = int(im["shelf_life_days"])
                ss_d = float(policy_map[f"safety_stock_days_{perish}_perish"])
                cyc = min(float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]), max(1.0, sl * wc.MAX_CYCLE_SHELF_LIFE_FRAC))
                si_r = primary_si[(oid, iid)]
                lt_m = float(si_r["lead_time_days_mean"])
                rop = avg_d * (ss_d + lt_m)
                s_max = rop + avg_d * cyc
                on_h = float(on_hand_map.get((oid, iid), 0.0))
                on_o = float(on_order_map.get((oid, iid), 0.0))
                ip = on_h + on_o
                if ip > rop:
                    continue
                pack, moq, mcap, u_p = float(si_r["pack_size"]), float(si_r["min_order_qty"]), float(si_r["max_supply_capacity"]), float(si_r["unit_price"])
                ord_q = round(math.ceil(max(moq, s_max - ip) / pack - 1e-12) * pack, 6)
                if ord_q > mcap:
                    ord_q = round(math.floor(mcap / pack + 1e-12) * pack, 6)
                if ord_q < moq:
                    ord_q = round(math.ceil(moq / pack - 1e-12) * pack, 6)
                arr_d = (origin_ts + pd.Timedelta(days=max(1, int(math.ceil(lt_m))))).strftime("%Y-%m-%d")
                recs.append(
                    Recommendation(
                        id=f"BASEV3_{origin.replace('-', '')}_{counter:04d}",
                        origin=origin, variant=variant, type="purchase_order",
                        outlet_id=oid, ingredient_id=iid, ingredient_name=str(im["ingredient_name"]),
                        quantity=ord_q, unit=str(im["unit"]), counterparty_id=str(si_r["supplier_id"]),
                        arrival_date=arr_d, cost_inr=round(ord_q * u_p, 2), expected_benefit_inr=0.0,
                        expected_stockout_prob_before=round(risk_map.get((origin, oid, iid), 0.0), 4),
                        expected_stockout_prob_after=round(risk_map.get((origin, oid, iid), 0.0), 4),
                        constraints_applied=["policy=baseline_sS_default", "v3_decision_time_only", f"ip({ip:.2f})<=s({rop:.2f})"],
                        evidence_refs=[f"pending_purchase_orders_v3_{dataset}:{origin}:{oid}:{iid}"],
                        numeric_justification=(
                            f"[DEFAULT baseline_sS v3 day-0] IP={ip:.2f} (on_hand={on_h:.2f}+on_order={on_o:.2f}) "
                            f"<= s={rop:.2f}; S={s_max:.2f} -> PO {ord_q:.2f} {im['unit']} from {si_r['supplier_id']} "
                            f"at INR {u_p:.2f} = INR {ord_q*u_p:.2f}, ETA {arr_d}."
                        ),
                        data_timestamp=origin, status="proposed",
                    )
                )
                counter += 1

    if write_outputs:
        rows = [{**r.model_dump(), "constraints_applied": "; ".join(r.constraints_applied), "evidence_refs": "; ".join(r.evidence_refs)} for r in recs]
        df = pd.DataFrame(rows) if rows else pd.DataFrame(columns=list(Recommendation.model_fields.keys()))
        df.to_csv(config.PROCESSED_DATA_DIR / f"recommendations_baseline_sS_v3_{dataset}.csv", index=False)
        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            df.to_sql(f"recommendations_baseline_sS_v3_{dataset}", conn, if_exists="replace", index=False)
            conn.commit()
    return recs


def evaluate_v3_policies(dataset: str = "warmup") -> dict[str, Any]:
    """Run CRN 3-total evaluation on v3 using eval-only actual arrivals for realized replay."""
    recs, feas_df, penalties = generate_v3_heuristic_recs(dataset=dataset, write_outputs=True)
    build_v3_baseline_day0_recs(dataset=dataset, write_outputs=True)

    batches = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")
    # Decision-time PO table for MC policy projection; eval-only table strictly for realized replay!
    decision_pos = read_csv_safe(config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{dataset}.csv")
    eval_arrivals = read_csv_safe(config.SIMULATED_DATA_DIR / f"po_actual_arrivals_eval_v3_{dataset}.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    transfer_costs = read_csv_safe(config.SIMULATED_DATA_DIR / "transfer_costs.csv")
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    recipes = read_csv_safe(config.RECIPES_CSV)
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])

    policy_map = {str(r["param_name"]): float(r["param_value"]) for _, r in policy_df.iterrows() if str(r["param_type"]) in ("float", "int")}
    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())
    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}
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

        # Realized replay uses eval-only ACTUAL arrivals (single deterministic draw repeated).
        real_arr = np.zeros((1, oc.HORIZON_DAYS, len(outlet_ids), len(ingredient_ids)), dtype=np.float64)
        real_it = np.zeros((1, len(outlet_ids), len(ingredient_ids)), dtype=np.float64)
        ea_o = eval_arrivals.loc[eval_arrivals["snapshot_origin"] == origin]
        for r in ea_o.itertuples(index=False):
            off = int((pd.Timestamp(r.actual_arrival_date) - start_ts).days)
            if 0 <= off < oc.HORIZON_DAYS:
                real_arr[0, off, o_idx[str(r.outlet_id)], i_idx[str(r.ingredient_id)]] += float(r.actual_remaining_delivered_qty)
            elif off >= oc.HORIZON_DAYS:
                real_it[0, o_idx[str(r.outlet_id)], i_idx[str(r.ingredient_id)]] += float(r.actual_remaining_delivered_qty)

        # MC replay uses strictly decision-time POs sampled ONCE!
        ext_dates = list(pd.date_range(dates[0], periods=oc.HORIZON_DAYS + 14, freq="D"))
        mc_ext = sample_decision_time_arrivals_v3(
            decision_pos, supplier_items, origin=origin, dates=ext_dates,
            outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            n_sims=n_sims_mc, rng=np.random.default_rng(oc.EVAL_SEED + 500),
        )
        mc_arr = mc_ext[:, :oc.HORIZON_DAYS, :, :]
        mc_it = mc_ext[:, oc.HORIZON_DAYS:, :, :].sum(axis=1)

        recs_o = [r for r in recs if r.origin == origin]
        for pol in ("do_nothing", "baseline_sS", "proposed_heuristic"):
            real_rows[pol].append(_simulate_policy_paths(
                policy=pol, origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
                ing_meta=ing_meta, opening_batches=batches,
                demand_paths=np.repeat(real_ing, n_sims_mc, axis=0),
                base_scheduled_arrivals=np.repeat(real_arr, n_sims_mc, axis=0),
                base_scheduled_in_transit=np.repeat(real_it, n_sims_mc, axis=0),
                supplier_items=supplier_items, transfer_costs=transfer_costs,
                policy_map=policy_map, recs_origin=recs_o, penalties=penalties,
                base_p50_ing_daily=base_p50_daily,
                crn_po_jitters=crn_po_jitters, crn_po_unrel=crn_po_unrel, crn_po_extra_delay=crn_po_extra,
            ))
            mc_rows[pol].append(_simulate_policy_paths(
                policy=pol, origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
                ing_meta=ing_meta, opening_batches=batches,
                demand_paths=mc_ing,
                base_scheduled_arrivals=mc_arr,
                base_scheduled_in_transit=mc_it,
                supplier_items=supplier_items, transfer_costs=transfer_costs,
                policy_map=policy_map, recs_origin=recs_o, penalties=penalties,
                base_p50_ing_daily=base_p50_daily,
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
                "penalty_mult": mult, "policy": x["policy"],
                "total_cost_no_salvage_inr": x["total_cost_no_salvage_inr"],
                "total_cost_with_salvage_inr": x["total_cost_with_salvage_inr"],
                "in_transit_credit_inr": x["in_transit_credit_inr"],
                "total_cost_with_salvage_and_intransit_inr": x["total_cost_with_salvage_and_intransit_inr"],
            })

    payload = {
        "dataset": dataset,
        "rec_counts": {k: int(v) for k, v in pd.Series([r.type for r in recs]).value_counts().to_dict().items()} if recs else {},
        "feasibility_counts": {k: int(v) for k, v in feas_df["outcome"].value_counts().to_dict().items()},
        "primary_realized": primary,
        "secondary_mc": secondary,
        "sensitivity": sens_rows,
        "rankings_with_salvage_and_intransit": rankings_both,
        "ranking_changed_with_both": len({tuple(v) for v in rankings_both.values()}) > 1,
    }
    write_json(payload, config.PROCESSED_DATA_DIR / f"optimization_eval_v3_{dataset}.json")
    pd.DataFrame(primary).to_csv(config.PROCESSED_DATA_DIR / f"policy_comparison_realized_v3_{dataset}.csv", index=False)
    pd.DataFrame(sens_rows).to_csv(config.PROCESSED_DATA_DIR / f"policy_sensitivity_v3_{dataset}.csv", index=False)
    return payload


if __name__ == "__main__":
    for ds in ("warmup", "stress"):
        r = evaluate_v3_policies(dataset=ds)
        print(f"\n=== OPT EVAL V3 ({ds.upper()}) ===")
        print("Recs:", r["rec_counts"], "| Feas:", r["feasibility_counts"])
        print(pd.DataFrame(r["primary_realized"])[["policy","stockout_freq_pct","service_level_pct","expiry_waste_qty","salvage_credit_inr","in_transit_credit_inr","total_cost_no_salvage_inr","total_cost_with_salvage_inr","total_cost_with_salvage_and_intransit_inr"]].to_string(index=False))
        print("Rankings (on-hand+in-transit):", r["rankings_with_salvage_and_intransit"], "changed?", r["ranking_changed_with_both"])
