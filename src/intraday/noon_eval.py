r"""Phase 1b pre-registered evaluation: 16 (start_mode, shrinkage_k) candidates across Seeds A, B, C.

Reads ALL thresholds, seeds, shock mixes, stock multipliers, and the decision rule strictly
from ``src/intraday/noon_preregister_config.py`` (committed alone at ``5e1db46`` BEFORE running).

Usage:
    .\venv\Scripts\python.exe -m src.intraday.noon_eval
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from src import config
from src.intraday.config import DEFAULT_CONFIG, default_assumed_curve
from src.intraday.evaluate_detector import _measure_day_error_params, _sample_overdispersed_poisson
from src.intraday.hourly import compute_cumulative_band
from src.intraday.noon_preregister_config import (
    BASE_CORRECTION_MAX,
    BASE_CORRECTION_MIN,
    BASE_MIN_EXPECTED_FOR_PCT_CHECK,
    BASE_OUTLIER_PCT_THRESHOLD,
    BASE_OVERDISPERSION_PHI,
    BOOTSTRAP_CI_LEVEL,
    BOOTSTRAP_N_RESAMPLES,
    BOOTSTRAP_SEED,
    CANDIDATE_GRID,
    DECISION_RULE_MIN_WAPE_GAIN_PP,
    DEFAULT_NO_WINNER_DISPLAY,
    HARD_ALERT_CONSECUTIVE_HOURS,
    HARD_ALERT_RULE_ID,
    N_NORMAL_DAYS,
    N_SCENARIO_DAYS,
    NOON_SNAPSHOT_LAST_COMPLETED_HOUR,
    OPENING_STOCK_MULTIPLIERS,
    PERSISTENT_SHOCK_MULTIPLIERS,
    PRIMARY_EVAL_CHECKPOINT_HOUR,
    SAME_DAY_UNMODELLED_NOTE,
    SECONDARY_EVAL_CHECKPOINT_HOUR,
    SEED_A_CALIBRATE,
    SEED_B_HOLDOUT,
    SEED_C_NEW_HOLDOUT,
    SHOCK_MIXES,
    SOFT_VIEW_DEFAULT_SHRINKAGE_K,
    TRANSIENT_RAIN_MULTIPLIER,
    TRANSIENT_RUSH_MULTIPLIER,
    TRANSIENT_SHOCK_HOURS,
    NoonCandidate,
)


def _shrunk_mult(elapsed_share: float, raw_ratio: float, k: float) -> float:
    unclipped = (elapsed_share * raw_ratio + k * 1.0) / (elapsed_share + k)
    return max(BASE_CORRECTION_MIN, min(BASE_CORRECTION_MAX, unclipped))


def _project_runout_hour(
    *,
    cum_actual: float,
    opening_stock: float,
    rem_hours: list[int],
    rem_proj_total: float,
    curve: dict[int, float],
    rem_share_total: float,
) -> int | None:
    """Return first remaining service hour when cumulative projected total exceeds opening_stock."""
    if cum_actual > opening_stock:
        return rem_hours[0] if rem_hours else None
    if rem_share_total <= 0 or rem_proj_total <= 0:
        return None
    running = cum_actual
    for h in rem_hours:
        running += rem_proj_total * (float(curve[h]) / rem_share_total)
        if running > opening_stock:
            return h
    return None


def _true_runout_hour(hour_units: dict[int, float], hours: list[int], opening_stock: float) -> int | None:
    running = 0.0
    for h in hours:
        running += float(hour_units[h])
        if running > opening_stock:
            return h
    return None


def _generate_seed_pools(
    *,
    seed: int,
    day_p50: float,
    rel_day_sd: float,
    curve: dict[int, float],
    hours: list[int],
) -> dict[str, list[dict[int, float]]]:
    rng = np.random.default_rng(int(seed))

    def _draw_normal() -> dict[int, float]:
        td = max(0.0, day_p50 * (1.0 + float(rng.normal(0.0, rel_day_sd))))
        return {h: _sample_overdispersed_poisson(rng, td * float(curve[h]), BASE_OVERDISPERSION_PHI) for h in hours}

    normal = [_draw_normal() for _ in range(N_NORMAL_DAYS)]

    persistent: list[dict[int, float]] = []
    for mult in PERSISTENT_SHOCK_MULTIPLIERS:
        td = max(0.0, day_p50 * mult)
        for _ in range(N_SCENARIO_DAYS):
            persistent.append({
                h: _sample_overdispersed_poisson(rng, td * float(curve[h]), BASE_OVERDISPERSION_PHI)
                for h in hours
            })

    shock_set = set(TRANSIENT_SHOCK_HOURS)
    transient: list[dict[int, float]] = []
    for s_mult in (TRANSIENT_RUSH_MULTIPLIER, TRANSIENT_RAIN_MULTIPLIER):
        for _ in range(N_SCENARIO_DAYS):
            transient.append({
                h: _sample_overdispersed_poisson(
                    rng,
                    day_p50 * (s_mult if h in shock_set else 1.0) * float(curve[h]),
                    BASE_OVERDISPERSION_PHI,
                )
                for h in hours
            })

    return {"normal": normal, "persistent": persistent, "transient": transient}


def _hard_alert_trajectory(
    *,
    day_p50: float,
    day_p10: float,
    day_p90: float,
    hour_units: dict[int, float],
    curve: dict[int, float],
    hours: list[int],
) -> tuple[int | None, dict[int, float]]:
    """Run frozen 6h OR hard detector across completed hours. Return (alert_completed_hour, cum_actual_by_h)."""
    cum_share = 0.0
    cum_actual = 0.0
    consec_above = 0
    consec_below = 0
    alert_h: int | None = None
    cum_by_h: dict[int, float] = {}
    for h in hours:
        cum_share = min(1.0, cum_share + float(curve[h]))
        cum_actual += float(hour_units[h])
        cum_by_h[h] = cum_actual
        cum_exp, cum_low, cum_high = compute_cumulative_band(
            day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, share=cum_share, cfg=DEFAULT_CONFIG
        )
        pct_ok = cum_exp >= BASE_MIN_EXPECTED_FOR_PCT_CHECK
        above = (cum_actual > cum_high) or (pct_ok and (cum_actual - cum_exp) / cum_exp > BASE_OUTLIER_PCT_THRESHOLD)
        below = (cum_actual < cum_low) or (pct_ok and (cum_exp - cum_actual) / cum_exp > BASE_OUTLIER_PCT_THRESHOLD)
        if above:
            consec_above += 1
            consec_below = 0
        elif below:
            consec_below += 1
            consec_above = 0
        else:
            consec_above = 0
            consec_below = 0
        if alert_h is None and max(consec_above, consec_below) >= HARD_ALERT_CONSECUTIVE_HOURS:
            alert_h = h
    return alert_h, cum_by_h


def _precompute_pool_trajectories(
    *,
    days: list[dict[int, float]],
    day_p50: float,
    day_p10: float,
    day_p90: float,
    curve: dict[int, float],
    hours: list[int],
) -> dict[str, Any]:
    """Precompute cumulative actuals, true run-out hours, and hard-alert hours once per seed pool."""
    n = len(days)
    nh = len(hours)
    cum_share = np.cumsum([float(curve[h]) for h in hours])
    cum_share = np.minimum(1.0, cum_share)
    cum_exp = day_p50 * cum_share
    morn_rem = np.maximum(0.0, day_p50 - cum_exp)

    cum_actual_mat = np.zeros((n, nh), dtype=float)
    actual_rem_mat = np.zeros((n, nh), dtype=float)
    raw_ratio_mat = np.ones((n, nh), dtype=float)
    hard_alert_h = np.full(n, -1, dtype=int)

    for i, hu in enumerate(days):
        ah, cum_by_h = _hard_alert_trajectory(
            day_p50=day_p50, day_p10=day_p10, day_p90=day_p90,
            hour_units=hu, curve=curve, hours=hours,
        )
        hard_alert_h[i] = ah if ah is not None else -1
        total_day = cum_by_h[hours[-1]]
        for j, h in enumerate(hours):
            ca = cum_by_h[h]
            cum_actual_mat[i, j] = ca
            actual_rem_mat[i, j] = max(0.0, total_day - ca)
            raw_ratio_mat[i, j] = (ca / cum_exp[j]) if cum_exp[j] > 0 else 1.0

    # Precompute true run-out hour index & hard-alert shortage-warning hour index for each stock level
    hard_warn_idx_by_stock: dict[float, np.ndarray] = {}
    true_ro_hour_by_stock: dict[float, np.ndarray] = {}
    for sm in OPENING_STOCK_MULTIPLIERS:
        stock = sm * day_p50
        tro = np.full(n, -1, dtype=int)
        hw = np.full(n, -1, dtype=int)
        for i in range(n):
            exceed = np.where(cum_actual_mat[i] > stock)[0]
            if exceed.size > 0:
                tro[i] = hours[int(exceed[0])]
            ah = int(hard_alert_h[i])
            if ah >= 0:
                j0 = hours.index(ah)
                # Once hard alert fires, it uses default k=0.30 to check projected run-out
                for j in range(j0, nh):
                    mult = _shrunk_mult(float(cum_share[j]), float(raw_ratio_mat[i, j]), SOFT_VIEW_DEFAULT_SHRINKAGE_K)
                    if cum_actual_mat[i, j] + morn_rem[j] * mult > stock:
                        hw[i] = hours[j]
                        break
        true_ro_hour_by_stock[sm] = tro
        hard_warn_idx_by_stock[sm] = hw

    return {
        "n": n,
        "hours": hours,
        "cum_share": cum_share,
        "cum_exp": cum_exp,
        "morn_rem": morn_rem,
        "cum_actual_mat": cum_actual_mat,
        "actual_rem_mat": actual_rem_mat,
        "raw_ratio_mat": raw_ratio_mat,
        "hard_alert_h": hard_alert_h,
        "true_ro_hour_by_stock": true_ro_hour_by_stock,
        "hard_warn_hour_by_stock": hard_warn_idx_by_stock,
    }


def _candidate_checkpoint_arrays(
    *,
    cand: NoonCandidate,
    traj: dict[str, Any],
    cp_hour: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (actual_rem, morn_abs_err, corr_abs_err) vectors of length n at checkpoint hour."""
    hours: list[int] = traj["hours"]
    j = hours.index(cp_hour)
    a_rem = traj["actual_rem_mat"][:, j]
    m_rem = float(traj["morn_rem"][j])
    cs = float(traj["cum_share"][j])
    rr = traj["raw_ratio_mat"][:, j]
    k = cand.shrinkage_k

    mult = np.clip((cs * rr + k * 1.0) / (cs + k), BASE_CORRECTION_MIN, BASE_CORRECTION_MAX)
    if cand.start_mode == "hard_alert_only":
        ah = traj["hard_alert_h"]
        active = (ah >= 0) & (ah <= cp_hour)
        mult = np.where(active, mult, 1.0)
    else:
        completed_at_cp = j + 1
        if completed_at_cp < int(cand.start_mode):
            mult = np.ones_like(mult)

    c_rem = m_rem * mult
    m_err = np.abs(a_rem - m_rem)
    c_err = np.abs(a_rem - c_rem)
    return a_rem, m_err, c_err


def _wape_summary_with_bootstrap(
    *,
    a_rem: np.ndarray,
    m_err: np.ndarray,
    c_err: np.ndarray,
    rng: np.random.Generator,
) -> dict[str, Any]:
    n = len(a_rem)
    den = float(np.sum(a_rem))
    m_mae = float(np.mean(m_err))
    c_mae = float(np.mean(c_err))
    m_wape = 100.0 * float(np.sum(m_err)) / den if den > 0 else 0.0
    c_wape = 100.0 * float(np.sum(c_err)) / den if den > 0 else 0.0
    gain_pp = m_wape - c_wape
    hurt_pct = 100.0 * float(np.mean(c_err > m_err + 1e-6))

    # Paired bootstrap CI over days for (morn_wape - corr_wape)
    idx = rng.integers(0, n, size=(BOOTSTRAP_N_RESAMPLES, n))
    b_den = np.sum(a_rem[idx], axis=1)
    b_m = np.sum(m_err[idx], axis=1)
    b_c = np.sum(c_err[idx], axis=1)
    b_gain = 100.0 * (b_m - b_c) / np.maximum(1e-9, b_den)
    alpha = (1.0 - BOOTSTRAP_CI_LEVEL) / 2.0
    lo = float(np.quantile(b_gain, alpha))
    hi = float(np.quantile(b_gain, 1.0 - alpha))

    return {
        "n_days": n,
        "morn_mae": round(m_mae, 2),
        "corr_mae": round(c_mae, 2),
        "morn_wape_pct": round(m_wape, 2),
        "corr_wape_pct": round(c_wape, 2),
        "wape_gain_pp": round(gain_pp, 2),
        "ci95_low_pp": round(lo, 2),
        "ci95_high_pp": round(hi, 2),
        "ci95_excludes_zero": bool(lo > 0.0 or hi < 0.0),
        "ci95_positive": bool(lo > 0.0),
        "hurt_pct_of_days": round(hurt_pct, 1),
    }


def _mix_bootstrap_summary(
    *,
    p_tuple: tuple[np.ndarray, np.ndarray, np.ndarray],
    t_tuple: tuple[np.ndarray, np.ndarray, np.ndarray],
    w_p: float,
    w_t: float,
    rng: np.random.Generator,
) -> dict[str, Any]:
    """Exact stratified weighted WAPE + paired bootstrap CI for a persistent/transient shock mix."""
    pa, pm, pc = p_tuple
    ta, tm, tc = t_tuple
    np_d, nt_d = len(pa), len(ta)
    # Point estimate using exact expected weights per day across the two pools
    wp_each = w_p / np_d
    wt_each = w_t / nt_d
    den = wp_each * float(np.sum(pa)) + wt_each * float(np.sum(ta))
    m_sum = wp_each * float(np.sum(pm)) + wt_each * float(np.sum(tm))
    c_sum = wp_each * float(np.sum(pc)) + wt_each * float(np.sum(tc))
    m_wape = 100.0 * m_sum / den if den > 0 else 0.0
    c_wape = 100.0 * c_sum / den if den > 0 else 0.0
    gain_pp = m_wape - c_wape
    hurt_pct = 100.0 * (w_p * float(np.mean(pc > pm + 1e-6)) + w_t * float(np.mean(tc > tm + 1e-6)))

    # Stratified bootstrap: draw 1000 days total matching exact mix proportions
    m_total = 1000
    n_bp = int(round(w_p * m_total))
    n_bt = m_total - n_bp
    ip = rng.integers(0, np_d, size=(BOOTSTRAP_N_RESAMPLES, n_bp))
    it = rng.integers(0, nt_d, size=(BOOTSTRAP_N_RESAMPLES, n_bt))
    b_den = np.sum(pa[ip], axis=1) + np.sum(ta[it], axis=1)
    b_diff = (np.sum(pm[ip], axis=1) + np.sum(tm[it], axis=1)) - (np.sum(pc[ip], axis=1) + np.sum(tc[it], axis=1))
    b_gain = 100.0 * b_diff / np.maximum(1e-9, b_den)
    alpha = (1.0 - BOOTSTRAP_CI_LEVEL) / 2.0
    lo = float(np.quantile(b_gain, alpha))
    hi = float(np.quantile(b_gain, 1.0 - alpha))

    return {
        "morn_wape_pct": round(m_wape, 2),
        "corr_wape_pct": round(c_wape, 2),
        "wape_gain_pp": round(gain_pp, 2),
        "ci95_low_pp": round(lo, 2),
        "ci95_high_pp": round(hi, 2),
        "ci95_positive": bool(lo > 0.0),
        "hurt_pct_of_days": round(hurt_pct, 1),
    }


def _stock_metrics_for_candidate(
    *,
    cand: NoonCandidate,
    pools_traj: dict[str, dict[str, Any]],
    stock_mult: float,
    day_p50: float,
    curve: dict[int, float],
) -> dict[str, Any]:
    """Compute run-out error, missed shortages, precision/recall, false warnings, and a/b/c/d lead gain."""
    opening_stock = stock_mult * day_p50
    snap_h = NOON_SNAPSHOT_LAST_COMPLETED_HOUR
    k = cand.shrinkage_k

    def _scan_pool(traj: dict[str, Any]) -> dict[str, Any]:
        hours: list[int] = traj["hours"]
        nh = len(hours)
        n = int(traj["n"])
        cs = traj["cum_share"]
        mr = traj["morn_rem"]
        ca = traj["cum_actual_mat"]
        rr = traj["raw_ratio_mat"]
        ah_arr = traj["hard_alert_h"]
        tro_arr = traj["true_ro_hour_by_stock"][stock_mult]
        hw_arr = traj["hard_warn_hour_by_stock"][stock_mult]
        snap_j = hours.index(snap_h)

        tp = fp = fn = tn = 0
        warned_at_1400_no_ro = 0
        no_ro_days = 0
        true_ro_days = 0
        never_named = 0
        named_after_ro = 0
        ro_errors: list[float] = []
        # Lead-gain vs hard alert (exact a/b/c/d counts on true run-out days)
        both_fired = 0
        both_earlier_hrs: list[int] = []
        scenario_only = 0
        hard_only = 0
        neither = 0
        # Also track raw normal-day warning count (including any genuine normal-day run-outs)
        ever_warned_all = 0
        warned_1400_all = 0

        for i in range(n):
            tro = int(tro_arr[i])
            has_ro = tro >= 0
            hw = int(hw_arr[i])
            ah = int(ah_arr[i])
            warn_h = -1
            proj_ro_at_warn = -1
            warned_1400 = False

            for j, h in enumerate(hours):
                if cand.start_mode == "hard_alert_only":
                    active = (ah >= 0) and (h >= ah)
                else:
                    active = (j + 1) >= int(cand.start_mode)
                if not active:
                    continue
                mult = _shrunk_mult(float(cs[j]), float(rr[i, j]), k)
                proj_rem = float(mr[j]) * mult
                if float(ca[i, j]) + proj_rem > opening_stock:
                    if j == snap_j:
                        warned_1400 = True
                    if warn_h < 0:
                        warn_h = h
                        rem_hours = hours[j + 1:]
                        rem_share = float(sum(curve[hh] for hh in rem_hours))
                        pr = _project_runout_hour(
                            cum_actual=float(ca[i, j]),
                            opening_stock=opening_stock,
                            rem_hours=rem_hours,
                            rem_proj_total=proj_rem,
                            curve=curve,
                            rem_share_total=rem_share,
                        )
                        proj_ro_at_warn = pr if pr is not None else -1

            if warn_h >= 0:
                ever_warned_all += 1
            if warned_1400:
                warned_1400_all += 1

            if has_ro:
                true_ro_days += 1
                if warn_h >= 0:
                    tp += 1
                    if warn_h >= tro:
                        named_after_ro += 1
                    if proj_ro_at_warn >= 0:
                        ro_errors.append(float(proj_ro_at_warn - tro))
                else:
                    fn += 1
                    never_named += 1

                # Lead gain vs hard alert (a/b/c/d counts)
                if warn_h >= 0 and hw >= 0:
                    both_fired += 1
                    both_earlier_hrs.append(hw - warn_h)
                elif warn_h >= 0 and hw < 0:
                    scenario_only += 1
                elif warn_h < 0 and hw >= 0:
                    hard_only += 1
                else:
                    neither += 1
            else:
                no_ro_days += 1
                if warn_h >= 0:
                    fp += 1
                    if warned_1400:
                        warned_at_1400_no_ro += 1
                else:
                    tn += 1

        return {
            "n_days": n,
            "true_ro_days": true_ro_days,
            "no_ro_days": no_ro_days,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "ever_warned_all": ever_warned_all,
            "warned_1400_all": warned_1400_all,
            "warned_1400_no_ro": warned_at_1400_no_ro,
            "never_named": never_named,
            "named_after_ro": named_after_ro,
            "ro_errors": ro_errors,
            "both_fired": both_fired,
            "both_earlier_hrs": both_earlier_hrs,
            "scenario_only": scenario_only,
            "hard_only": hard_only,
            "neither": neither,
        }

    norm = _scan_pool(pools_traj["normal"])
    pers = _scan_pool(pools_traj["persistent"])
    tran = _scan_pool(pools_traj["transient"])

    # Combined precision/recall over all simulated days (normal + persistent + transient)
    tp_all = norm["tp"] + pers["tp"] + tran["tp"]
    fp_all = norm["fp"] + pers["fp"] + tran["fp"]
    fn_all = norm["fn"] + pers["fn"] + tran["fn"]
    ro_all = norm["true_ro_days"] + pers["true_ro_days"] + tran["true_ro_days"]
    never_all = norm["never_named"] + pers["never_named"] + tran["never_named"]
    after_all = norm["named_after_ro"] + pers["named_after_ro"] + tran["named_after_ro"]
    errs_all = norm["ro_errors"] + pers["ro_errors"] + tran["ro_errors"]
    both_a = norm["both_fired"] + pers["both_fired"] + tran["both_fired"]
    lead_a = norm["both_earlier_hrs"] + pers["both_earlier_hrs"] + tran["both_earlier_hrs"]
    scen_b = norm["scenario_only"] + pers["scenario_only"] + tran["scenario_only"]
    hard_c = norm["hard_only"] + pers["hard_only"] + tran["hard_only"]
    neit_d = norm["neither"] + pers["neither"] + tran["neither"]
    assert both_a + scen_b + hard_c + neit_d == ro_all

    precision = round(100.0 * tp_all / (tp_all + fp_all), 1) if (tp_all + fp_all) > 0 else None
    recall = round(100.0 * tp_all / (tp_all + fn_all), 1) if (tp_all + fn_all) > 0 else None
    fw_ever_per_100 = round(100.0 * norm["fp"] / max(1, norm["no_ro_days"]), 2)
    fw_1400_per_100 = round(100.0 * norm["warned_1400_no_ro"] / max(1, norm["no_ro_days"]), 2)
    fw_ever_raw_per_100 = round(100.0 * norm["fp"] / max(1, norm["n_days"]), 2)
    fw_1400_raw_per_100 = round(100.0 * norm["warned_1400_no_ro"] / max(1, norm["n_days"]), 2)

    return {
        "stock_multiplier": stock_mult,
        "opening_stock_units": round(opening_stock, 1),
        "true_runout_days_total": ro_all,
        "normal_true_runout_days": norm["true_ro_days"],
        "normal_no_runout_days": norm["no_ro_days"],
        "false_warnings_ever_per_100_normal_no_ro": fw_ever_per_100,
        "false_warnings_1400_per_100_normal_no_ro": fw_1400_per_100,
        "false_warnings_ever_per_100_all_normal": fw_ever_raw_per_100,
        "false_warnings_1400_per_100_all_normal": fw_1400_raw_per_100,
        "runout_error_mean_hrs": round(float(np.mean(errs_all)), 2) if errs_all else None,
        "runout_error_mae_hrs": round(float(np.mean(np.abs(errs_all))), 2) if errs_all else None,
        "missed_never_named_count": never_all,
        "missed_never_named_pct": round(100.0 * never_all / max(1, ro_all), 1),
        "named_after_runout_count": after_all,
        "named_after_runout_pct": round(100.0 * after_all / max(1, ro_all), 1),
        "tp": tp_all,
        "fp": fp_all,
        "fn": fn_all,
        "precision_pct": precision,
        "recall_pct": recall,
        "lead_gain_vs_hard_alert": {
            "a_both_fired_count": both_a,
            "a_mean_hours_earlier": round(float(np.mean(lead_a)), 2) if lead_a else None,
            "a_median_hours_earlier": round(float(np.median(lead_a)), 2) if lead_a else None,
            "b_scenario_only_count": scen_b,
            "c_hard_alert_only_count": hard_c,
            "d_neither_count": neit_d,
            "check_sum_equals_true_runouts": both_a + scen_b + hard_c + neit_d == ro_all,
        },
    }


def _evaluate_seed(seed: int, day_p50: float, day_p10: float, day_p90: float, curve: dict[int, float], hours: list[int]) -> dict[str, Any]:
    pools = _generate_seed_pools(seed=seed, day_p50=day_p50, rel_day_sd=_DAY_REL_SD, curve=curve, hours=hours)
    pools_traj = {
        k: _precompute_pool_trajectories(days=v, day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, curve=curve, hours=hours)
        for k, v in pools.items()
    }
    boot_rng = np.random.default_rng(BOOTSTRAP_SEED + seed)
    candidates_out: dict[str, Any] = {}

    for cand in CANDIDATE_GRID:
        # Primary checkpoint: 14:00 (completed hour 13)
        n_14 = _candidate_checkpoint_arrays(cand=cand, traj=pools_traj["normal"], cp_hour=PRIMARY_EVAL_CHECKPOINT_HOUR)
        p_14 = _candidate_checkpoint_arrays(cand=cand, traj=pools_traj["persistent"], cp_hour=PRIMARY_EVAL_CHECKPOINT_HOUR)
        t_14 = _candidate_checkpoint_arrays(cand=cand, traj=pools_traj["transient"], cp_hour=PRIMARY_EVAL_CHECKPOINT_HOUR)

        normal_14 = _wape_summary_with_bootstrap(a_rem=n_14[0], m_err=n_14[1], c_err=n_14[2], rng=boot_rng)
        pers_14 = _wape_summary_with_bootstrap(a_rem=p_14[0], m_err=p_14[1], c_err=p_14[2], rng=boot_rng)
        tran_14 = _wape_summary_with_bootstrap(a_rem=t_14[0], m_err=t_14[1], c_err=t_14[2], rng=boot_rng)
        mixes_14: dict[str, Any] = {}
        for mix_id, wp, wt in SHOCK_MIXES:
            mixes_14[mix_id] = _mix_bootstrap_summary(p_tuple=p_14, t_tuple=t_14, w_p=wp, w_t=wt, rng=boot_rng)

        # Secondary checkpoint: 16:00 (completed hour 15 — after 6h hard alert can fire)
        n_16 = _candidate_checkpoint_arrays(cand=cand, traj=pools_traj["normal"], cp_hour=SECONDARY_EVAL_CHECKPOINT_HOUR)
        p_16 = _candidate_checkpoint_arrays(cand=cand, traj=pools_traj["persistent"], cp_hour=SECONDARY_EVAL_CHECKPOINT_HOUR)
        t_16 = _candidate_checkpoint_arrays(cand=cand, traj=pools_traj["transient"], cp_hour=SECONDARY_EVAL_CHECKPOINT_HOUR)
        mixes_16: dict[str, Any] = {}
        for mix_id, wp, wt in SHOCK_MIXES:
            mixes_16[mix_id] = _mix_bootstrap_summary(p_tuple=p_16, t_tuple=t_16, w_p=wp, w_t=wt, rng=boot_rng)

        # Pre-registered decision rule check (evaluated strictly at 14:00 checkpoint on every mix + normal)
        passes_normal = (normal_14["wape_gain_pp"] >= DECISION_RULE_MIN_WAPE_GAIN_PP) and normal_14["ci95_positive"]
        passes_all_mixes = all(
            (mixes_14[m_id]["wape_gain_pp"] >= DECISION_RULE_MIN_WAPE_GAIN_PP) and mixes_14[m_id]["ci95_positive"]
            for m_id, _, _ in SHOCK_MIXES
        )
        qualifies = bool(passes_normal and passes_all_mixes)

        by_stock = {
            f"{sm:.2f}": _stock_metrics_for_candidate(
                cand=cand, pools_traj=pools_traj, stock_mult=sm, day_p50=day_p50, curve=curve
            )
            for sm in OPENING_STOCK_MULTIPLIERS
        }

        candidates_out[cand.candidate_id] = {
            "candidate": cand.to_dict(),
            "qualifies_decision_rule_1400": qualifies,
            "passes_normal_1400": passes_normal,
            "passes_all_mixes_1400": passes_all_mixes,
            "primary_1400": {
                "normal": normal_14,
                "persistent": pers_14,
                "transient": tran_14,
                "mixes": mixes_14,
            },
            "secondary_1600": {
                "normal": _wape_summary_with_bootstrap(a_rem=n_16[0], m_err=n_16[1], c_err=n_16[2], rng=boot_rng),
                "mixes": mixes_16,
            },
            "by_opening_stock": by_stock,
        }

    return {"seed": seed, "candidates": candidates_out}


def _check_real_qr_orders() -> dict[str, Any]:
    db_path = config.SIMULATED_DATA_DIR / "customer_orders_v1.sqlite"
    if not db_path.exists():
        return {"exists": False, "total_orders": 0, "served_or_billed": 0, "note": "No real QR orders database found."}
    with sqlite3.connect(db_path) as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM customer_orders").fetchone()[0])
        sb = int(conn.execute("SELECT COUNT(*) FROM customer_orders WHERE status IN ('served','billed')").fetchone()[0])
    return {
        "exists": True,
        "total_orders": total,
        "served_or_billed": sb,
        "note": "Reported separately; NEVER mixed with synthetic simulation results." if sb > 0 else "N/A — 0 real served/billed QR orders logged. No real QR orders have been tested.",
    }


def _git_config_commit_info() -> dict[str, str]:
    try:
        out = subprocess.check_output(
            ["git", "log", "-n", "1", "--format=%H|%aI|%s", "--", "src/intraday/noon_preregister_config.py"],
            cwd=str(config.PROJECT_ROOT),
            text=True,
        ).strip()
        h, ts, msg = out.split("|", 2)
        return {"commit": h, "timestamp": ts, "subject": msg}
    except Exception:
        return {"commit": "unknown", "timestamp": "unknown", "subject": ""}


_DAY_REL_SD: float = 0.0


def main() -> None:
    global _DAY_REL_SD
    curve = default_assumed_curve()
    hours = list(range(DEFAULT_CONFIG.service_open_hour, DEFAULT_CONFIG.service_close_hour))
    mean_p50, rel_day_sd, rel_half_band = _measure_day_error_params()
    _DAY_REL_SD = rel_day_sd
    day_p50 = round(mean_p50, 1)
    day_p10 = round(max(0.0, mean_p50 * (1.0 - rel_half_band)), 1)
    day_p90 = round(mean_p50 * (1.0 + rel_half_band), 1)

    res_a = _evaluate_seed(SEED_A_CALIBRATE, day_p50, day_p10, day_p90, curve, hours)
    res_b = _evaluate_seed(SEED_B_HOLDOUT, day_p50, day_p10, day_p90, curve, hours)
    res_c = _evaluate_seed(SEED_C_NEW_HOLDOUT, day_p50, day_p10, day_p90, curve, hours)

    # Strict Seed A decision rule
    qualifying = [
        (cid, c["primary_1400"]["mixes"]["50_50"]["wape_gain_pp"])
        for cid, c in res_a["candidates"].items()
        if c["qualifies_decision_rule_1400"]
    ]
    if qualifying:
        winner_id = max(qualifying, key=lambda x: x[1])[0]
        display_mode = "corrected_default"
    else:
        winner_id = None
        display_mode = DEFAULT_NO_WINNER_DISPLAY

    cfg_info = _git_config_commit_info()
    ran_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    payload = {
        "phase": "1b_scenario_based_noon_view",
        "preregistered_config_commit": cfg_info,
        "evaluation_completed_at": ran_at,
        "hard_alert_rule_unchanged": HARD_ALERT_RULE_ID,
        "hard_alert_consecutive_hours_unchanged": HARD_ALERT_CONSECUTIVE_HOURS,
        "simulation_params": {
            "mean_outlet_day_p50": day_p50,
            "day_p10": day_p10,
            "day_p90": day_p90,
            "rel_day_error_sd": round(rel_day_sd, 4),
            "rel_half_band_80": round(rel_half_band, 4),
            "overdispersion_phi": BASE_OVERDISPERSION_PHI,
            "n_normal_days": N_NORMAL_DAYS,
            "n_scenario_days_per_shock": N_SCENARIO_DAYS,
            "persistent_multipliers": list(PERSISTENT_SHOCK_MULTIPLIERS),
            "transient_hours": list(TRANSIENT_SHOCK_HOURS),
            "transient_rush_multiplier": TRANSIENT_RUSH_MULTIPLIER,
            "transient_rain_multiplier": TRANSIENT_RAIN_MULTIPLIER,
            "shock_mixes": [m[0] for m in SHOCK_MIXES],
            "opening_stock_multipliers_simulated_assumption": list(OPENING_STOCK_MULTIPLIERS),
            "bootstrap_n_resamples": BOOTSTRAP_N_RESAMPLES,
            "bootstrap_ci_level": BOOTSTRAP_CI_LEVEL,
            "min_wape_gain_pp": DECISION_RULE_MIN_WAPE_GAIN_PP,
        },
        "decision_outcome": {
            "selected_on_seed_a": winner_id,
            "qualifying_candidates_count": len(qualifying),
            "default_display_mode": display_mode,
            "rule_summary": (
                f"Candidate beats morning plan only if rest-of-day WAPE at 14:00 is lower by >= {DECISION_RULE_MIN_WAPE_GAIN_PP} pp "
                "on normal days AND every shock mix (80/20, 50/50, 20/80) on Seed A, with 95% paired bootstrap CI excluding zero."
            ),
        },
        "real_qr_orders_separate": _check_real_qr_orders(),
        "seed_a_calibrate": res_a,
        "seed_b_holdout": res_b,
        "seed_c_new_holdout": res_c,
        "same_day_unmodelled_note": SAME_DAY_UNMODELLED_NOTE,
        "honesty_note": (
            "Detection and correction are limited within one day. Stock levels (1.05x, 1.15x, 1.30x) are simulated assumptions. "
            "Noise model is the simulation's own, so false-alarm and lead-time figures are best-case. "
            "No cause is claimed. Zero real QR orders have been tested."
        ),
    }

    out_path = config.PROJECT_ROOT / "reports" / "intraday" / "phase1b_noon_eval.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"Wrote {out_path} at {ran_at}")
    print(f"Config commit: {cfg_info['commit'][:7]} ({cfg_info['timestamp']})")
    print(f"DECISION ON SEED A ({SEED_A_CALIBRATE}): winner={winner_id} | display_mode={display_mode} | qualifying={len(qualifying)}/16\n")
    print("Candidate          | NormGain(CI)       | 80/20 Gain(CI)     | 50/50 Gain(CI)     | 20/80 Gain(CI)     | Qual")
    for cid, c in res_a["candidates"].items():
        p = c["primary_1400"]
        n_s = p["normal"]
        m80 = p["mixes"]["80_20"]
        m50 = p["mixes"]["50_50"]
        m20 = p["mixes"]["20_80"]
        print(
            f"{cid:18s} | {n_s['wape_gain_pp']:+5.2f}[{n_s['ci95_low_pp']:+5.2f},{n_s['ci95_high_pp']:+5.2f}] | "
            f"{m80['wape_gain_pp']:+5.2f}[{m80['ci95_low_pp']:+5.2f},{m80['ci95_high_pp']:+5.2f}] | "
            f"{m50['wape_gain_pp']:+5.2f}[{m50['ci95_low_pp']:+5.2f},{m50['ci95_high_pp']:+5.2f}] | "
            f"{m20['wape_gain_pp']:+5.2f}[{m20['ci95_low_pp']:+5.2f},{m20['ci95_high_pp']:+5.2f}] | {c['qualifies_decision_rule_1400']}"
        )
    print("\nStock=1.15x (Seed A sample) — FW_ever/100 | FW_1400/100 | Prec% | Rec% | Never% | After% | a/b/c/d")
    for cid, c in res_a["candidates"].items():
        st = c["by_opening_stock"]["1.15"]
        lg = st["lead_gain_vs_hard_alert"]
        print(
            f"{cid:18s} | {st['false_warnings_ever_per_100_normal_no_ro']:11.2f} | "
            f"{st['false_warnings_1400_per_100_normal_no_ro']:11.2f} | "
            f"{str(st['precision_pct']):5s} | {str(st['recall_pct']):4s} | "
            f"{st['missed_never_named_pct']:6.1f} | {st['named_after_runout_pct']:6.1f} | "
            f"{lg['a_both_fired_count']}/{lg['b_scenario_only_count']}/{lg['c_hard_alert_only_count']}/{lg['d_neither_count']}"
        )


if __name__ == "__main__":
    main()
