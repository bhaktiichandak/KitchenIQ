"""Stage 3c (v3): Leakage-free delivery uncertainty (single delay draw) & risk estimation.

STRICT ANTI-LEAKAGE:
- Reads ONLY ``pending_purchase_orders_v3_{dataset}.csv`` (order_date, expected_delivery_date,
  remaining_qty, is_overdue, is_partially_delivered).
- NEVER reads ``po_actual_arrivals_eval_v3_{dataset}.csv``, ``scheduled_deliveries*.csv``,
  ``scenario_labels*``, or realized planning-week demand.

ARRIVAL ASSUMPTION (SINGLE delay draw — no double counting; separate quantity draw):
- Not-yet-due PO (``is_overdue == 0``, i.e. ``expected_delivery_date > snapshot_origin``):
    Single delay draw = ``max(0, round(N(0, lead_time_days_sd)))`` when reliable, or
    ``DiscreteUniform[2, 5]`` when unreliable (prob ``1 - reliability``).
    ``arrival = max(origin + 1d, expected_delivery_date + delay)``.
- Overdue PO (``is_overdue == 1``, i.e. ``expected_delivery_date <= snapshot_origin``):
    Already missed its ETA; earliest arrival is ``origin + 1d``.
    Single delay draw ``rem_delay ~ DiscreteUniform[low, high]`` (baseline assumption: ``[0, 3]`` days;
    sensitivity tested at earlier ``[0, 1]`` and later ``[1, 5]``).
    NO second reliability delay is added on top!
- Quantity draw (separate from delay):
    With prob ``(1 - reliability) * PARTIAL_FILL_PROB_WHEN_UNRELIABLE``,
    delivered qty = ``remaining_qty * Uniform(0.50, 0.85)``; else ``remaining_qty``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json
from src.inventory import risk_config as rc
from src.inventory.risk import (
    _parse_bool,
    build_recipe_matrix,
    build_residual_tensor,
    load_validation_and_test_residuals,
    sample_menu_and_ingredient_demand,
    simulate_fefo_inventory,
)

logger = get_logger("kitcheniq.risk_v3")

# Overdue remaining-delay assumption ranges (days past origin + 1d).
OVERDUE_DELAY_ASSUMPTIONS: dict[str, tuple[int, int]] = {
    "earlier": (0, 1),
    "baseline": (0, 3),
    "later": (1, 5),
}


def sample_decision_time_arrivals_v3(
    decision_pos: pd.DataFrame,
    supplier_items: pd.DataFrame,
    *,
    origin: str,
    dates: list[pd.Timestamp],
    outlet_ids: list[str],
    ingredient_ids: list[str],
    n_sims: int,
    rng: np.random.Generator,
    overdue_delay_range: tuple[int, int] = OVERDUE_DELAY_ASSUMPTIONS["baseline"],
) -> np.ndarray:
    """Sample strictly future PO arrivals using ONE delay draw and ONE quantity draw.

    Uses ONLY decision-time PO columns (never ``actual_arrival_date``).
    """
    h_days = len(dates)
    origin_ts = pd.Timestamp(origin)
    start_ts = dates[0]  # origin + 1d
    arrivals = np.zeros((n_sims, h_days, len(outlet_ids), len(ingredient_ids)), dtype=np.float64)
    if decision_pos.empty:
        return arrivals

    sub = decision_pos.loc[decision_pos["snapshot_origin"] == origin].copy()
    if sub.empty:
        return arrivals

    si_lookup = supplier_items.set_index(["supplier_id", "outlet_id", "ingredient_id"])[
        ["lead_time_days_sd", "reliability"]
    ].to_dict("index")
    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}

    for row in sub.itertuples(index=False):
        oi = o_idx.get(str(row.outlet_id))
        ii = i_idx.get(str(row.ingredient_id))
        if oi is None or ii is None:
            continue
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

        # SINGLE delay draw per PO (strictly future: day_offset >= 0 corresponds to >= origin + 1d).
        if is_overdue:
            low_d, high_d = overdue_delay_range
            day_offsets = rng.integers(low_d, high_d + 1, size=n_sims)
        else:
            exp_ts = pd.Timestamp(row.expected_delivery_date)
            base_off = max(0, int((exp_ts - start_ts).days))
            unreliable_delay_flag = rng.random(size=n_sims) > reliability
            jitter_days = np.rint(rng.normal(0.0, lt_sd, size=n_sims)).astype(int)
            late_days = rng.integers(
                rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[0],
                rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[1] + 1,
                size=n_sims,
            )
            single_delay = np.where(unreliable_delay_flag, late_days, np.maximum(0, jitter_days))
            day_offsets = np.maximum(0, base_off + single_delay)

        # Guarantee strictly future arrival (>= snapshot_origin + 1 day)
        assert int(day_offsets.min()) >= 0

        # Separate quantity draw for partial fill (independent of delay draw).
        partial_prob = (1.0 - reliability) * rc.PARTIAL_FILL_PROB_WHEN_UNRELIABLE
        partial_flag = rng.random(size=n_sims) < partial_prob
        fill_frac = np.where(
            partial_flag,
            rng.uniform(*rc.PARTIAL_FILL_FRACTION_RANGE, size=n_sims),
            1.0,
        )
        qty_sim = rem_qty * fill_frac

        in_window = (day_offsets >= 0) & (day_offsets < h_days)
        if np.any(in_window):
            sims_in = np.nonzero(in_window)[0]
            np.add.at(arrivals, (sims_in, day_offsets[in_window], oi, ii), qty_sim[in_window])

    return arrivals


def run_risk_v3(
    *,
    dataset: str = "warmup",
    overdue_assumption: str = "baseline",
    n_sims: int = rc.DEFAULT_N_SIMS,
    seed: int = rc.DEFAULT_SEED,
    batches_df: pd.DataFrame | None = None,
    decision_pos_df: pd.DataFrame | None = None,
    write_outputs: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Run leakage-free v3 unmitigated stock-out risk estimation."""
    if overdue_assumption not in OVERDUE_DELAY_ASSUMPTIONS:
        raise ValueError(f"Unknown overdue_assumption '{overdue_assumption}'.")
    overdue_range = OVERDUE_DELAY_ASSUMPTIONS[overdue_assumption]

    rng = np.random.default_rng(seed)
    val_res, _, residual_analysis = load_validation_and_test_residuals()

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    bt = bt.drop(columns=["demand_quantity"], errors="ignore")

    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")

    if batches_df is None:
        batches_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")
    if decision_pos_df is None:
        decision_pos_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{dataset}.csv")

    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())

    res_tensor, _ = build_residual_tensor(val_res, outlet_ids, menu_item_ids, value_col="resid_p50")
    recipe_matrix = build_recipe_matrix(recipes, menu_item_ids, ingredient_ids)
    horizon_scales = np.array(rc.MEASURED_HORIZON_DISPERSION_RATIOS, dtype=np.float64)

    all_sums, all_days, diags = [], [], []
    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        base_p50 = sub["p50"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        active_mask = sub["is_active"].to_numpy(dtype=bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        _, ing_paths = sample_menu_and_ingredient_demand(
            base_p50, active_mask, res_tensor, recipe_matrix,
            n_sims=n_sims, rng=rng, horizon_scales=horizon_scales, deterministic=False,
        )
        deliv_paths = sample_decision_time_arrivals_v3(
            decision_pos_df, supplier_items, origin=origin, dates=dates,
            outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            n_sims=n_sims, rng=rng, overdue_delay_range=overdue_range,
        )
        s_df, d_df, diag = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches_df,
            demand_paths=ing_paths, delivery_paths=deliv_paths, incoming_transfers=None,
        )
        all_sums.append(s_df)
        all_days.append(d_df)
        diags.append(diag)

    summary_df = pd.concat(all_sums, ignore_index=True)
    daily_df = pd.concat(all_days, ignore_index=True)
    meta = {
        "stage": f"Stage 3c (v3) — Leakage-Free Unmitigated Risk ({dataset}, overdue={overdue_assumption})",
        "dataset": dataset,
        "overdue_assumption": overdue_assumption,
        "overdue_delay_range_days_after_origin_plus_1": list(overdue_range),
        "n_sims": n_sims,
        "seed": seed,
        "risk_class_counts": {k: int(v) for k, v in summary_df["risk_class"].value_counts().to_dict().items()},
        "mean_stockout_prob": round(float(summary_df["stockout_prob_horizon"].mean()), 4),
        "mean_expected_shortage": round(float(summary_df["expected_shortage_qty"].mean()), 4),
        "max_conservation_error": max(d["max_conservation_error"] for d in diags),
        "disclaimers": [
            config.SYNTHETIC_DATA_NOTE,
            config.HISTORICAL_BACKTEST_NOTE,
            config.REALIZED_WEATHER_NOTE,
            config.RECIPE_ASSUMPTION_NOTE,
            "Unmitigated risk (no new orders, transfers, or promotions during horizon).",
            "Decision-time PO table only (actual arrival dates never read).",
        ],
    }

    if write_outputs and overdue_assumption == "baseline":
        summary_df.to_csv(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv", index=False)
        daily_df.to_csv(config.PROCESSED_DATA_DIR / f"stockout_risk_daily_v3_{dataset}.csv", index=False)
        write_json(meta, config.PROCESSED_DATA_DIR / f"stockout_risk_metadata_v3_{dataset}.json")
        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            summary_df.to_sql(f"stockout_risk_v3_{dataset}", conn, if_exists="replace", index=False)
            daily_df.to_sql(f"stockout_risk_daily_v3_{dataset}", conn, if_exists="replace", index=False)
            conn.commit()
        logger.info("Risk v3 (%s) saved: classes=%s, mean_prob=%.4f", dataset, meta["risk_class_counts"], meta["mean_stockout_prob"])

    return summary_df, daily_df, meta


def evaluate_risk_v3_against_eval_only(dataset: str = "warmup") -> dict[str, Any]:
    """Evaluate v3 unmitigated risk against eval-only actual arrivals (ONLY eval reads actuals!)."""
    from src.inventory.risk_eval import _brier_score, _reliability_table

    risk_sum = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv")
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")
    # EVAL-ONLY table read strictly inside evaluation function!
    eval_arrivals = read_csv_safe(config.SIMULATED_DATA_DIR / f"po_actual_arrivals_eval_v3_{dataset}.csv")

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())
    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}
    recipe_matrix = build_recipe_matrix(recipes, menu_item_ids, ingredient_ids)
    dummy_res = np.zeros((rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids)))
    dummy_rng = np.random.default_rng(0)

    real_sums = []
    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        start_ts = dates[0]
        act = sub["demand_quantity"].to_numpy(float).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        am = sub["is_active"].to_numpy(bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        _, real_ing = sample_menu_and_ingredient_demand(act, am, dummy_res, recipe_matrix, n_sims=1, rng=dummy_rng, deterministic=True)

        arr = np.zeros((1, rc.HORIZON_DAYS, len(outlet_ids), len(ingredient_ids)), dtype=np.float64)
        ea_o = eval_arrivals.loc[eval_arrivals["snapshot_origin"] == origin]
        for r in ea_o.itertuples(index=False):
            off = int((pd.Timestamp(r.actual_arrival_date) - start_ts).days)
            if 0 <= off < rc.HORIZON_DAYS:
                arr[0, off, o_idx[str(r.outlet_id)], i_idx[str(r.ingredient_id)]] += float(r.actual_remaining_delivered_qty)

        rs, _, _ = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches, demand_paths=real_ing, delivery_paths=arr,
        )
        real_sums.append(rs)

    keys = ["origin", "outlet_id", "ingredient_id"]
    merged = risk_sum[keys + ["stockout_prob_horizon", "expected_shortage_qty"]].merge(
        pd.concat(real_sums, ignore_index=True)[keys + ["stockout_prob_horizon"]].rename(columns={"stockout_prob_horizon": "observed_stockout"}),
        on=keys, validate="one_to_one",
    )
    y_true = merged["observed_stockout"].to_numpy(float)
    y_mc = merged["stockout_prob_horizon"].to_numpy(float)
    easy_mask = (y_mc < 0.05) | (y_mc > 0.95)
    unc_mask = ~easy_mask

    return {
        "dataset": dataset,
        "observed_stockout_rate": round(float(y_true.mean()), 4),
        "mean_mc_predicted_prob": round(float(y_mc.mean()), 4),
        "bias_pred_minus_obs": round(float(y_mc.mean() - y_true.mean()), 4),
        "brier_all": round(_brier_score(y_true, y_mc), 4),
        "easy_count": int(easy_mask.sum()),
        "brier_easy": round(_brier_score(y_true[easy_mask], y_mc[easy_mask]), 4) if easy_mask.any() else None,
        "uncertain_count": int(unc_mask.sum()),
        "brier_uncertain": round(_brier_score(y_true[unc_mask], y_mc[unc_mask]), 4) if unc_mask.any() else None,
        "reliability": _reliability_table(y_true, y_mc).to_dict("records"),
    }


def run_all_risk_v3() -> dict[str, Any]:
    results: dict[str, Any] = {}
    for ds in ("warmup", "stress"):
        _, _, m_base = run_risk_v3(dataset=ds, overdue_assumption="baseline", write_outputs=True)
        ev = evaluate_risk_v3_against_eval_only(dataset=ds)
        sens = {}
        for assump in ("earlier", "baseline", "later"):
            _, _, ms = run_risk_v3(dataset=ds, overdue_assumption=assump, write_outputs=False)
            sens[assump] = {
                "range_days": ms["overdue_delay_range_days_after_origin_plus_1"],
                "mean_stockout_prob": ms["mean_stockout_prob"],
                "mean_expected_shortage": ms["mean_expected_shortage"],
                "risk_class_counts": ms["risk_class_counts"],
            }
        results[ds] = {"meta": m_base, "eval": ev, "overdue_sensitivity": sens}
    write_json(results, config.PROCESSED_DATA_DIR / "risk_evaluation_v3.json")
    return results


if __name__ == "__main__":
    out = run_all_risk_v3()
    for ds, d in out.items():
        print(f"\n=== RISK V3 ({ds.upper()}) ===")
        print("Classes:", d["meta"]["risk_class_counts"])
        print("Eval:", {k: v for k, v in d["eval"].items() if k != "reliability"})
        print("Overdue sensitivity:", d["overdue_sensitivity"])
