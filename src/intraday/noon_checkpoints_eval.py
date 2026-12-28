r"""Phase 1b pre-registered extension: evaluate exact 12:00 (2h) and 13:00 (3h) checkpoints.

Reads ALL parameters strictly from ``src/intraday/noon_checkpoints_config.py``
(committed alone at ``21164aa`` BEFORE this script ran).
Does NOT modify any frozen config or earlier report.

Usage:
    .\venv\Scripts\python.exe -m src.intraday.noon_checkpoints_eval
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from typing import Any

import numpy as np

from src import config
from src.intraday.config import DEFAULT_CONFIG, default_assumed_curve
from src.intraday.evaluate_detector import _measure_day_error_params
from src.intraday.noon_checkpoints_config import (
    BOOTSTRAP_SEED,
    DECISION_RULE_MIN_WAPE_GAIN_PP,
    EXTENSION_CHECKPOINTS,
    EXTENSION_OUTPUT_FILENAME,
    EXTENSION_SHRINKAGE_K_VALUES,
    HARD_ALERT_CONSECUTIVE_HOURS,
    HARD_ALERT_RULE_ID,
    OPENING_STOCK_MULTIPLIERS,
    SEED_A_CALIBRATE,
    SEED_B_HOLDOUT,
    SEED_C_NEW_HOLDOUT,
    SHOCK_MIXES,
)
from src.intraday.noon_eval import (
    _generate_seed_pools,
    _mix_bootstrap_summary,
    _precompute_pool_trajectories,
    _project_runout_hour,
    _shrunk_mult,
    _wape_summary_with_bootstrap,
)
from src.intraday.noon_preregister_config import BASE_CORRECTION_MAX, BASE_CORRECTION_MIN


def _snapshot_stock_metrics(
    *,
    cp_hour: int,
    k: float,
    pools_traj: dict[str, dict[str, Any]],
    stock_mult: float,
    day_p50: float,
    curve: dict[int, float],
) -> dict[str, Any]:
    """Evaluate shortage-naming metrics strictly AT the single snapshot hour ``cp_hour``."""
    opening_stock = stock_mult * day_p50

    def _scan_pool(traj: dict[str, Any]) -> dict[str, Any]:
        hours: list[int] = traj["hours"]
        j = hours.index(cp_hour)
        rem_hours = hours[j + 1:]
        rem_share = float(sum(curve[hh] for hh in rem_hours))
        n = int(traj["n"])
        cs = float(traj["cum_share"][j])
        mr = float(traj["morn_rem"][j])
        ca = traj["cum_actual_mat"][:, j]
        rr = traj["raw_ratio_mat"][:, j]
        tro_arr = traj["true_ro_hour_by_stock"][stock_mult]
        hw_arr = traj["hard_warn_hour_by_stock"][stock_mult]

        tp = fp = fn = tn = 0
        true_ro_days = 0
        no_ro_days = 0
        never_named = 0
        named_after_ro = 0
        ro_errors: list[float] = []
        both_a = scen_b = hard_c = neit_d = 0
        lead_a: list[int] = []

        for i in range(n):
            mult = _shrunk_mult(cs, float(rr[i]), k)
            proj_rem = mr * mult
            warned = (float(ca[i]) + proj_rem) > opening_stock
            tro = int(tro_arr[i])
            hw = int(hw_arr[i])

            if tro >= 0:
                true_ro_days += 1
                if warned:
                    tp += 1
                    if cp_hour >= tro:
                        named_after_ro += 1
                    pr = _project_runout_hour(
                        cum_actual=float(ca[i]),
                        opening_stock=opening_stock,
                        rem_hours=rem_hours,
                        rem_proj_total=proj_rem,
                        curve=curve,
                        rem_share_total=rem_share,
                    )
                    if pr is not None:
                        ro_errors.append(float(pr - tro))
                else:
                    fn += 1
                    never_named += 1

                if warned and hw >= 0:
                    both_a += 1
                    lead_a.append(hw - cp_hour)
                elif warned and hw < 0:
                    scen_b += 1
                elif not warned and hw >= 0:
                    hard_c += 1
                else:
                    neit_d += 1
            else:
                no_ro_days += 1
                if warned:
                    fp += 1
                else:
                    tn += 1

        return {
            "n_days": n,
            "true_ro_days": true_ro_days,
            "no_ro_days": no_ro_days,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "never_named": never_named,
            "named_after_ro": named_after_ro,
            "ro_errors": ro_errors,
            "both_a": both_a, "lead_a": lead_a,
            "scen_b": scen_b, "hard_c": hard_c, "neit_d": neit_d,
        }

    norm = _scan_pool(pools_traj["normal"])
    pers = _scan_pool(pools_traj["persistent"])
    tran = _scan_pool(pools_traj["transient"])

    tp_all = norm["tp"] + pers["tp"] + tran["tp"]
    fp_all = norm["fp"] + pers["fp"] + tran["fp"]
    fn_all = norm["fn"] + pers["fn"] + tran["fn"]
    ro_all = norm["true_ro_days"] + pers["true_ro_days"] + tran["true_ro_days"]
    never_all = norm["never_named"] + pers["never_named"] + tran["never_named"]
    after_all = norm["named_after_ro"] + pers["named_after_ro"] + tran["named_after_ro"]
    errs_all = norm["ro_errors"] + pers["ro_errors"] + tran["ro_errors"]
    both_a = norm["both_a"] + pers["both_a"] + tran["both_a"]
    lead_a = norm["lead_a"] + pers["lead_a"] + tran["lead_a"]
    scen_b = norm["scen_b"] + pers["scen_b"] + tran["scen_b"]
    hard_c = norm["hard_c"] + pers["hard_c"] + tran["hard_c"]
    neit_d = norm["neit_d"] + pers["neit_d"] + tran["neit_d"]
    assert both_a + scen_b + hard_c + neit_d == ro_all

    return {
        "stock_multiplier": stock_mult,
        "opening_stock_units": round(opening_stock, 1),
        "true_runout_days_total": ro_all,
        "normal_no_runout_days": norm["no_ro_days"],
        "false_warnings_snapshot_per_100_normal_no_ro": round(100.0 * norm["fp"] / max(1, norm["no_ro_days"]), 2),
        "runout_error_mean_hrs": round(float(np.mean(errs_all)), 2) if errs_all else None,
        "runout_error_mae_hrs": round(float(np.mean(np.abs(errs_all))), 2) if errs_all else None,
        "missed_never_named_pct": round(100.0 * never_all / max(1, ro_all), 1),
        "named_after_runout_pct": round(100.0 * after_all / max(1, ro_all), 1),
        "precision_pct": round(100.0 * tp_all / (tp_all + fp_all), 1) if (tp_all + fp_all) > 0 else None,
        "recall_pct": round(100.0 * tp_all / (tp_all + fn_all), 1) if (tp_all + fn_all) > 0 else None,
        "lead_gain_vs_hard_alert": {
            "a_both_fired_count": both_a,
            "a_mean_hours_earlier": round(float(np.mean(lead_a)), 2) if lead_a else None,
            "a_median_hours_earlier": round(float(np.median(lead_a)), 2) if lead_a else None,
            "b_scenario_only_count": scen_b,
            "c_hard_alert_only_count": hard_c,
            "d_neither_count": neit_d,
            "check_sum_equals_true_runouts": (both_a + scen_b + hard_c + neit_d == ro_all),
        },
    }


def _snapshot_wape_arrays(
    *,
    cp_hour: int,
    k: float,
    traj: dict[str, Any],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    hours: list[int] = traj["hours"]
    j = hours.index(cp_hour)
    a_rem = traj["actual_rem_mat"][:, j]
    m_rem = float(traj["morn_rem"][j])
    cs = float(traj["cum_share"][j])
    rr = traj["raw_ratio_mat"][:, j]
    mult = np.clip((cs * rr + k * 1.0) / (cs + k), BASE_CORRECTION_MIN, BASE_CORRECTION_MAX)
    c_rem = m_rem * mult
    return a_rem, np.abs(a_rem - m_rem), np.abs(a_rem - c_rem)


def _eval_seed(
    seed: int,
    day_p50: float,
    day_p10: float,
    day_p90: float,
    rel_day_sd: float,
    curve: dict[int, float],
    hours: list[int],
) -> dict[str, Any]:
    pools = _generate_seed_pools(seed=seed, day_p50=day_p50, rel_day_sd=rel_day_sd, curve=curve, hours=hours)
    pools_traj = {
        key: _precompute_pool_trajectories(days=v, day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, curve=curve, hours=hours)
        for key, v in pools.items()
    }
    boot_rng = np.random.default_rng(BOOTSTRAP_SEED + seed + 17)
    out_cps: dict[str, Any] = {}

    for cp_tag, cp_hour, completed_h in EXTENSION_CHECKPOINTS:
        cp_items: dict[str, Any] = {}
        for k in EXTENSION_SHRINKAGE_K_VALUES:
            k_tag = f"k{int(round(k * 100)):03d}"
            n_arr = _snapshot_wape_arrays(cp_hour=cp_hour, k=k, traj=pools_traj["normal"])
            p_arr = _snapshot_wape_arrays(cp_hour=cp_hour, k=k, traj=pools_traj["persistent"])
            t_arr = _snapshot_wape_arrays(cp_hour=cp_hour, k=k, traj=pools_traj["transient"])
            norm_s = _wape_summary_with_bootstrap(a_rem=n_arr[0], m_err=n_arr[1], c_err=n_arr[2], rng=boot_rng)
            pers_s = _wape_summary_with_bootstrap(a_rem=p_arr[0], m_err=p_arr[1], c_err=p_arr[2], rng=boot_rng)
            tran_s = _wape_summary_with_bootstrap(a_rem=t_arr[0], m_err=t_arr[1], c_err=t_arr[2], rng=boot_rng)
            mixes = {
                m_id: _mix_bootstrap_summary(p_tuple=p_arr, t_tuple=t_arr, w_p=wp, w_t=wt, rng=boot_rng)
                for m_id, wp, wt in SHOCK_MIXES
            }
            qualifies = bool(
                norm_s["wape_gain_pp"] >= DECISION_RULE_MIN_WAPE_GAIN_PP
                and norm_s["ci95_positive"]
                and all(
                    mixes[m_id]["wape_gain_pp"] >= DECISION_RULE_MIN_WAPE_GAIN_PP and mixes[m_id]["ci95_positive"]
                    for m_id, _, _ in SHOCK_MIXES
                )
            )
            by_stock = {
                f"{sm:.2f}": _snapshot_stock_metrics(
                    cp_hour=cp_hour, k=k, pools_traj=pools_traj, stock_mult=sm, day_p50=day_p50, curve=curve
                )
                for sm in OPENING_STOCK_MULTIPLIERS
            }
            cp_items[k_tag] = {
                "shrinkage_k": k,
                "qualifies_decision_rule": qualifies,
                "normal": norm_s,
                "persistent": pers_s,
                "transient": tran_s,
                "mixes": mixes,
                "by_opening_stock": by_stock,
            }
        out_cps[cp_tag] = {
            "clock_label": f"{cp_hour + 1:02d}:00",
            "last_completed_hour": cp_hour,
            "completed_hours": completed_h,
            "by_shrinkage_k": cp_items,
        }
    return {"seed": seed, "checkpoints": out_cps}


def _git_cfg_commit() -> dict[str, str]:
    out = subprocess.check_output(
        ["git", "log", "-n", "1", "--format=%H|%aI|%s", "--", "src/intraday/noon_checkpoints_config.py"],
        cwd=str(config.PROJECT_ROOT),
        text=True,
    ).strip()
    h, ts, msg = out.split("|", 2)
    return {"commit": h, "timestamp": ts, "subject": msg}


def main() -> None:
    curve = default_assumed_curve()
    hours = list(range(DEFAULT_CONFIG.service_open_hour, DEFAULT_CONFIG.service_close_hour))
    mean_p50, rel_day_sd, rel_half_band = _measure_day_error_params()
    day_p50 = round(mean_p50, 1)
    day_p10 = round(max(0.0, mean_p50 * (1.0 - rel_half_band)), 1)
    day_p90 = round(mean_p50 * (1.0 + rel_half_band), 1)

    res_a = _eval_seed(SEED_A_CALIBRATE, day_p50, day_p10, day_p90, rel_day_sd, curve, hours)
    res_b = _eval_seed(SEED_B_HOLDOUT, day_p50, day_p10, day_p90, rel_day_sd, curve, hours)
    res_c = _eval_seed(SEED_C_NEW_HOLDOUT, day_p50, day_p10, day_p90, rel_day_sd, curve, hours)

    cfg_info = _git_cfg_commit()
    ran_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    payload = {
        "phase": "1b_extension_1200_1300_checkpoints",
        "preregistered_config_commit": cfg_info,
        "evaluation_completed_at": ran_at,
        "hard_alert_rule_unchanged": HARD_ALERT_RULE_ID,
        "hard_alert_consecutive_hours_unchanged": HARD_ALERT_CONSECUTIVE_HOURS,
        "note": (
            "Extension strictly evaluates the 12:00 (2 completed hours) and 13:00 (3 completed hours) "
            "snapshots so every hour from >= 2 completed hours onward has measured metrics. "
            "Does not overwrite phase1b_noon_eval.json or any frozen config."
        ),
        "seed_a_calibrate": res_a,
        "seed_b_holdout": res_b,
        "seed_c_new_holdout": res_c,
    }
    out_path = config.PROJECT_ROOT / "reports" / "intraday" / EXTENSION_OUTPUT_FILENAME
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"Wrote {out_path} at {ran_at}")
    print(f"Config commit: {cfg_info['commit'][:7]} ({cfg_info['timestamp']})\n")
    for cp_tag in ("1200", "1300"):
        print(f"=== CHECKPOINT {cp_tag} (default k=0.30 across Seeds A/B/C) ===")
        for sk in ("seed_a_calibrate", "seed_b_holdout", "seed_c_new_holdout"):
            item = payload[sk]["checkpoints"][cp_tag]["by_shrinkage_k"]["k030"]
            print(
                f"  {sk}: qual={item['qualifies_decision_rule']} | "
                f"norm={item['normal']['wape_gain_pp']:+.2f} | pers={item['persistent']['wape_gain_pp']:+.2f} | "
                f"tran={item['transient']['wape_gain_pp']:+.2f} (hurt {item['transient']['hurt_pct_of_days']}%) | "
                f"80/20={item['mixes']['80_20']['wape_gain_pp']:+.2f} 50/50={item['mixes']['50_50']['wape_gain_pp']:+.2f} 20/80={item['mixes']['20_80']['wape_gain_pp']:+.2f}"
            )
            for sm in ("1.05", "1.15", "1.30"):
                st = item["by_opening_stock"][sm]
                lg = st["lead_gain_vs_hard_alert"]
                print(
                    f"    stock={sm}x: FW_snap={st['false_warnings_snapshot_per_100_normal_no_ro']:.2f} | "
                    f"RO_MAE={st['runout_error_mae_hrs']}h (bias {st['runout_error_mean_hrs']}h) | "
                    f"P={st['precision_pct']}% R={st['recall_pct']}% | never={st['missed_never_named_pct']}% after={st['named_after_runout_pct']}% | "
                    f"a={lg['a_both_fired_count']}(mean {lg['a_mean_hours_earlier']}h) b={lg['b_scenario_only_count']} c={lg['c_hard_alert_only_count']} d={lg['d_neither_count']}"
                )


if __name__ == "__main__":
    main()
