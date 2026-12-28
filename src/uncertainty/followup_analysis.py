r"""Phase 2 extra follow-up analyses (read-only over frozen config & 2026 synthetic continuation).

1. Volume confound: WAPE & coverage per confidence label INSIDE 3 dish-volume bands (tertiles).
2. Critical-ratio distribution across the 25 dishes & rows; CR vs P50/P70/P80 split by CR < 0.5 vs >= 0.5;
   worst single origin and worst single dish for CR - P50.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import read_csv_safe
from src.uncertainty.config import DEFAULT_UNCERTAINTY_CONFIG, UncertaintyConfig
from src.uncertainty.evaluate import (
    _attach_causal_labels,
    _compute_prep_vectors,
    _cost_totals,
    _metrics_for_group,
)
from src.uncertainty.newsvendor import compute_dish_cost_and_shelf_life


def run_followup_analysis(
    *,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
    output_path: Path | None = None,
) -> dict[str, Any]:
    bt = read_csv_safe(config.PROJECT_ROOT / cfg.eval_csv_relpath)
    df = _attach_causal_labels(bt, cfg)

    fc_live = read_csv_safe(config.PROJECT_ROOT / "data" / "extended" / "synthetic" / "live_forecast_today.csv")
    price_map = fc_live.drop_duplicates("menu_item_id").set_index("menu_item_id")["regular_price"].astype(float).to_dict()
    name_map = fc_live.drop_duplicates("menu_item_id").set_index("menu_item_id")["menu_item_name"].astype(str).to_dict()
    dish_meta = compute_dish_cost_and_shelf_life()

    df["menu_item_name"] = [name_map.get(str(m), str(m)) for m in df["menu_item_id"]]
    df["regular_price"] = [float(price_map.get(str(m), 0.0)) for m in df["menu_item_id"]]
    df["recipe_cost"] = [float(dish_meta.get(str(m), {"recipe_cost_inr": 0.0})["recipe_cost_inr"]) for m in df["menu_item_id"]]
    df["limiting_shelf_life_days"] = [int(dish_meta.get(str(m), {"limiting_shelf_life_days": 7})["limiting_shelf_life_days"]) for m in df["menu_item_id"]]

    gm = np.maximum(0.0, df["regular_price"] - df["recipe_cost"])
    unsold = np.maximum(0.0, df["recipe_cost"] * (1.0 - cfg.default_salvage_fraction))
    df["raw_cr"] = np.where((gm + unsold) > 1e-9, gm / (gm + unsold), 0.50)

    # ── 1. Volume confound check on held-out origins 26..50 ───────────────────────
    all_origins = sorted(df["origin"].unique().tolist())
    hold_origins = set(all_origins[cfg.holdout_origin_start_idx:])
    hold_df = df.loc[df["origin"].isin(hold_origins)].copy()

    dish_mean_p50 = hold_df.groupby("menu_item_id")["lgbm_p50"].mean()
    q33, q67 = float(np.percentile(dish_mean_p50, 33.333)), float(np.percentile(dish_mean_p50, 66.667))

    def _vol_band(mid: str) -> str:
        v = float(dish_mean_p50.loc[mid])
        if v <= q33:
            return "low_volume"
        if v >= q67:
            return "high_volume"
        return "mid_volume"

    hold_df["volume_band"] = [_vol_band(str(m)) for m in hold_df["menu_item_id"]]
    vol_results: dict[str, Any] = {}
    band_separates: dict[str, bool] = {}

    # Poisson count-noise WAPE floor approximation: E|Y - mu| ≈ sqrt(2/pi) * sqrt(mu) ≈ 0.797885 * sqrt(mu)
    POISSON_MAD_FACTOR = float(np.sqrt(2.0 / np.pi))

    def _poisson_wape_floor(sub: pd.DataFrame) -> float | None:
        if sub.empty:
            return None
        mu = np.maximum(0.0, sub["lgbm_p50"].to_numpy(dtype=float))
        denom = float(mu.sum())
        if denom <= 1e-9:
            return None
        return round(float(100.0 * (POISSON_MAD_FACTOR * np.sqrt(mu)).sum() / denom), 2)

    for band in ("low_volume", "mid_volume", "high_volume"):
        bsub = hold_df.loc[hold_df["volume_band"] == band]
        lbl_metrics = {}
        for lbl in ("high", "medium", "low"):
            lsub = bsub.loc[bsub["confidence"] == lbl]
            m = _metrics_for_group(lsub)
            m["poisson_wape_floor_pct"] = _poisson_wape_floor(lsub)
            lbl_metrics[lbl] = m
        wh, wm, wl = lbl_metrics["high"]["wape_pct"], lbl_metrics["medium"]["wape_pct"], lbl_metrics["low"]["wape_pct"]
        sep = (wh is not None and wm is not None and wl is not None and wh < wm < wl)
        band_separates[band] = bool(sep)
        vol_results[band] = {
            "total_rows": int(len(bsub)),
            "dishes": int(bsub["menu_item_id"].nunique()),
            "band_poisson_wape_floor_pct": _poisson_wape_floor(bsub),
            "wape_monotonic_high_lt_med_lt_low": bool(sep),
            "by_label": lbl_metrics,
        }

    # ── 2. Critical-ratio distribution & splits (all 50 synthetic 2026 origins) ───
    dish_summary = df.drop_duplicates("menu_item_id")[["menu_item_id", "menu_item_name", "regular_price", "recipe_cost", "raw_cr"]].copy()
    dish_summary["clipped"] = (dish_summary["raw_cr"] < cfg.min_quantile) | (dish_summary["raw_cr"] > cfg.max_quantile)
    n_dishes_lt_05 = int((dish_summary["raw_cr"] < 0.50).sum())
    n_dishes_05_09 = int(((dish_summary["raw_cr"] >= 0.50) & (dish_summary["raw_cr"] <= 0.90)).sum())
    n_dishes_gt_09 = int((dish_summary["raw_cr"] > 0.90).sum())
    n_dishes_clipped = int(dish_summary["clipped"].sum())

    vecs, clipped_rows = _compute_prep_vectors(df, salvage_fraction=cfg.default_salvage_fraction, apply_shelf_cap=True, cfg=cfg)
    p50_arr = vecs["P50"]
    p50_10_arr = np.maximum(0.0, p50_arr * 1.10)
    p50_20_arr = np.maximum(0.0, p50_arr * 1.20)

    w_p50, l_p50, t_p50 = _cost_totals(df, p50_arr, salvage_fraction=cfg.default_salvage_fraction)
    w_p50_10, l_p50_10, t_p50_10 = _cost_totals(df, p50_10_arr, salvage_fraction=cfg.default_salvage_fraction)
    w_p50_20, l_p50_20, t_p50_20 = _cost_totals(df, p50_20_arr, salvage_fraction=cfg.default_salvage_fraction)
    _, _, t_p70 = _cost_totals(df, vecs["P70"], salvage_fraction=cfg.default_salvage_fraction)
    w_p80, l_p80, t_p80 = _cost_totals(df, vecs["P80"], salvage_fraction=cfg.default_salvage_fraction)
    w_cr, l_cr, t_cr = _cost_totals(df, vecs["critical_ratio"], salvage_fraction=cfg.default_salvage_fraction)

    df["cost_p50"] = t_p50
    df["cost_p50_plus_10"] = t_p50_10
    df["cost_p50_plus_20"] = t_p50_20
    df["cost_p70"] = t_p70
    df["cost_p80"] = t_p80
    df["cost_cr"] = t_cr
    df["cr_minus_p50"] = t_cr - t_p50
    df["cr_minus_p50_plus_10"] = t_cr - t_p50_10
    df["cr_minus_p50_plus_20"] = t_cr - t_p50_20
    df["cr_minus_p80"] = t_cr - t_p80

    def _worst_pair(diff_col: str) -> dict[str, Any]:
        orig_d = df.groupby("origin")[diff_col].sum().sort_values(ascending=False)
        dish_d = df.groupby(["menu_item_id", "menu_item_name", "raw_cr"], as_index=False)[diff_col].sum().sort_values(diff_col, ascending=False)
        wd = dish_d.iloc[0]
        return {
            "worst_origin": {"origin": str(orig_d.index[0]), "diff_inr": round(float(orig_d.iloc[0]), 2), "cr_worse_origins": int((orig_d > 1e-6).sum()), "total_origins": int(len(orig_d))},
            "worst_dish": {"menu_item_id": str(wd["menu_item_id"]), "menu_item_name": str(wd["menu_item_name"]), "raw_cr": round(float(wd["raw_cr"]), 4), "diff_inr": round(float(wd[diff_col]), 2), "cr_worse_dishes": int((dish_d[diff_col] > 1e-6).sum()), "total_dishes": int(len(dish_d))},
        }

    fixed_buffer_cmp = {
        "P50": {"waste_cost_inr": round(float(w_p50.sum()), 2), "lost_margin_inr": round(float(l_p50.sum()), 2), "total_cost_inr": round(float(t_p50.sum()), 2), "CR_minus_baseline_inr": round(float((t_cr - t_p50).sum()), 2)},
        "P50_plus_10pct": {"waste_cost_inr": round(float(w_p50_10.sum()), 2), "lost_margin_inr": round(float(l_p50_10.sum()), 2), "total_cost_inr": round(float(t_p50_10.sum()), 2), "CR_minus_baseline_inr": round(float((t_cr - t_p50_10).sum()), 2)},
        "P50_plus_20pct": {"waste_cost_inr": round(float(w_p50_20.sum()), 2), "lost_margin_inr": round(float(l_p50_20.sum()), 2), "total_cost_inr": round(float(t_p50_20.sum()), 2), "CR_minus_baseline_inr": round(float((t_cr - t_p50_20).sum()), 2)},
        "P80": {"waste_cost_inr": round(float(w_p80.sum()), 2), "lost_margin_inr": round(float(l_p80.sum()), 2), "total_cost_inr": round(float(t_p80.sum()), 2), "CR_minus_baseline_inr": round(float((t_cr - t_p80).sum()), 2)},
        "critical_ratio": {"waste_cost_inr": round(float(w_cr.sum()), 2), "lost_margin_inr": round(float(l_cr.sum()), 2), "total_cost_inr": round(float(t_cr.sum()), 2), "CR_minus_baseline_inr": 0.0},
    }

    # Gross-margin compression sensitivity: cut GM to 30%, 50%, 70% of current value (recipe_cost fixed!)
    gm_orig = np.maximum(0.0, df["regular_price"].to_numpy(dtype=float) - df["recipe_cost"].to_numpy(dtype=float))
    rc_orig = df["recipe_cost"].to_numpy(dtype=float)
    gm_sensitivity = []
    for fac in (0.30, 0.50, 0.70, 1.00):
        gm_new = gm_orig * fac
        price_new = rc_orig + gm_new
        sub_gm = df.copy()
        sub_gm["regular_price"] = price_new
        raw_cr_new = np.where((gm_new + rc_orig) > 1e-9, gm_new / (gm_new + rc_orig), 0.50)
        ds_new = pd.Series(raw_cr_new).groupby(sub_gm["menu_item_id"]).first()
        v_new, clp_new = _compute_prep_vectors(sub_gm, salvage_fraction=0.0, apply_shelf_cap=True, cfg=cfg)
        _, _, tg_p50 = _cost_totals(sub_gm, v_new["P50"], salvage_fraction=0.0)
        _, _, tg_p50_10 = _cost_totals(sub_gm, np.maximum(0.0, v_new["P50"] * 1.10), salvage_fraction=0.0)
        _, _, tg_p50_20 = _cost_totals(sub_gm, np.maximum(0.0, v_new["P50"] * 1.20), salvage_fraction=0.0)
        _, _, tg_p80 = _cost_totals(sub_gm, v_new["P80"], salvage_fraction=0.0)
        _, _, tg_cr = _cost_totals(sub_gm, v_new["critical_ratio"], salvage_fraction=0.0)
        gm_sensitivity.append({
            "gm_factor": fac,
            "gm_pct_of_current": int(round(fac * 100)),
            "dishes_below_0_50": int((ds_new < 0.50).sum()),
            "dishes_0_50_to_0_90": int(((ds_new >= 0.50) & (ds_new <= 0.90)).sum()),
            "dishes_above_0_90": int((ds_new > 0.90).sum()),
            "clipped_rows": int(clp_new),
            "min_raw_cr": round(float(ds_new.min()), 4),
            "median_raw_cr": round(float(ds_new.median()), 4),
            "max_raw_cr": round(float(ds_new.max()), 4),
            "P50_total_inr": round(float(tg_p50.sum()), 2),
            "P50_plus_10pct_total_inr": round(float(tg_p50_10.sum()), 2),
            "P50_plus_20pct_total_inr": round(float(tg_p50_20.sum()), 2),
            "P80_total_inr": round(float(tg_p80.sum()), 2),
            "CR_total_inr": round(float(tg_cr.sum()), 2),
            "CR_minus_P50_inr": round(float((tg_cr - tg_p50).sum()), 2),
            "CR_minus_P80_inr": round(float((tg_cr - tg_p80).sum()), 2),
        })

    def _split_block(sub: pd.DataFrame) -> dict[str, Any]:
        if sub.empty:
            return {"rows": 0, "dishes": 0}
        return {
            "rows": int(len(sub)),
            "dishes": int(sub["menu_item_id"].nunique()),
            "P50_total_inr": round(float(sub["cost_p50"].sum()), 2),
            "P70_total_inr": round(float(sub["cost_p70"].sum()), 2),
            "P80_total_inr": round(float(sub["cost_p80"].sum()), 2),
            "CR_total_inr": round(float(sub["cost_cr"].sum()), 2),
            "CR_minus_P50_inr": round(float(sub["cost_cr"].sum() - sub["cost_p50"].sum()), 2),
            "CR_minus_P70_inr": round(float(sub["cost_cr"].sum() - sub["cost_p70"].sum()), 2),
            "CR_minus_P80_inr": round(float(sub["cost_cr"].sum() - sub["cost_p80"].sum()), 2),
        }

    orig_diff = df.groupby("origin")["cr_minus_p50"].sum().sort_values(ascending=False)
    worst_origin_id = str(orig_diff.index[0])
    worst_origin_val = round(float(orig_diff.iloc[0]), 2)
    best_origin_id = str(orig_diff.index[-1])
    best_origin_val = round(float(orig_diff.iloc[-1]), 2)

    dish_diff = df.groupby(["menu_item_id", "menu_item_name", "raw_cr"], as_index=False)["cr_minus_p50"].sum().sort_values("cr_minus_p50", ascending=False)
    worst_dish_row = dish_diff.iloc[0]
    best_dish_row = dish_diff.iloc[-1]

    out = {
        "data_source": cfg.eval_csv_relpath,
        "is_synthetic_continuation": True,
        "config_commit": "1b8db3c",
        "volume_confound_holdout_26_to_50": {
            "dish_mean_p50_tertile_cutoffs": {"q33": round(q33, 2), "q67": round(q67, 2)},
            "poisson_wape_floor_formula": "100 * sum(sqrt(2/pi) * sqrt(P50)) / sum(P50) where sqrt(2/pi) ≈ 0.7979 (Poisson count noise alone)",
            "bands_separating_wape": band_separates,
            "all_bands_separate_wape": all(band_separates.values()),
            "bands": vol_results,
        },
        "critical_ratio_analysis_all_50": {
            "dish_distribution": {
                "total_dishes": int(len(dish_summary)),
                "below_0_50": n_dishes_lt_05,
                "between_0_50_and_0_90": n_dishes_05_09,
                "above_0_90": n_dishes_gt_09,
                "clipped_total_dishes": n_dishes_clipped,
                "clipped_rows_of_43750": clipped_rows,
                "min_raw_cr": round(float(dish_summary["raw_cr"].min()), 4),
                "median_raw_cr": round(float(dish_summary["raw_cr"].median()), 4),
                "max_raw_cr": round(float(dish_summary["raw_cr"].max()), 4),
            },
            "fixed_buffer_comparison": fixed_buffer_cmp,
            "worst_cases_by_baseline": {
                "CR_minus_P50": _worst_pair("cr_minus_p50"),
                "CR_minus_P80": _worst_pair("cr_minus_p80"),
                "CR_minus_P50_plus_10pct": _worst_pair("cr_minus_p50_plus_10"),
                "CR_minus_P50_plus_20pct": _worst_pair("cr_minus_p50_plus_20"),
            },
            "gross_margin_compression_sensitivity": gm_sensitivity,
            "split_below_0_50": _split_block(df.loc[df["raw_cr"] < 0.50]),
            "split_at_or_above_0_50": _split_block(df.loc[df["raw_cr"] >= 0.50]),
            "worst_single_origin_cr_minus_p50": {"origin": worst_origin_id, "cr_minus_p50_inr": worst_origin_val},
            "best_single_origin_cr_minus_p50": {"origin": best_origin_id, "cr_minus_p50_inr": best_origin_val},
            "worst_single_dish_cr_minus_p50": {
                "menu_item_id": str(worst_dish_row["menu_item_id"]),
                "menu_item_name": str(worst_dish_row["menu_item_name"]),
                "raw_cr": round(float(worst_dish_row["raw_cr"]), 4),
                "cr_minus_p50_inr": round(float(worst_dish_row["cr_minus_p50"]), 2),
            },
            "best_single_dish_cr_minus_p50": {
                "menu_item_id": str(best_dish_row["menu_item_id"]),
                "menu_item_name": str(best_dish_row["menu_item_name"]),
                "raw_cr": round(float(best_dish_row["raw_cr"]), 4),
                "cr_minus_p50_inr": round(float(best_dish_row["cr_minus_p50"]), 2),
            },
            "per_dish_ratios": [
                {
                    "menu_item_id": str(r.menu_item_id),
                    "menu_item_name": str(r.menu_item_name),
                    "regular_price": round(float(r.regular_price), 2),
                    "recipe_cost": round(float(r.recipe_cost), 2),
                    "raw_cr": round(float(r.raw_cr), 4),
                    "clipped": bool(r.clipped),
                }
                for r in dish_summary.sort_values("raw_cr").itertuples(index=False)
            ],
        },
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    p = config.PROJECT_ROOT / "reports" / "uncertainty" / "phase2_followup.json"
    res = run_followup_analysis(output_path=p)
    print(f"Wrote {p}")
    print(json.dumps({
        "bands_separating_wape": res["volume_confound_holdout_26_to_50"]["bands_separating_wape"],
        "all_bands_separate_wape": res["volume_confound_holdout_26_to_50"]["all_bands_separate_wape"],
        "dish_distribution": res["critical_ratio_analysis_all_50"]["dish_distribution"],
        "split_below_0_50": res["critical_ratio_analysis_all_50"]["split_below_0_50"],
        "split_at_or_above_0_50": res["critical_ratio_analysis_all_50"]["split_at_or_above_0_50"],
        "worst_origin": res["critical_ratio_analysis_all_50"]["worst_single_origin_cr_minus_p50"],
        "worst_dish": res["critical_ratio_analysis_all_50"]["worst_single_dish_cr_minus_p50"],
    }, indent=2))
