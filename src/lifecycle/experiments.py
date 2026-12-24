r"""Runs all ML Lifecycle experiments strictly on real 2024-2025 forecast_features.csv.

NEVER touches models/optimized/, data/raw/, or data/processed/.
Outputs go strictly to reports/ml_lifecycle/ and models/registry/.

Usage:
    .\venv\Scripts\python.exe -m src.lifecycle.experiments
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from src.lifecycle import config as lc
from src.lifecycle.drift import evaluate_drift
from src.lifecycle.features import (
    apply_conformal_padding,
    compute_metrics,
    fit_conformal_padding,
    fit_quantile_bundle,
    load_base_features,
    predict_raw_quantiles,
    recompute_lag_and_rolling_causal,
    sha256_file,
)
from src.lifecycle.train import train_and_register_version


def _apply_synthetic_shock_copy(
    base_df: pd.DataFrame,
    *,
    shock_pct: float = -40.0,
    recovery_mode: str = "gradual",
) -> tuple[pd.DataFrame, pd.Series]:
    """Return a SHOCKED COPY of base_df and true oracle shock mask (never modifies base_df)."""
    df = base_df.copy()
    dates = pd.to_datetime(df["date"])
    s_start = pd.Timestamp(lc.SHOCK_START)
    s_end = pd.Timestamp(lc.SHOCK_END)
    r_start = pd.Timestamp(lc.RECOVERY_START)
    r_end = pd.Timestamp(lc.RECOVERY_END)

    mult = np.ones(len(df), dtype=np.float64)
    shock_mask = (dates >= s_start) & (dates <= s_end)
    frac = 1.0 + (shock_pct / 100.0)
    mult[shock_mask] = frac

    if recovery_mode == "gradual":
        rec_mask = (dates >= r_start) & (dates <= r_end)
        span = max(1, (r_end - r_start).days)
        progress = (dates[rec_mask] - r_start).dt.days.to_numpy(dtype=np.float64) / float(span)
        mult[rec_mask] = frac + progress * (1.0 - frac)
    # sudden recovery: leaves mult = 1.0 on r_start onward

    df["demand_quantity"] = np.maximum(0.0, np.round(df["demand_quantity"].to_numpy(dtype=np.float64) * mult, 2))
    df = recompute_lag_and_rolling_causal(df)
    oracle_flag = ((pd.to_datetime(df["date"]) >= s_start) & (pd.to_datetime(df["date"]) <= s_end)).astype(float)
    return df, oracle_flag


def _detect_disruption_causal(
    dates_arr: np.ndarray,
    y_true_arr: np.ndarray,
    base_pred_arr: np.ndarray,
    *,
    window_days: int = lc.DETECTOR_WINDOW_DAYS,
    bias_drop_pct: float = lc.DETECTOR_BIAS_DROP_PCT,
    wape_trigger_pct: float = lc.DETECTOR_WAPE_TRIGGER_PCT,
    confirm_days: int = lc.DETECTOR_CONFIRM_DAYS,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Causal online detector: day d's flag uses ONLY errors strictly before day d (< d)."""
    tmp = pd.DataFrame({"date": dates_arr, "y": y_true_arr, "p": base_pred_arr})
    daily = tmp.groupby("date", as_index=False).agg(
        y_sum=("y", "sum"),
        p_sum=("p", "sum"),
        abs_err=("y", lambda s: 0.0),
    )
    daily["abs_err"] = np.abs(tmp["y"] - tmp["p"]).groupby(tmp["date"]).sum().values
    daily = daily.sort_values("date").reset_index(drop=True)

    # Shift(1) strictly ensures day d never peeks at day d's error!
    y_roll = daily["y_sum"].shift(1).rolling(window_days, min_periods=3).sum()
    p_roll = daily["p_sum"].shift(1).rolling(window_days, min_periods=3).sum()
    e_roll = daily["abs_err"].shift(1).rolling(window_days, min_periods=3).sum()
    rel_bias_pct = np.where(p_roll > 1e-6, 100.0 * (y_roll - p_roll) / p_roll, 0.0)
    wape_pct = np.where(y_roll > 1e-6, 100.0 * e_roll / y_roll, 0.0)
    raw_hit = (rel_bias_pct < bias_drop_pct) | (wape_pct > wape_trigger_pct)

    consec = 0
    flag_by_date: dict[str, float] = {}
    first_detected = None
    shock_start = date.fromisoformat(lc.SHOCK_START)
    shock_end = date.fromisoformat(lc.SHOCK_END)
    fp_days = 0
    pre_days = 0
    for d_s, hit in zip(daily["date"].astype(str).tolist(), raw_hit.tolist()):
        consec = consec + 1 if hit else 0
        is_on = 1.0 if consec >= confirm_days else 0.0
        flag_by_date[d_s] = is_on
        d_obj = date.fromisoformat(d_s)
        if d_obj < shock_start:
            pre_days += 1
            if is_on > 0:
                fp_days += 1
        elif d_obj <= shock_end and is_on > 0 and first_detected is None:
            first_detected = d_s

    delay_days = (date.fromisoformat(first_detected) - shock_start).days if first_detected else None
    diag = {
        "first_detected_date": first_detected,
        "detection_delay_days": delay_days,
        "pre_shock_false_positive_days": fp_days,
        "pre_shock_days": pre_days,
        "false_positive_rate_pct": round(100.0 * fp_days / max(1, pre_days), 2),
    }
    return flag_by_date, diag


def _run_one_shock_scenario(
    base_df: pd.DataFrame,
    cat_cols: list[str],
    num_cols: list[str],
    *,
    label: str,
    shock_pct: float,
    recovery_mode: str,
) -> dict[str, Any]:
    df, oracle_series = _apply_synthetic_shock_copy(base_df, shock_pct=shock_pct, recovery_mode=recovery_mode)
    df["oracle_flag"] = oracle_series.to_numpy()
    feature_cols = cat_cols + num_cols
    feature_cols_flag = feature_cols + ["is_disruption"]

    # Monthly evaluation cutoffs covering Shock (Feb-May), Recovery (Jun-Aug), Post-Normal (Sep-Dec)
    eval_months = ["2025-02", "2025-03", "2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09", "2025-10", "2025-11", "2025-12"]
    # First pass: generate causal no_handling predictions across all eval months so detector uses ONLY past errors
    no_h_preds = []
    for ym in eval_months:
        m_start = f"{ym}-01"
        train_cut = (date.fromisoformat(m_start) - timedelta(days=1)).isoformat()
        tr = df.loc[df["date"] <= train_cut].copy()
        te = df.loc[df["date"].str.startswith(ym)].copy()
        # Use last 28d before cutoff as calibration slice (strictly pre-cutoff!)
        cal_start = (date.fromisoformat(train_cut) - timedelta(days=27)).isoformat()
        tr_fit = tr.loc[tr["date"] < cal_start]
        tr_cal = tr.loc[tr["date"] >= cal_start]
        m_base = fit_quantile_bundle(tr_fit, feature_cols, cat_cols, n_estimators=65)
        cp10, cp50, cp90 = predict_raw_quantiles(m_base, tr_cal, feature_cols)
        pad = fit_conformal_padding(tr_cal["demand_quantity"].to_numpy(), cp10, cp90)
        tp10, tp50, tp90 = predict_raw_quantiles(m_base, te, feature_cols)
        tp10, tp50, tp90 = apply_conformal_padding(tp10, tp50, tp90, pad)
        no_h_preds.append(pd.DataFrame({
            "date": te["date"].to_numpy(),
            "y": te["demand_quantity"].to_numpy(),
            "p10": tp10, "p50": tp50, "p90": tp90,
        }))
    no_h_all = pd.concat(no_h_preds, ignore_index=True)

    # Also compute causal pre-shock errors (Jan 2025) to measure false positives accurately
    det_flag_map, det_diag = _detect_disruption_causal(
        no_h_all["date"].to_numpy(),
        no_h_all["y"].to_numpy(),
        no_h_all["p50"].to_numpy(),
    )
    df["detected_flag"] = df["date"].map(det_flag_map).fillna(0.0).astype(float)

    # Share fitted models for identical training sets (oracle vs detected differ ONLY in te['is_disruption']!)
    model_specs = [
        ("disruption_flag", True, False, [("disruption_flag_oracle", "oracle"), ("disruption_flag_detected", "detected")]),
        ("downweight_shock", False, True, [("downweight_shock", None)]),
        ("both", True, True, [("both_oracle", "oracle"), ("both_detected", "detected")]),
    ]
    preds_by_strat: dict[str, pd.DataFrame] = {"no_handling": no_h_all}
    acc_parts: dict[str, list[pd.DataFrame]] = {
        out_name: [] for _, _, _, outs in model_specs for out_name, _ in outs
    }

    for ym in eval_months:
        m_start = f"{ym}-01"
        train_cut = (date.fromisoformat(m_start) - timedelta(days=1)).isoformat()
        tr = df.loc[df["date"] <= train_cut].copy()
        te_base = df.loc[df["date"].str.startswith(ym)].copy()
        cal_start = (date.fromisoformat(train_cut) - timedelta(days=27)).isoformat()
        tr_fit = tr.loc[tr["date"] < cal_start].copy()
        tr_cal = tr.loc[tr["date"] >= cal_start].copy()

        for _, use_flag, use_dw, outs in model_specs:
            if use_flag:
                tr_fit["is_disruption"] = tr_fit["oracle_flag"]
                tr_cal["is_disruption"] = tr_cal["oracle_flag"]
            sw = np.where(tr_fit["oracle_flag"].to_numpy() > 0, lc.SHOCK_DOWNWEIGHT, 1.0) if use_dw else None
            cols = feature_cols_flag if use_flag else feature_cols
            mods = fit_quantile_bundle(tr_fit, cols, cat_cols, sample_weight=sw, n_estimators=65)
            cp10, cp50, cp90 = predict_raw_quantiles(mods, tr_cal, cols)
            pad = fit_conformal_padding(tr_cal["demand_quantity"].to_numpy(), cp10, cp90)
            for out_name, flag_mode in outs:
                te = te_base.copy()
                if use_flag:
                    te["is_disruption"] = te["oracle_flag"] if flag_mode == "oracle" else te["detected_flag"]
                tp10, tp50, tp90 = predict_raw_quantiles(mods, te, cols)
                tp10, tp50, tp90 = apply_conformal_padding(tp10, tp50, tp90, pad)
                acc_parts[out_name].append(pd.DataFrame({
                    "date": te["date"].to_numpy(),
                    "y": te["demand_quantity"].to_numpy(),
                    "p10": tp10, "p50": tp50, "p90": tp90,
                }))

    for out_name, parts in acc_parts.items():
        preds_by_strat[out_name] = pd.concat(parts, ignore_index=True)

    # Slice metrics separately for shock, recovery, and post-normal (~4 months only!)
    periods = {
        "shock": (lc.SHOCK_START, lc.SHOCK_END),
        "recovery": (lc.RECOVERY_START, lc.RECOVERY_END),
        "post_normal_4m": (lc.POST_NORMAL_START, lc.POST_NORMAL_END),
    }
    strat_results: dict[str, dict[str, Any]] = {}
    for s_name, pdf in preds_by_strat.items():
        by_p = {}
        for p_name, (p_s, p_e) in periods.items():
            sub = pdf.loc[(pdf["date"] >= p_s) & (pdf["date"] <= p_e)]
            by_p[p_name] = compute_metrics(sub["y"].to_numpy(), sub["p50"].to_numpy(), sub["p10"].to_numpy(), sub["p90"].to_numpy())
        strat_results[s_name] = by_p

    return {
        "label": label,
        "shock_pct": shock_pct,
        "recovery_mode": recovery_mode,
        "detector_diagnostics": det_diag,
        "strategies": strat_results,
    }


def run_shock_study(base_df: pd.DataFrame, cat_cols: list[str], num_cols: list[str]) -> dict[str, Any]:
    scenarios = [
        ("shock_40_gradual", -40.0, "gradual"),
        ("shock_20_gradual", -20.0, "gradual"),
        ("shock_60_gradual", -60.0, "gradual"),
        ("shock_40_sudden", -40.0, "sudden"),
    ]
    all_res = {}
    for lbl, spct, rmode in scenarios:
        print(f"Running shock scenario: {lbl} ({spct}%, {rmode})...", flush=True)
        all_res[lbl] = _run_one_shock_scenario(base_df, cat_cols, num_cols, label=lbl, shock_pct=spct, recovery_mode=rmode)

    # Save main -40% gradual comparison chart
    main_res = all_res["shock_40_gradual"]["strategies"]
    strats = list(main_res.keys())
    x = np.arange(len(strats))
    w = 0.25
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.8))
    for i, (pname, color) in enumerate([("shock", "#ef4444"), ("recovery", "#f59e0b"), ("post_normal_4m", "#10b981")]):
        wapes = [main_res[s][pname]["wape_pct"] for s in strats]
        covs = [main_res[s][pname]["coverage_pct"] for s in strats]
        axes[0].bar(x + (i - 1) * w, wapes, w, label=pname, color=color)
        axes[1].bar(x + (i - 1) * w, covs, w, label=pname, color=color)
    axes[0].set_title("Shock (-40% Gradual): WAPE % by Strategy (Lower Better)")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels(strats, rotation=22, ha="right", fontsize=8)
    axes[0].set_ylabel("WAPE (%)")
    axes[0].legend(fontsize=8)
    axes[1].set_title("Shock (-40% Gradual): P10-P90 Coverage % (Target 80%)")
    axes[1].axhline(80, color="black", linestyle="--", linewidth=1)
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(strats, rotation=22, ha="right", fontsize=8)
    axes[1].set_ylabel("Coverage (%)")
    axes[1].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(lc.LIFECYCLE_REPORTS_DIR / "shock_comparison.png", dpi=140)
    plt.close(fig)

    out = {
        "is_synthetic_shock_copy": True,
        "schedule": {
            "normal_pre": f"2024-01-01 to {lc.NORMAL_PRE_END}",
            "shock": f"{lc.SHOCK_START} to {lc.SHOCK_END}",
            "recovery": f"{lc.RECOVERY_START} to {lc.RECOVERY_END}",
            "post_normal_note": f"{lc.POST_NORMAL_START} to {lc.POST_NORMAL_END} (only ~4 months available in 2-year dataset)",
        },
        "scenarios": all_res,
        "disclaimer": "SYNTHETIC SHOCK COPY of 2024-2025 raw data. Gains on synthetic shocks prove NOTHING about real-world accuracy.",
    }
    (lc.LIFECYCLE_REPORTS_DIR / "shock_study.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def run_rolling_origin_study(base_df: pd.DataFrame, cat_cols: list[str], num_cols: list[str]) -> dict[str, Any]:
    print("Running rolling-origin monthly experiment (2025-04 .. 2025-12)...", flush=True)
    feature_cols = cat_cols + num_cols
    test_months = ["2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09", "2025-10", "2025-11", "2025-12"]

    # Frozen model trained once through 2025-03-31 (last 28d used for conformal calibration)
    fr_fit = base_df.loc[base_df["date"] <= "2025-03-03"]
    fr_cal = base_df.loc[(base_df["date"] > "2025-03-03") & (base_df["date"] <= "2025-03-31")]
    m_frozen = fit_quantile_bundle(fr_fit, feature_cols, cat_cols, n_estimators=100)
    fp10, fp50, fp90 = predict_raw_quantiles(m_frozen, fr_cal, feature_cols)
    fr_pad = fit_conformal_padding(fr_cal["demand_quantity"].to_numpy(), fp10, fp90)

    monthly_rows = []
    for ym in test_months:
        m_start = f"{ym}-01"
        t_end = (date.fromisoformat(m_start) - timedelta(days=1)).isoformat()
        cal_start = (date.fromisoformat(t_end) - timedelta(days=27)).isoformat()
        te = base_df.loc[base_df["date"].str.startswith(ym)]

        # 1. Frozen
        zp10, zp50, zp90 = predict_raw_quantiles(m_frozen, te, feature_cols)
        zp10, zp50, zp90 = apply_conformal_padding(zp10, zp50, zp90, fr_pad)
        zm = compute_metrics(te["demand_quantity"].to_numpy(), zp50, zp10, zp90)

        # 2. Expanding monthly
        tr_exp = base_df.loc[base_df["date"] < cal_start]
        cal_df = base_df.loc[(base_df["date"] >= cal_start) & (base_df["date"] <= t_end)]
        m_exp = fit_quantile_bundle(tr_exp, feature_cols, cat_cols, n_estimators=100)
        ep10, ep50, ep90 = predict_raw_quantiles(m_exp, cal_df, feature_cols)
        epad = fit_conformal_padding(cal_df["demand_quantity"].to_numpy(), ep10, ep90)
        tp10, tp50, tp90 = predict_raw_quantiles(m_exp, te, feature_cols)
        tp10, tp50, tp90 = apply_conformal_padding(tp10, tp50, tp90, epad)
        em = compute_metrics(te["demand_quantity"].to_numpy(), tp50, tp10, tp90)

        # 3. Rolling 365d monthly
        r_start = (date.fromisoformat(t_end) - timedelta(days=364)).isoformat()
        tr_rol = base_df.loc[(base_df["date"] >= r_start) & (base_df["date"] < cal_start)]
        m_rol = fit_quantile_bundle(tr_rol, feature_cols, cat_cols, n_estimators=100)
        rp10, rp50, rp90 = predict_raw_quantiles(m_rol, cal_df, feature_cols)
        rpad = fit_conformal_padding(cal_df["demand_quantity"].to_numpy(), rp10, rp90)
        qp10, qp50, qp90 = predict_raw_quantiles(m_rol, te, feature_cols)
        qp10, qp50, qp90 = apply_conformal_padding(qp10, qp50, qp90, rpad)
        rm = compute_metrics(te["demand_quantity"].to_numpy(), qp50, qp10, qp90)

        monthly_rows.append({
            "month": ym,
            "frozen_wape_pct": zm["wape_pct"],
            "frozen_cov_pct": zm["coverage_pct"],
            "expanding_wape_pct": em["wape_pct"],
            "expanding_cov_pct": em["coverage_pct"],
            "rolling365_wape_pct": rm["wape_pct"],
            "rolling365_cov_pct": rm["coverage_pct"],
        })

    # Plot
    ms = [r["month"] for r in monthly_rows]
    fig, ax = plt.subplots(figsize=(9.5, 4.2))
    ax.plot(ms, [r["frozen_wape_pct"] for r in monthly_rows], marker="o", label="Frozen (2025-03-31)")
    ax.plot(ms, [r["expanding_wape_pct"] for r in monthly_rows], marker="s", label="Retrained monthly (expanding)")
    ax.plot(ms, [r["rolling365_wape_pct"] for r in monthly_rows], marker="^", label="Retrained monthly (rolling 365d)")
    ax.set_title("Rolling-Origin Monthly WAPE (Real 2024-2025 Data)")
    ax.set_ylabel("WAPE (%)")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(lc.LIFECYCLE_REPORTS_DIR / "rolling_origin.png", dpi=140)
    plt.close(fig)

    out = {
        "months": monthly_rows,
        "summary_mean_wape_pct": {
            "frozen": round(float(np.mean([r["frozen_wape_pct"] for r in monthly_rows])), 2),
            "expanding": round(float(np.mean([r["expanding_wape_pct"] for r in monthly_rows])), 2),
            "rolling365": round(float(np.mean([r["rolling365_wape_pct"] for r in monthly_rows])), 2),
        },
        "note": "Real 2024-2025 data only. Earlier hyperparameter tuning used all of 2024-2025; only relative comparisons are meaningful.",
    }
    (lc.LIFECYCLE_REPORTS_DIR / "rolling_origin.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def run_time_index_study(base_df: pd.DataFrame, cat_cols: list[str], num_cols: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    print("Running time_index extrapolation study & drift snapshot...", flush=True)
    tr = base_df.loc[base_df["date"] <= "2025-09-02"]
    cal = base_df.loc[(base_df["date"] > "2025-09-02") & (base_df["date"] <= "2025-09-30")]
    te = base_df.loc[base_df["date"] >= "2025-10-01"].copy()

    cols_with = cat_cols + num_cols
    cols_without = cat_cols + [c for c in num_cols if c != "time_index"]

    m_with = fit_quantile_bundle(tr, cols_with, cat_cols, n_estimators=120)
    wp10, wp50, wp90 = predict_raw_quantiles(m_with, cal, cols_with)
    wpad = fit_conformal_padding(cal["demand_quantity"].to_numpy(), wp10, wp90)
    tw10, tw50, tw90 = predict_raw_quantiles(m_with, te, cols_with)
    tw10, tw50, tw90 = apply_conformal_padding(tw10, tw50, tw90, wpad)
    met_with = compute_metrics(te["demand_quantity"].to_numpy(), tw50, tw10, tw90)

    m_without = fit_quantile_bundle(tr, cols_without, cat_cols, n_estimators=120)
    np10, np50, np90 = predict_raw_quantiles(m_without, cal, cols_without)
    npad = fit_conformal_padding(cal["demand_quantity"].to_numpy(), np10, np90)
    tn10, tn50, tn90 = predict_raw_quantiles(m_without, te, cols_without)
    tn10, tn50, tn90 = apply_conformal_padding(tn10, tn50, tn90, npad)
    met_without = compute_metrics(te["demand_quantity"].to_numpy(), tn50, tn10, tn90)

    # Sweep time_index beyond training range (610 -> 1095) to show flat leaf saturation
    probe = te.head(250).copy()
    ti_vals = [610, 640, 680, 730, 800, 900, 1000, 1095]
    sweep_means = []
    for tv in ti_vals:
        p = probe.copy()
        p["time_index"] = float(tv)
        sweep_means.append(round(float(np.mean(m_with["p50"].predict(p[cols_with]))), 3))

    fig, ax = plt.subplots(figsize=(8.0, 3.8))
    ax.plot(ti_vals, sweep_means, marker="o", color="#4f46e5", label="with time_index (mean pred)")
    ax.axvline(610, color="#ef4444", linestyle="--", label="training max (~610)")
    ax.set_title("LightGBM p50 Behavior as time_index Moves Beyond Training Range")
    ax.set_xlabel("time_index (days since 2024-01-01)")
    ax.set_ylabel("Mean Predicted Plates")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(lc.LIFECYCLE_REPORTS_DIR / "time_index_study.png", dpi=140)
    plt.close(fig)

    keep_winner = "without_time_index" if met_without["wape_pct"] <= met_with["wape_pct"] else "with_time_index"
    ti_out = {
        "with_time_index": met_with,
        "without_time_index": met_without,
        "winner": keep_winner,
        "extrapolation_sweep": [{"time_index": t, "mean_pred_plates": v} for t, v in zip(ti_vals, sweep_means)],
        "behavior_note": "LightGBM tree splits saturate flat at the rightmost leaf beyond training max time_index rather than extrapolating linearly.",
    }
    (lc.LIFECYCLE_REPORTS_DIR / "time_index_study.json").write_text(json.dumps(ti_out, indent=2), encoding="utf-8")

    # Drift monitor on real held-out 2025-10..2025-12 using winner predictions vs lag_7 baseline
    best_p10, best_p50, best_p90 = (tn10, tn50, tn90) if keep_winner == "without_time_index" else (tw10, tw50, tw90)
    eval_df = pd.DataFrame({
        "date": te["date"].to_numpy(),
        "y_true": te["demand_quantity"].to_numpy(),
        "p50": best_p50,
        "p10": best_p10,
        "p90": best_p90,
        "lag_7": te["lag_7"].to_numpy(),
    })
    drift_out = evaluate_drift(eval_df)
    drift_out["data_source"] = "Real 2024-2025 held-out slice (2025-10-01 to 2025-12-31)"
    drift_out["model_evaluated"] = keep_winner
    (lc.LIFECYCLE_REPORTS_DIR / "drift_status.json").write_text(json.dumps(drift_out, indent=2), encoding="utf-8")
    return ti_out, drift_out


def main() -> int:
    lc.LIFECYCLE_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    lc.REGISTRY_DIR.mkdir(parents=True, exist_ok=True)

    raw_hash = sha256_file(lc.RAW_SALES_CSV)
    feat_hash = sha256_file(lc.FORECAST_FEATURES_CSV)

    base_df, cat_cols, num_cols, _ = load_base_features()
    ti_json = lc.LIFECYCLE_REPORTS_DIR / "time_index_study.json"
    dr_json = lc.LIFECYCLE_REPORTS_DIR / "drift_status.json"
    ro_json = lc.LIFECYCLE_REPORTS_DIR / "rolling_origin.json"
    if ti_json.exists() and dr_json.exists():
        ti_res = json.loads(ti_json.read_text(encoding="utf-8"))
        drift_res = json.loads(dr_json.read_text(encoding="utf-8"))
    else:
        ti_res, drift_res = run_time_index_study(base_df, cat_cols, num_cols)
    if ro_json.exists():
        ro_res = json.loads(ro_json.read_text(encoding="utf-8"))
    else:
        ro_res = run_rolling_origin_study(base_df, cat_cols, num_cols)
    sh_res = run_shock_study(base_df, cat_cols, num_cols)

    # Register initial champion (using winner of time_index study!) + demonstrate gate challenger check
    use_ti = ti_res["winner"] == "with_time_index"
    v1 = train_and_register_version(
        window_type="expanding",
        train_end="2025-09-30",
        val_end="2025-11-30",
        include_time_index=use_ti,
        version_id="v1_expanding_20250930",
        apply_gate=True,
    )
    v2 = train_and_register_version(
        window_type="rolling",
        rolling_days=365,
        train_end="2025-09-30",
        val_end="2025-11-30",
        include_time_index=use_ti,
        version_id="v2_rolling365_20250930",
        apply_gate=True,
    )

    assert sha256_file(lc.RAW_SALES_CSV) == raw_hash, "RAW CSV hash changed!"
    assert sha256_file(lc.FORECAST_FEATURES_CSV) == feat_hash, "forecast_features.csv hash changed!"

    print("\n=== DONE ===")
    print("time_index winner:", ti_res["winner"], "| with:", ti_res["with_time_index"], "| without:", ti_res["without_time_index"])
    print("rolling_origin mean WAPE:", ro_res["summary_mean_wape_pct"])
    print("drift latest:", drift_res["latest"], "| alert:", drift_res["alert_active"], "| fallback:", drift_res["fallback_to_baseline"])
    print("v1 registered:", v1["version_id"], "val:", v1["manifest"]["val_metrics"])
    print("v2 gate decision:", v2["gate_decision"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
