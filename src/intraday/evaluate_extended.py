r"""Extended Phase 1 Intraday Replan evaluation:
  1. Correction effect (rest-of-day total MAE & WAPE: morning plan vs corrected plan)
     on normal days, busy days (+45%), slow days (-40%), AND specifically on false-alarm days.
  2. Power curve across multipliers (0.6, 0.7, 0.8, 0.9, 1.1, 1.2, 1.3, 1.45).
  3. Seed-A calibration sweep (single parameter change to meet FPR <= 5.0 / 100 normal days)
     and held-out Seed-B evaluation comparing OLD vs NEW frozen rules side by side.

NOTE: Detector's noise model is the simulation's own (empirical backtest day-error SD +
overdispersed Poisson hourly counts around the assumed curve), so false-alarm and delay
figures are BEST-CASE. Zero real QR orders have been tested.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import numpy as np

from src import config
from src.intraday.config import DEFAULT_CONFIG, IntradayConfig, default_assumed_curve
from src.intraday.evaluate_detector import _measure_day_error_params, _sample_overdispersed_poisson
from src.intraday.hourly import evaluate_intraday_series

POWER_MULTIPLIERS: tuple[float, ...] = (0.6, 0.7, 0.8, 0.9, 1.1, 1.2, 1.3, 1.45)

# Original bf13070 frozen rule kept explicitly for side-by-side comparison.
OLD_FROZEN_CONFIG = IntradayConfig(
    service_open_hour=10,
    service_close_hour=22,
    min_real_days_for_learned_curve=14,
    outlier_pct_threshold=0.25,
    consecutive_hours_required=2,
    overdispersion_phi=1.5,
    band_z=1.2815515655446004,
    min_expected_for_pct_check=15.0,
    shrinkage_prior_share=0.30,
    dish_extra_shrinkage_weight=0.50,
    correction_min=0.60,
    correction_max=1.60,
    low_conf_min_completed_hours=2,
    low_conf_min_elapsed_share=0.15,
    low_conf_min_orders=5,
    high_conf_min_elapsed_share=0.40,
    high_conf_min_orders=20,
    demo_busy_multiplier=1.45,
    demo_slow_multiplier=0.60,
)


def _sim_day_hours(
    rng: np.random.Generator,
    *,
    day_p50: float,
    rel_day_sd: float,
    curve: dict[int, float],
    hours: list[int],
    phi: float,
    shock_mult: float | None,
) -> dict[int, float]:
    if shock_mult is None:
        true_day = max(0.0, day_p50 * (1.0 + float(rng.normal(0.0, rel_day_sd))))
    else:
        true_day = max(0.0, day_p50 * shock_mult)
    return {h: _sample_overdispersed_poisson(rng, true_day * float(curve[h]), phi) for h in hours}


def evaluate_rule_on_seed(
    *,
    cfg: IntradayConfig,
    seed: int,
    n_normal_days: int = 1000,
    n_scenario_days: int = 250,
    eval_after_hour: int = 15,  # evaluate rest-of-day correction starting after completed hour 15 (16:00)
) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed))
    curve = default_assumed_curve()
    hours = list(range(cfg.service_open_hour, cfg.service_close_hour))
    mean_p50, rel_day_sd, rel_half_band = _measure_day_error_params()
    day_p50 = round(mean_p50, 1)
    day_p10 = round(max(0.0, mean_p50 * (1.0 - rel_half_band)), 1)
    day_p90 = round(mean_p50 * (1.0 + rel_half_band), 1)

    def _mae_wape(actuals: list[float], preds: list[float]) -> dict[str, float | None]:
        if not actuals:
            return {"n": 0, "mae": None, "wape_pct": None}
        a = np.array(actuals, dtype=float)
        p = np.array(preds, dtype=float)
        mae = float(np.mean(np.abs(a - p)))
        denom = float(np.sum(np.abs(a)))
        wape = (100.0 * float(np.sum(np.abs(a - p))) / denom) if denom > 0 else None
        return {"n": len(actuals), "mae": round(mae, 2), "wape_pct": round(wape, 2) if wape is not None else None}

    def _run_group(n_days: int, shock_mult: float | None) -> dict[str, Any]:
        alarms = 0
        alarms_above = 0
        alarms_below = 0
        delays: list[int] = []
        # Full-day detector + rest-of-day forecast error evaluated at eval_after_hour (if triggered by then or overall)
        all_rem_actual: list[float] = []
        all_rem_morn: list[float] = []
        all_rem_corr: list[float] = []
        alm_rem_actual: list[float] = []
        alm_rem_morn: list[float] = []
        alm_rem_corr: list[float] = []
        # Also measure error strictly AT the trigger hour (when a manager actually gets alerted & replans!)
        trig_rem_actual: list[float] = []
        trig_rem_morn: list[float] = []
        trig_rem_corr: list[float] = []

        for _ in range(n_days):
            h_units = _sim_day_hours(
                rng, day_p50=day_p50, rel_day_sd=rel_day_sd,
                curve=curve, hours=hours, phi=cfg.overdispersion_phi, shock_mult=shock_mult,
            )
            full_res = evaluate_intraday_series(
                day_p50=day_p50, day_p10=day_p10, day_p90=day_p90,
                hour_units=h_units,
                order_count=max(10, int(sum(h_units.values()) / 2.5)),
                curve=curve,
                last_completed_hour=hours[-1],
                cfg=cfg,
            )
            flagged = bool(full_res["is_outlier"])
            if flagged:
                alarms += 1
                if full_res["outlier_direction"] == "above":
                    alarms_above += 1
                else:
                    alarms_below += 1
                if full_res["flagged_at_hour"] is not None:
                    fh = int(full_res["flagged_at_hour"])
                    delays.append(fh - cfg.service_open_hour + 1)
                    if fh < hours[-1]:
                        at_trig = evaluate_intraday_series(
                            day_p50=day_p50, day_p10=day_p10, day_p90=day_p90,
                            hour_units=h_units,
                            order_count=max(10, int(sum(h_units[h] for h in hours if h <= fh) / 2.5)),
                            curve=curve,
                            last_completed_hour=fh,
                            cfg=cfg,
                        )
                        actual_rem_t = sum(h_units[h] for h in hours if h > fh)
                        trig_rem_actual.append(actual_rem_t)
                        trig_rem_morn.append(float(at_trig["morning_remaining_units"]))
                        trig_rem_corr.append(float(at_trig["revised_remaining_units"]))

            mid_res = evaluate_intraday_series(
                day_p50=day_p50, day_p10=day_p10, day_p90=day_p90,
                hour_units=h_units,
                order_count=max(10, int(sum(h_units[h] for h in hours if h <= eval_after_hour) / 2.5)),
                curve=curve,
                last_completed_hour=eval_after_hour,
                cfg=cfg,
            )
            actual_rem = sum(h_units[h] for h in hours if h > eval_after_hour)
            all_rem_actual.append(actual_rem)
            all_rem_morn.append(float(mid_res["morning_remaining_units"]))
            all_rem_corr.append(float(mid_res["revised_remaining_units"]))
            if mid_res["is_outlier"]:
                alm_rem_actual.append(actual_rem)
                alm_rem_morn.append(float(mid_res["morning_remaining_units"]))
                alm_rem_corr.append(float(mid_res["revised_remaining_units"]))

        morn_all = _mae_wape(all_rem_actual, all_rem_morn)
        corr_all = _mae_wape(all_rem_actual, all_rem_corr)
        morn_alm = _mae_wape(alm_rem_actual, alm_rem_morn)
        corr_alm = _mae_wape(alm_rem_actual, alm_rem_corr)
        morn_trig = _mae_wape(trig_rem_actual, trig_rem_morn)
        corr_trig = _mae_wape(trig_rem_actual, trig_rem_corr)

        return {
            "days": n_days,
            "alarms": alarms,
            "alarms_per_100_days": round(100.0 * alarms / max(1, n_days), 2),
            "alarms_above": alarms_above,
            "alarms_below": alarms_below,
            "detection_rate_pct": round(100.0 * alarms / max(1, n_days), 1),
            "mean_delay_completed_hours": round(float(np.mean(delays)), 2) if delays else None,
            "median_delay_completed_hours": round(float(np.median(delays)), 2) if delays else None,
            "correction_effect_at_1600": {
                "all_days_morning": morn_all,
                "all_days_corrected": corr_all,
                "delta_mae_corr_minus_morn": round((corr_all["mae"] or 0) - (morn_all["mae"] or 0), 2) if corr_all["mae"] is not None else None,
                "flagged_by_1600_morning": morn_alm,
                "flagged_by_1600_corrected": corr_alm,
                "delta_mae_flagged_corr_minus_morn": (
                    round((corr_alm["mae"] or 0) - (morn_alm["mae"] or 0), 2)
                    if corr_alm["n"] and morn_alm["mae"] is not None and corr_alm["mae"] is not None
                    else None
                ),
            },
            "correction_effect_at_trigger_hour": {
                "morning": morn_trig,
                "corrected": corr_trig,
                "delta_mae_corr_minus_morn": (
                    round((corr_trig["mae"] or 0) - (morn_trig["mae"] or 0), 2)
                    if corr_trig["n"] and morn_trig["mae"] is not None and corr_trig["mae"] is not None
                    else None
                ),
            },
        }

    normal = _run_group(n_normal_days, None)
    power_curve = []
    for mult in POWER_MULTIPLIERS:
        g = _run_group(n_scenario_days, mult)
        power_curve.append({
            "multiplier": mult,
            "detection_rate_pct": g["detection_rate_pct"],
            "alarms_above": g["alarms_above"],
            "alarms_below": g["alarms_below"],
            "mean_delay_completed_hours": g["mean_delay_completed_hours"],
            "median_delay_completed_hours": g["median_delay_completed_hours"],
            "correction_effect_at_1600": g["correction_effect_at_1600"],
            "correction_effect_at_trigger_hour": g["correction_effect_at_trigger_hour"],
        })

    busy_145 = next(x for x in power_curve if x["multiplier"] == 1.45)
    slow_060 = next(x for x in power_curve if x["multiplier"] == 0.6)

    return {
        "seed": int(seed),
        "config": cfg.to_dict(),
        "day_model_from_backtest": {
            "mean_outlet_day_p50": day_p50,
            "day_p10": day_p10,
            "day_p90": day_p90,
            "empirical_rel_error_sd": round(rel_day_sd, 4),
            "empirical_rel_half_band_80": round(rel_half_band, 4),
        },
        "normal_days": normal,
        "busy_day_145": busy_145,
        "slow_day_060": slow_060,
        "power_curve": power_curve,
    }


def sweep_single_param_on_seed_a(seed_a: int = 101, n_normal_days: int = 1000) -> list[dict[str, Any]]:
    """Test single-parameter changes one at a time from OLD_FROZEN_CONFIG on Seed A."""
    candidates: list[tuple[str, Any, IntradayConfig]] = [
        ("baseline (old)", "none", OLD_FROZEN_CONFIG),
        ("consecutive_hours_required", 3, dataclasses.replace(OLD_FROZEN_CONFIG, consecutive_hours_required=3)),
        ("consecutive_hours_required", 4, dataclasses.replace(OLD_FROZEN_CONFIG, consecutive_hours_required=4)),
        ("consecutive_hours_required", 5, dataclasses.replace(OLD_FROZEN_CONFIG, consecutive_hours_required=5)),
        ("consecutive_hours_required", 6, dataclasses.replace(OLD_FROZEN_CONFIG, consecutive_hours_required=6)),
        ("outlier_pct_threshold", 0.30, dataclasses.replace(OLD_FROZEN_CONFIG, outlier_pct_threshold=0.30)),
        ("outlier_pct_threshold", 0.35, dataclasses.replace(OLD_FROZEN_CONFIG, outlier_pct_threshold=0.35)),
        ("outlier_pct_threshold", 0.40, dataclasses.replace(OLD_FROZEN_CONFIG, outlier_pct_threshold=0.40)),
        ("band_z", 1.96, dataclasses.replace(OLD_FROZEN_CONFIG, band_z=1.96)),
        ("band_z", 2.58, dataclasses.replace(OLD_FROZEN_CONFIG, band_z=2.58)),
    ]
    rows = []
    for param, val, cfg in candidates:
        res = evaluate_rule_on_seed(cfg=cfg, seed=seed_a, n_normal_days=n_normal_days, n_scenario_days=100)
        rows.append({
            "param_changed": param,
            "value": val,
            "normal_fpr_per_100": res["normal_days"]["alarms_per_100_days"],
            "meets_lte_5pct": res["normal_days"]["alarms_per_100_days"] <= 5.0,
            "busy_145_det_pct": res["busy_day_145"]["detection_rate_pct"],
            "busy_145_mean_delay": res["busy_day_145"]["mean_delay_completed_hours"],
            "slow_060_det_pct": res["slow_day_060"]["detection_rate_pct"],
            "slow_060_mean_delay": res["slow_day_060"]["mean_delay_completed_hours"],
        })
    return rows


if __name__ == "__main__":
    import sys

    mode = sys.argv[1] if len(sys.argv) > 1 else "seed_b"
    if mode == "sweep":
        out = sweep_single_param_on_seed_a(seed_a=101, n_normal_days=1000)
        print(json.dumps(out, indent=2))
    else:
        old_b = evaluate_rule_on_seed(cfg=OLD_FROZEN_CONFIG, seed=202, n_normal_days=1000, n_scenario_days=250)
        new_b = evaluate_rule_on_seed(cfg=DEFAULT_CONFIG, seed=202, n_normal_days=1000, n_scenario_days=250)
        old_saved_path = config.PROJECT_ROOT / "reports" / "intraday" / "detector_eval.json"
        old_seed42 = json.loads(old_saved_path.read_text(encoding="utf-8")) if old_saved_path.exists() else None
        payload = {
            "product_requirement": "Daily false-alarm rate <= 5.0 alarms / 100 normal days (<= 5.0%).",
            "calibration_seed_a": 101,
            "held_out_eval_seed_b": 202,
            "previous_seed42_report": old_seed42,
            "old_rule_on_seed_b": old_b,
            "new_rule_on_seed_b": new_b,
            "honesty_note": (
                "The detector's noise model is the simulation's own (empirical backtest day-error SD + "
                "overdispersed Poisson hourly counts around the assumed curve), so false-alarm and delay "
                "figures are BEST-CASE. Zero real QR orders have been tested."
            ),
        }
        out_path = config.PROJECT_ROOT / "reports" / "intraday" / "detector_eval_v2.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"Wrote {out_path}")
        print(json.dumps({
            "old_seed_b_fpr": old_b["normal_days"]["alarms_per_100_days"],
            "new_seed_b_fpr": new_b["normal_days"]["alarms_per_100_days"],
            "old_seed_b_normal_corr_1600": old_b["normal_days"]["correction_effect_at_1600"],
            "new_seed_b_normal_corr_1600": new_b["normal_days"]["correction_effect_at_1600"],
            "new_seed_b_busy_145": new_b["busy_day_145"],
            "new_seed_b_slow_060": new_b["slow_day_060"],
        }, indent=2))
