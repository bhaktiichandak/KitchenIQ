r"""Phase 2 out-of-sample evaluation on synthetic 2026 continuation (50 weekly origins).

NEVER touches Dec 2025 ``recursive_forecast_backtest.csv`` or ``2024–2025`` training/calibration data.
Real QR orders are reported separately as ``N/A — 0 real orders`` (never mixed).

Usage:
    .\venv\Scripts\python.exe -m src.uncertainty.evaluate
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import read_csv_safe
from src.uncertainty.confidence import score_confidence_label
from src.uncertainty.config import DEFAULT_UNCERTAINTY_CONFIG, UncertaintyConfig
from src.uncertainty.newsvendor import compute_dish_cost_and_shelf_life, interpolate_quantile_clipped


def _bootstrap_ci_mean_diff(diffs: np.ndarray, *, n_resamples: int, seed: int, ci: float) -> dict[str, float]:
    rng = np.random.default_rng(int(seed))
    n = len(diffs)
    idx = rng.integers(0, n, size=(int(n_resamples), n))
    means = diffs[idx].mean(axis=1)
    alpha = (1.0 - ci) / 2.0
    lo, hi = np.percentile(means, [100.0 * alpha, 100.0 * (1.0 - alpha)])
    return {
        "mean_diff": round(float(diffs.mean()), 2),
        "ci_low": round(float(lo), 2),
        "ci_high": round(float(hi), 2),
        "ci_level": ci,
    }


def _real_qr_order_count() -> int:
    db = config.SIMULATED_DATA_DIR / "customer_orders_v1.sqlite"
    if not db.exists():
        return 0
    try:
        with sqlite3.connect(db) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM customer_orders").fetchone()[0])
    except Exception:
        return 0


def _attach_causal_labels(bt: pd.DataFrame, cfg: UncertaintyConfig) -> pd.DataFrame:
    """Attach strictly causal confidence labels (date < origin; drift_fallback EXCLUDED)."""
    df = bt.copy()
    df["origin"] = df["origin"].astype(str).str[:10]
    df["date"] = df["date"].astype(str).str[:10]
    for col in ("actual", "lgbm_p10", "lgbm_p50", "lgbm_p90"):
        df[col] = df[col].astype(float)
    df["horizon"] = df["horizon"].astype(int)

    act26 = df.drop_duplicates(["date", "outlet_id", "menu_item_id"])[["date", "outlet_id", "menu_item_id", "actual", "lgbm_p50"]]
    wape_map: dict[tuple[str, str, str], float | None] = {}
    for orig in sorted(df["origin"].unique().tolist()):
        lo = (pd.Timestamp(orig) - pd.Timedelta(days=cfg.rolling_wape_window_days)).strftime("%Y-%m-%d")
        past = act26.loc[(act26["date"] >= lo) & (act26["date"] < orig)]
        if past.empty:
            glob_w: float | None = None
            by_oi: dict[tuple[str, str], float] = {}
        else:
            glob_w = float(100.0 * (past["actual"] - past["lgbm_p50"]).abs().sum() / max(1.0, past["actual"].abs().sum()))
            by_oi = {
                (str(k[0]), str(k[1])): float(100.0 * (g["actual"] - g["lgbm_p50"]).abs().sum() / max(1.0, g["actual"].abs().sum()))
                for k, g in past.groupby(["outlet_id", "menu_item_id"])
                if float(g["actual"].abs().sum()) > 0
            }
        for oid in df["outlet_id"].unique():
            for mid in df["menu_item_id"].unique():
                wape_map[(orig, str(oid), str(mid))] = by_oi.get((str(oid), str(mid)), glob_w)

    labels = []
    scores = []
    rws = []
    rwapes = []
    for r in df.itertuples(index=False):
        sc = score_confidence_label(
            p10=float(r.lgbm_p10),
            p50=float(r.lgbm_p50),
            p90=float(r.lgbm_p90),
            recent_wape_pct=wape_map.get((str(r.origin), str(r.outlet_id), str(r.menu_item_id))),
            cfg=cfg,
        )
        labels.append(sc["confidence"])
        scores.append(sc["uncertainty_score"])
        rws.append(sc["rel_width"])
        rwapes.append(sc["recent_wape_pct"])
    df["confidence"] = labels
    df["uncertainty_score"] = scores
    df["rel_width"] = rws
    df["recent_wape_pct"] = rwapes
    return df


def _metrics_for_group(g: pd.DataFrame) -> dict[str, Any]:
    if g.empty:
        return {"rows": 0, "mean_actual": 0.0, "wape_pct": None, "coverage_pct": None, "mae": None}
    act = g["actual"].to_numpy(dtype=float)
    p10 = g["lgbm_p10"].to_numpy(dtype=float)
    p50 = g["lgbm_p50"].to_numpy(dtype=float)
    p90 = g["lgbm_p90"].to_numpy(dtype=float)
    err = np.abs(act - p50)
    cov = np.mean((act >= p10) & (act <= p90)) * 100.0
    wape = 100.0 * err.sum() / max(1e-9, np.abs(act).sum())
    return {
        "rows": int(len(g)),
        "mean_actual": round(float(act.mean()), 2),
        "wape_pct": round(float(wape), 2),
        "coverage_pct": round(float(cov), 2),
        "mae": round(float(err.mean()), 2),
    }


def _cost_totals(
    df: pd.DataFrame,
    prep_qty: np.ndarray,
    *,
    salvage_fraction: float,
    price_mult: float = 1.0,
    cost_mult: float = 1.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    act = df["actual"].to_numpy(dtype=float)
    price = df["regular_price"].to_numpy(dtype=float) * price_mult
    rcost = df["recipe_cost"].to_numpy(dtype=float) * cost_mult
    gm = np.maximum(0.0, price - rcost)
    unsold_cost = np.maximum(0.0, rcost * (1.0 - salvage_fraction))
    waste_cost = np.maximum(0.0, prep_qty - act) * unsold_cost
    lost_gm = np.maximum(0.0, act - prep_qty) * gm
    return waste_cost, lost_gm, waste_cost + lost_gm


def _compute_prep_vectors(
    df: pd.DataFrame,
    *,
    salvage_fraction: float,
    price_mult: float = 1.0,
    cost_mult: float = 1.0,
    apply_shelf_cap: bool = True,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> tuple[dict[str, np.ndarray], int]:
    p10 = df["lgbm_p10"].to_numpy(dtype=float)
    p50 = df["lgbm_p50"].to_numpy(dtype=float)
    p90 = df["lgbm_p90"].to_numpy(dtype=float)
    price = df["regular_price"].to_numpy(dtype=float) * price_mult
    rcost = df["recipe_cost"].to_numpy(dtype=float) * cost_mult
    shelf = df["limiting_shelf_life_days"].to_numpy(dtype=float)
    gm = np.maximum(0.0, price - rcost)
    unsold = np.maximum(0.0, rcost * (1.0 - salvage_fraction))

    vecs: dict[str, np.ndarray] = {}
    for q in cfg.fixed_buffer_quantiles:
        key = f"P{int(round(q * 100))}"
        arr = np.empty(len(df), dtype=float)
        for i in range(len(df)):
            arr[i], _, _, _ = interpolate_quantile_clipped(q=q, p10=p10[i], p50=p50[i], p90=p90[i], cfg=cfg)
        vecs[key] = arr

    cr_arr = np.empty(len(df), dtype=float)
    clipped_count = 0
    for i in range(len(df)):
        den = gm[i] + unsold[i]
        raw_cr = (gm[i] / den) if den > 1e-9 else 0.50
        v, _, clp, _ = interpolate_quantile_clipped(q=raw_cr, p10=p10[i], p50=p50[i], p90=p90[i], cfg=cfg)
        if clp:
            clipped_count += 1
        if apply_shelf_cap:
            v = min(v, max(0.0, shelf[i] * max(0.0, p50[i])))
        cr_arr[i] = v
    vecs["critical_ratio"] = cr_arr
    return vecs, clipped_count


def run_phase2_evaluation(
    *,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
    output_path: Path | None = None,
) -> dict[str, Any]:
    bt = read_csv_safe(config.PROJECT_ROOT / cfg.eval_csv_relpath)
    df = _attach_causal_labels(bt, cfg)

    # Attach synthetic regular price + recipe cost + limiting shelf life
    fc_live = read_csv_safe(config.PROJECT_ROOT / "data" / "extended" / "synthetic" / "live_forecast_today.csv")
    price_map = fc_live.drop_duplicates("menu_item_id").set_index("menu_item_id")["regular_price"].astype(float).to_dict()
    dish_meta = compute_dish_cost_and_shelf_life()
    df["regular_price"] = [float(price_map.get(str(m), 0.0)) for m in df["menu_item_id"]]
    df["recipe_cost"] = [float(dish_meta.get(str(m), {"recipe_cost_inr": 0.0})["recipe_cost_inr"]) for m in df["menu_item_id"]]
    df["limiting_shelf_life_days"] = [int(dish_meta.get(str(m), {"limiting_shelf_life_days": 7})["limiting_shelf_life_days"]) for m in df["menu_item_id"]]

    all_origins = sorted(df["origin"].unique().tolist())
    cal_origins = set(all_origins[:cfg.calibration_origin_count])
    hold_origins = set(all_origins[cfg.holdout_origin_start_idx:])
    hold_df = df.loc[df["origin"].isin(hold_origins)].copy()

    # 1. Confidence label distribution FIRST (on held-out origins 26..50!)
    n_hold = len(hold_df)
    dist = {}
    not_useful_flags = []
    for lbl in ("high", "medium", "low"):
        cnt = int((hold_df["confidence"] == lbl).sum())
        share = round(100.0 * cnt / max(1, n_hold), 2)
        dist[lbl] = {"rows": cnt, "share_pct": share}
        if share > cfg.max_single_label_share_pct:
            not_useful_flags.append(f"{lbl} holds {share}% (> {cfg.max_single_label_share_pct}%)")
        if share < cfg.min_single_label_share_pct:
            not_useful_flags.append(f"{lbl} holds {share}% (< {cfg.min_single_label_share_pct}%)")

    # 2. Label validation overall AND per horizon (1..7) on held-out origins 26..50
    by_label = {}
    by_label_and_horizon = {}
    for lbl in ("high", "medium", "low"):
        sub = hold_df.loc[hold_df["confidence"] == lbl]
        by_label[lbl] = _metrics_for_group(sub)
        by_label_and_horizon[lbl] = {
            f"h{h}": _metrics_for_group(sub.loc[sub["horizon"] == h])
            for h in range(1, 8)
        }

    w_h, w_m, w_l = by_label["high"]["wape_pct"], by_label["medium"]["wape_pct"], by_label["low"]["wape_pct"]
    c_h, c_m, c_l = by_label["high"]["coverage_pct"], by_label["medium"]["coverage_pct"], by_label["low"]["coverage_pct"]
    wape_monotonic = (w_h is not None and w_m is not None and w_l is not None and w_h < w_m < w_l)

    # 3. Newsvendor comparison (same cost model!) across ALL 50 origins + held-out 26..50
    def _eval_subset(sub_df: pd.DataFrame, *, salvage: float = 0.0, p_mult: float = 1.0, c_mult: float = 1.0, cap: bool = True) -> dict[str, Any]:
        vecs, clipped_cnt = _compute_prep_vectors(
            sub_df, salvage_fraction=salvage, price_mult=p_mult, cost_mult=c_mult, apply_shelf_cap=cap, cfg=cfg
        )
        costs_by_pol: dict[str, dict[str, float]] = {}
        origin_tot: dict[str, pd.Series] = {}
        for pol, arr in vecs.items():
            w, l, t = _cost_totals(sub_df, arr, salvage_fraction=salvage, price_mult=p_mult, cost_mult=c_mult)
            costs_by_pol[pol] = {
                "waste_cost_inr": round(float(w.sum()), 2),
                "lost_margin_inr": round(float(l.sum()), 2),
                "total_cost_inr": round(float(t.sum()), 2),
            }
            origin_tot[pol] = pd.Series(t, index=sub_df.index).groupby(sub_df["origin"]).sum()

        cr_vs_p50_diff = (origin_tot["critical_ratio"] - origin_tot["P50"]).to_numpy(dtype=float)
        cr_vs_p80_diff = (origin_tot["critical_ratio"] - origin_tot["P80"]).to_numpy(dtype=float)
        cr_wins_vs_p50 = int((cr_vs_p50_diff < -1e-6).sum())
        cr_wins_vs_p80 = int((cr_vs_p80_diff < -1e-6).sum())

        return {
            "rows": int(len(sub_df)),
            "origins": int(sub_df["origin"].nunique()),
            "clipped_rows": clipped_cnt,
            "clipped_share_pct": round(100.0 * clipped_cnt / max(1, len(sub_df)), 2),
            "app_current_prep_rule": "P50 (identical to P50 baseline below)",
            "policies": costs_by_pol,
            "paired_cr_minus_p50_per_origin": {
                **_bootstrap_ci_mean_diff(cr_vs_p50_diff, n_resamples=cfg.bootstrap_n_resamples, seed=cfg.bootstrap_seed, ci=cfg.bootstrap_ci_level),
                "cr_wins_origins": cr_wins_vs_p50,
                "total_origins": int(len(cr_vs_p50_diff)),
            },
            "paired_cr_minus_p80_per_origin": {
                **_bootstrap_ci_mean_diff(cr_vs_p80_diff, n_resamples=cfg.bootstrap_n_resamples, seed=cfg.bootstrap_seed, ci=cfg.bootstrap_ci_level),
                "cr_wins_origins": cr_wins_vs_p80,
                "total_origins": int(len(cr_vs_p80_diff)),
            },
        }

    eval_all_50 = _eval_subset(df, salvage=cfg.default_salvage_fraction, cap=True)
    eval_all_50_nocap = _eval_subset(df, salvage=cfg.default_salvage_fraction, cap=False)
    eval_hold_25 = _eval_subset(hold_df, salvage=cfg.default_salvage_fraction, cap=True)

    # Per confidence level on held-out origins 26..50
    by_conf_newsvendor = {}
    for lbl in ("high", "medium", "low"):
        sub = hold_df.loc[hold_df["confidence"] == lbl]
        vecs, clp = _compute_prep_vectors(sub, salvage_fraction=cfg.default_salvage_fraction, apply_shelf_cap=True, cfg=cfg)
        w50, l50, t50 = _cost_totals(sub, vecs["P50"], salvage_fraction=cfg.default_salvage_fraction)
        wcr, lcr, tcr = _cost_totals(sub, vecs["critical_ratio"], salvage_fraction=cfg.default_salvage_fraction)
        by_conf_newsvendor[lbl] = {
            "rows": int(len(sub)),
            "clipped_rows": clp,
            "P50_total_inr": round(float(t50.sum()), 2),
            "CR_total_inr": round(float(tcr.sum()), 2),
            "CR_minus_P50_inr": round(float(tcr.sum() - t50.sum()), 2),
        }

    # Pre-registered secondary sensitivity grid (salvage 0/0.25/0.5; price +/-20%; cost +/-20%; cap on/off)
    sensitivity = []
    for salv in cfg.sensitivity_salvage_fractions:
        for cap in (True, False):
            ev = _eval_subset(df, salvage=salv, cap=cap)
            sensitivity.append({
                "scenario": f"salvage={salv}, shelf_cap={cap}",
                "salvage_fraction": salv,
                "price_mult": 1.0,
                "cost_mult": 1.0,
                "shelf_cap": cap,
                "P50_total_inr": ev["policies"]["P50"]["total_cost_inr"],
                "P80_total_inr": ev["policies"]["P80"]["total_cost_inr"],
                "CR_total_inr": ev["policies"]["critical_ratio"]["total_cost_inr"],
                "CR_minus_P50_inr": round(ev["policies"]["critical_ratio"]["total_cost_inr"] - ev["policies"]["P50"]["total_cost_inr"], 2),
            })
    for pm in (0.80, 1.20):
        ev = _eval_subset(df, salvage=0.0, p_mult=pm, cap=True)
        sensitivity.append({
            "scenario": f"price_mult={pm}, shelf_cap=True",
            "salvage_fraction": 0.0, "price_mult": pm, "cost_mult": 1.0, "shelf_cap": True,
            "P50_total_inr": ev["policies"]["P50"]["total_cost_inr"],
            "P80_total_inr": ev["policies"]["P80"]["total_cost_inr"],
            "CR_total_inr": ev["policies"]["critical_ratio"]["total_cost_inr"],
            "CR_minus_P50_inr": round(ev["policies"]["critical_ratio"]["total_cost_inr"] - ev["policies"]["P50"]["total_cost_inr"], 2),
        })
    for cm in (0.80, 1.20):
        ev = _eval_subset(df, salvage=0.0, c_mult=cm, cap=True)
        sensitivity.append({
            "scenario": f"cost_mult={cm}, shelf_cap=True",
            "salvage_fraction": 0.0, "price_mult": 1.0, "cost_mult": cm, "shelf_cap": True,
            "P50_total_inr": ev["policies"]["P50"]["total_cost_inr"],
            "P80_total_inr": ev["policies"]["P80"]["total_cost_inr"],
            "CR_total_inr": ev["policies"]["critical_ratio"]["total_cost_inr"],
            "CR_minus_P50_inr": round(ev["policies"]["critical_ratio"]["total_cost_inr"] - ev["policies"]["P50"]["total_cost_inr"], 2),
        })

    real_cnt = _real_qr_order_count()
    report = {
        "data_sources": {
            "synthetic_eval": cfg.eval_csv_relpath,
            "is_synthetic_continuation": True,
            "disjoint_from_2024_2025_calibration": True,
            "calibration_origins_1_to_25": f"{min(cal_origins)} .. {max(cal_origins)} ({len(cal_origins)} origins)",
            "holdout_origins_26_to_50": f"{min(hold_origins)} .. {max(hold_origins)} ({len(hold_origins)} origins)",
            "real_qr_orders": f"N/A — {real_cnt} real orders in customer_orders_v1.sqlite (never mixed with synthetic)",
        },
        "config_commit": "1b8db3c",
        "config": cfg.to_dict(),
        "confidence_validation_origins_26_to_50": {
            "label_distribution": dist,
            "labels_useful": len(not_useful_flags) == 0,
            "usefulness_warnings": not_useful_flags,
            "drift_fallback_in_evaluated_label": False,
            "drift_note": "drift_fallback excluded because historical drift cannot be reproduced per 2026 origin.",
            "wape_monotonic_high_lt_med_lt_low": wape_monotonic,
            "by_label": by_label,
            "by_label_and_horizon": by_label_and_horizon,
            "coverage_summary": {"high": c_h, "medium": c_m, "low": c_l},
        },
        "p90_undercoverage_caveat": (
            f"The 2026 P10–P90 intervals under-cover ({cfg.known_2026_p10_p90_coverage_pct:.2f}% vs 80% target), "
            "meaning actual demand exceeds P90 MORE than 10% of the time. Critical-ratio suggestions clipped at P90 "
            "will therefore still under-prep on high-margin dishes during upside spikes."
        ),
        "newsvendor_all_50_with_shelf_cap": eval_all_50,
        "newsvendor_all_50_without_shelf_cap": eval_all_50_nocap,
        "newsvendor_holdout_26_to_50_with_shelf_cap": eval_hold_25,
        "newsvendor_by_confidence_holdout": by_conf_newsvendor,
        "sensitivity_pre_registered": sensitivity,
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    out_file = config.PROJECT_ROOT / "reports" / "uncertainty" / "phase2_eval.json"
    res = run_phase2_evaluation(output_path=out_file)
    print(f"Wrote {out_file}")
    print(json.dumps({
        "label_distribution": res["confidence_validation_origins_26_to_50"]["label_distribution"],
        "labels_useful": res["confidence_validation_origins_26_to_50"]["labels_useful"],
        "wape_monotonic": res["confidence_validation_origins_26_to_50"]["wape_monotonic_high_lt_med_lt_low"],
        "by_label": res["confidence_validation_origins_26_to_50"]["by_label"],
        "all_50_policies": res["newsvendor_all_50_with_shelf_cap"]["policies"],
        "all_50_clipped_pct": res["newsvendor_all_50_with_shelf_cap"]["clipped_share_pct"],
        "cr_minus_p50_ci": res["newsvendor_all_50_with_shelf_cap"]["paired_cr_minus_p50_per_origin"],
        "cr_minus_p80_ci": res["newsvendor_all_50_with_shelf_cap"]["paired_cr_minus_p80_per_origin"],
    }, indent=2))
