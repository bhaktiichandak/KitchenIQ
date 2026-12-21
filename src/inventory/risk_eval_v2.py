"""Evaluation & v1-vs-v2 comparison for Stage 3b (warm-up v2 vs stress_test_v1).

ISOLATION NOTICE:
- Only evaluation modules (``risk_eval.py``, ``risk_eval_v2.py``) and tests may read
  ``scenario_labels`` / ``scenario_labels_v2``.
- Realized replay reuses the simulator's own FEFO dynamics, so it measures demand-forecast
  and supplier uncertainty ONLY and does NOT validate the simulator against reality.
"""

from __future__ import annotations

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
    sample_delivery_arrivals,
    sample_menu_and_ingredient_demand,
    simulate_fefo_inventory,
)
from src.inventory.risk_eval import _brier_score, _classification_metrics, _reliability_table

logger = get_logger("kitcheniq.risk_eval_v2")


def _evaluate_variant(
    label: str,
    batches_path,
    deliveries_path,
    risk_summary_path,
    risk_daily_path,
    scenario_labels_path,
) -> dict[str, Any]:
    risk_summary = read_csv_safe(risk_summary_path)
    risk_daily = read_csv_safe(risk_daily_path)
    batches = read_csv_safe(batches_path)
    deliveries = read_csv_safe(deliveries_path)
    # scenario_labels read ONLY here inside evaluation code for internal consistency check.
    labels = read_csv_safe(scenario_labels_path)

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")

    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())
    recipe_matrix = build_recipe_matrix(recipes, menu_item_ids, ingredient_ids)
    dummy_res = np.zeros((rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids)), dtype=np.float64)
    dummy_rng = np.random.default_rng(0)

    real_sums, det_sums = [], []
    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        act = sub["demand_quantity"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        p50 = sub["p50"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        am = sub["is_active"].to_numpy(dtype=bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        det_deliv = sample_delivery_arrivals(
            deliveries, supplier_items, origin=origin, dates=dates,
            outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            n_sims=1, rng=dummy_rng, deterministic=True,
        )
        _, real_ing = sample_menu_and_ingredient_demand(act, am, dummy_res, recipe_matrix, n_sims=1, rng=dummy_rng, deterministic=True)
        rs, _, _ = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches, demand_paths=real_ing, delivery_paths=det_deliv,
        )
        real_sums.append(rs)

        _, p50_ing = sample_menu_and_ingredient_demand(p50, am, dummy_res, recipe_matrix, n_sims=1, rng=dummy_rng, deterministic=True)
        ds, _, _ = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches, demand_paths=p50_ing, delivery_paths=det_deliv,
        )
        det_sums.append(ds)

    keys = ["origin", "outlet_id", "ingredient_id"]
    merged = (
        risk_summary[keys + ["stockout_prob_horizon", "expected_shortage_qty", "risk_class"]]
        .merge(
            pd.concat(real_sums, ignore_index=True)[keys + ["stockout_prob_horizon", "expected_shortage_qty"]].rename(
                columns={"stockout_prob_horizon": "observed_stockout", "expected_shortage_qty": "observed_shortage_qty"}
            ),
            on=keys,
            validate="one_to_one",
        )
        .merge(
            pd.concat(det_sums, ignore_index=True)[keys + ["stockout_prob_horizon"]].rename(
                columns={"stockout_prob_horizon": "det_p50_stockout"}
            ),
            on=keys,
            validate="one_to_one",
        )
    )

    y_true = merged["observed_stockout"].to_numpy(dtype=float)
    y_mc = merged["stockout_prob_horizon"].to_numpy(dtype=float)
    y_det = merged["det_p50_stockout"].to_numpy(dtype=float)

    easy_mask = (y_mc < wc.EASY_PROB_LOW) | (y_mc > wc.EASY_PROB_HIGH)
    uncertain_mask = ~easy_mask

    def _subset_metrics(mask: np.ndarray, name: str) -> dict[str, Any]:
        n = int(mask.sum())
        if n == 0:
            return {"subset": name, "count": 0, "brier_mc": None, "brier_det_p50": None}
        return {
            "subset": name,
            "count": n,
            "share_pct": round(100.0 * n / len(y_true), 2),
            "observed_stockout_rate": round(float(y_true[mask].mean()), 4),
            "mean_mc_pred_prob": round(float(y_mc[mask].mean()), 4),
            "brier_mc": round(_brier_score(y_true[mask], y_mc[mask]), 4),
            "brier_det_p50": round(_brier_score(y_true[mask], y_det[mask]), 4),
        }

    rel_df = _reliability_table(y_true, y_mc)
    by_scen = (
        merged.merge(
            labels.rename(columns={"snapshot_origin": "origin"})[keys + ["scenario_type"]],
            on=keys,
            validate="one_to_one",
        )
        .groupby("scenario_type", as_index=False)
        .agg(
            count=("origin", "size"),
            mean_predicted_prob=("stockout_prob_horizon", "mean"),
            observed_stockout_rate=("observed_stockout", "mean"),
            mean_predicted_shortage=("expected_shortage_qty", "mean"),
            mean_observed_shortage=("observed_shortage_qty", "mean"),
        )
        .sort_values("mean_predicted_prob", ascending=False)
    )

    prob_quantiles = {
        f"p{int(q*100):02d}": round(float(np.quantile(y_mc, q)), 4)
        for q in (0.0, 0.10, 0.25, 0.50, 0.75, 0.90, 1.0)
    }

    return {
        "variant": label,
        "n_cases": int(len(merged)),
        "risk_class_counts": {k: int(v) for k, v in merged["risk_class"].value_counts().to_dict().items()},
        "prob_quantiles": prob_quantiles,
        "observed_stockout_rate": round(float(y_true.mean()), 4),
        "mean_mc_predicted_prob": round(float(y_mc.mean()), 4),
        "mean_prob_bias_pred_minus_obs": round(float(y_mc.mean() - y_true.mean()), 4),
        "risk_underestimated": bool(y_mc.mean() < y_true.mean()),
        "brier_score_mc": round(_brier_score(y_true, y_mc), 4),
        "brier_score_det_p50": round(_brier_score(y_true, y_det), 4),
        "mc_at_0_5_threshold": _classification_metrics(y_true, (y_mc >= 0.50).astype(float)),
        "det_p50_baseline": _classification_metrics(y_true, y_det),
        "easy_vs_uncertain": [
            _subset_metrics(np.ones(len(y_true), dtype=bool), "all"),
            _subset_metrics(easy_mask, f"easy (<{wc.EASY_PROB_LOW} or >{wc.EASY_PROB_HIGH})"),
            _subset_metrics(uncertain_mask, f"uncertain ([{wc.EASY_PROB_LOW}, {wc.EASY_PROB_HIGH}])"),
        ],
        "reliability_df": rel_df,
        "by_scenario_df": by_scen,
    }


def run_v2_evaluation(write_outputs: bool = True) -> tuple[dict[str, Any], pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Evaluate warmup_v2 and compare read-only side by side with stress_test_v1."""
    v1_res = _evaluate_variant(
        "stress_test_v1",
        config.SIMULATED_DATA_DIR / "inventory_batches.csv",
        config.SIMULATED_DATA_DIR / "scheduled_deliveries.csv",
        config.STOCKOUT_RISK_CSV,
        config.STOCKOUT_RISK_DAILY_CSV,
        config.SIMULATED_DATA_DIR / "scenario_labels.csv",
    )
    v2_res = _evaluate_variant(
        "warmup_v2",
        config.SIMULATED_DATA_DIR / "inventory_batches_v2.csv",
        config.SIMULATED_DATA_DIR / "scheduled_deliveries_v2.csv",
        config.PROCESSED_DATA_DIR / "stockout_risk_v2.csv",
        config.PROCESSED_DATA_DIR / "stockout_risk_daily_v2.csv",
        config.SIMULATED_DATA_DIR / "scenario_labels_v2.csv",
    )

    rel_v2 = v2_res.pop("reliability_df")
    scen_v2 = v2_res.pop("by_scenario_df")
    v1_res.pop("reliability_df")
    scen_v1 = v1_res.pop("by_scenario_df")

    easy_rows = []
    for res in (v1_res, v2_res):
        for item in res["easy_vs_uncertain"]:
            easy_rows.append({"variant": res["variant"], **item})
    easy_df = pd.DataFrame(easy_rows)

    scen_cmp = scen_v1[["scenario_type", "count", "mean_predicted_prob", "observed_stockout_rate"]].merge(
        scen_v2[["scenario_type", "count", "mean_predicted_prob", "observed_stockout_rate"]],
        on="scenario_type",
        suffixes=("_v1", "_v2"),
    )

    payload = {
        "stage": "Stage 3b — Evaluation & stress_test_v1 vs warmup_v2 Comparison",
        "stress_test_v1": v1_res,
        "warmup_v2": v2_res,
        "disclaimers": [
            config.SYNTHETIC_DATA_NOTE,
            config.HISTORICAL_BACKTEST_NOTE,
            config.REALIZED_WEATHER_NOTE,
            config.RECIPE_ASSUMPTION_NOTE,
            "Realized replay reuses the simulator's own FEFO dynamics, so it measures demand-forecast and supplier uncertainty only and does NOT validate the simulator against reality.",
            "scenario_labels_v2 is read ONLY here for internal consistency sanity check.",
        ],
    }

    if write_outputs:
        write_json(payload, config.PROCESSED_DATA_DIR / "risk_evaluation_v2.json")
        rel_v2.to_csv(config.PROCESSED_DATA_DIR / "risk_reliability_v2.csv", index=False)
        scen_v2.to_csv(config.PROCESSED_DATA_DIR / "risk_by_scenario_v2.csv", index=False)
        easy_df.to_csv(config.PROCESSED_DATA_DIR / "risk_easy_vs_uncertain_v2.csv", index=False)
        scen_cmp.to_csv(config.PROCESSED_DATA_DIR / "risk_v1_vs_v2_scenario_cmp.csv", index=False)
        logger.info("Stage 3b eval complete: v2 obs_rate=%.3f, pred_mean=%.3f, brier_mc=%.4f vs det=%.4f",
                    v2_res["observed_stockout_rate"], v2_res["mean_mc_predicted_prob"],
                    v2_res["brier_score_mc"], v2_res["brier_score_det_p50"])

    return payload, rel_v2, scen_cmp, easy_df


if __name__ == "__main__":
    payload, rel_v2, scen_cmp, easy_df = run_v2_evaluation()
    print("=== V1 vs V2 SUMMARY ===")
    for k in ("stress_test_v1", "warmup_v2"):
        r = payload[k]
        print(f"  {k}: classes={r['risk_class_counts']}, obs={r['observed_stockout_rate']}, pred={r['mean_mc_predicted_prob']}, bias={r['mean_prob_bias_pred_minus_obs']:+.4f}, brier_mc={r['brier_score_mc']}, brier_det={r['brier_score_det_p50']}")
        print(f"    prob quantiles: {r['prob_quantiles']}")
    print("\n=== EASY vs UNCERTAIN BRIER ===")
    print(easy_df.to_string(index=False))
    print("\n=== SCENARIO COMPARISON (V1 vs V2) ===")
    print(scen_cmp.to_string(index=False))
    print("\n=== V2 RELIABILITY TABLE ===")
    print(rel_v2.to_string(index=False))
