r"""Pre-registered comparison of 4 candidate intraday outlier rules across Seeds A, B, and C.

Reads all rules, alert budget, seeds, and transient shock specs strictly from
``src/intraday/preregister_config.py`` (committed at ``7c57700`` BEFORE this script ran).
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np

from src import config
from src.intraday.config import DEFAULT_CONFIG, default_assumed_curve
from src.intraday.evaluate_detector import _measure_day_error_params, _sample_overdispersed_poisson
from src.intraday.hourly import compute_cumulative_band
from src.intraday.preregister_config import (
    BASE_BAND_Z,
    BASE_CORRECTION_MAX,
    BASE_CORRECTION_MIN,
    BASE_MIN_EXPECTED_FOR_PCT_CHECK,
    BASE_OUTLIER_PCT_THRESHOLD,
    BASE_OVERDISPERSION_PHI,
    BASE_SHRINKAGE_PRIOR_SHARE,
    CANDIDATE_RULES,
    MAX_ALERTS_PER_100_NORMAL_DAYS,
    N_NORMAL_DAYS,
    N_SCENARIO_DAYS,
    PERSISTENT_ANOMALY_MULTIPLIERS,
    POWER_MULTIPLIERS,
    SEED_A_CALIBRATE,
    SEED_B_HOLDOUT,
    SEED_C_NEW_HOLDOUT,
    TRANSIENT_RAIN_MULTIPLIER,
    TRANSIENT_RUSH_MULTIPLIER,
    TRANSIENT_SHOCK_HOURS,
    CandidateRule,
)


def _eval_rule_on_day(
    *,
    rule: CandidateRule,
    day_p50: float,
    day_p10: float,
    day_p90: float,
    hour_units: dict[int, float],
    curve: dict[int, float],
    hours: list[int],
) -> dict[str, Any]:
    """Run candidate rule hour-by-hour over completed hours; return soft note, alert clock hour, and rest-of-day error."""
    cum_share = 0.0
    cum_actual = 0.0
    consec_above = 0
    consec_below = 0
    soft_note_hour: int | None = None
    alert_hour: int | None = None
    alert_dir: str | None = None

    morn_rem_at_alert: float | None = None
    corr_rem_at_alert: float | None = None
    actual_rem_at_alert: float | None = None

    for h in hours:
        share = float(curve[h])
        cum_share = min(1.0, cum_share + share)
        cum_actual += float(hour_units.get(h, 0.0))
        cum_exp, cum_low, cum_high = compute_cumulative_band(
            day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, share=cum_share, cfg=DEFAULT_CONFIG
        )
        pct_ok = cum_exp >= BASE_MIN_EXPECTED_FOR_PCT_CHECK
        above_band = cum_actual > cum_high
        below_band = cum_actual < cum_low
        above_pct = pct_ok and ((cum_actual - cum_exp) / cum_exp > BASE_OUTLIER_PCT_THRESHOLD)
        below_pct = pct_ok and ((cum_exp - cum_actual) / cum_exp > BASE_OUTLIER_PCT_THRESHOLD)

        if rule.trigger_mode == "and":
            is_above = above_band and above_pct
            is_below = below_band and below_pct
        else:
            is_above = above_band or above_pct
            is_below = below_band or below_pct

        if is_above:
            consec_above += 1
            consec_below = 0
        elif is_below:
            consec_below += 1
            consec_above = 0
        else:
            consec_above = 0
            consec_below = 0

        streak = max(consec_above, consec_below)
        if rule.soft_note_consecutive_hours is not None and soft_note_hour is None and streak >= rule.soft_note_consecutive_hours:
            soft_note_hour = h  # soft note ONLY — NEVER modifies plan!

        if alert_hour is None and streak >= rule.alert_consecutive_hours:
            alert_hour = h
            alert_dir = "above" if consec_above >= rule.alert_consecutive_hours else "below"
            # Compute bounded shrunk correction AT the alert hour (for rest of day h+1..21)
            raw_ratio = (cum_actual / cum_exp) if cum_exp > 0 else 1.0
            k = BASE_SHRINKAGE_PRIOR_SHARE
            unclipped = (cum_share * raw_ratio + k * 1.0) / (cum_share + k)
            mult = max(BASE_CORRECTION_MIN, min(BASE_CORRECTION_MAX, unclipped))
            morn_rem_at_alert = max(0.0, day_p50 - cum_exp)
            corr_rem_at_alert = morn_rem_at_alert * mult
            actual_rem_at_alert = sum(hour_units.get(hh, 0.0) for hh in hours if hh > h)

    return {
        "soft_note_triggered": soft_note_hour is not None,
        "soft_note_clock": f"{soft_note_hour + 1:02d}:00" if soft_note_hour is not None else None,
        "alerted": alert_hour is not None,
        "alert_dir": alert_dir,
        "alert_completed_hour": alert_hour,
        "alert_clock_hour": (alert_hour + 1) if alert_hour is not None else None,  # completed hour 13 -> alert at 14:00
        "morn_rem_at_alert": morn_rem_at_alert,
        "corr_rem_at_alert": corr_rem_at_alert,
        "actual_rem_at_alert": actual_rem_at_alert,
    }


def _clock_str(avg_clock_hour: float | None) -> str | None:
    if avg_clock_hour is None:
        return None
    hh = int(avg_clock_hour)
    mm = int(round((avg_clock_hour - hh) * 60))
    if mm == 60:
        hh += 1
        mm = 0
    return f"{hh:02d}:{mm:02d}"


def _generate_seed_days(
    *,
    seed: int,
    day_p50: float,
    rel_day_sd: float,
    curve: dict[int, float],
    hours: list[int],
) -> dict[str, list[dict[int, float]]]:
    """Generate identical day pools for a seed so ALL 4 candidate rules see the EXACT same draws!"""
    rng = np.random.default_rng(int(seed))
    pools: dict[str, list[dict[int, float]]] = {}

    def _draw_normal() -> dict[int, float]:
        td = max(0.0, day_p50 * (1.0 + float(rng.normal(0.0, rel_day_sd))))
        return {h: _sample_overdispersed_poisson(rng, td * float(curve[h]), BASE_OVERDISPERSION_PHI) for h in hours}

    pools["normal"] = [_draw_normal() for _ in range(N_NORMAL_DAYS)]
    for mult in POWER_MULTIPLIERS:
        td = max(0.0, day_p50 * mult)
        pools[f"mult_{mult:.1f}"] = [
            {h: _sample_overdispersed_poisson(rng, td * float(curve[h]), BASE_OVERDISPERSION_PHI) for h in hours}
            for _ in range(N_SCENARIO_DAYS)
        ]

    # Non-persistent transient shock pools: 3h morning rush (1.50x) or rain (0.55x), then back to 1.00x normal
    shock_set = set(TRANSIENT_SHOCK_HOURS)
    for name, s_mult in (("transient_rush_1.50", TRANSIENT_RUSH_MULTIPLIER), ("transient_rain_0.55", TRANSIENT_RAIN_MULTIPLIER)):
        days = []
        for _ in range(N_SCENARIO_DAYS):
            days.append({
                h: _sample_overdispersed_poisson(
                    rng,
                    day_p50 * (s_mult if h in shock_set else 1.0) * float(curve[h]),
                    BASE_OVERDISPERSION_PHI,
                )
                for h in hours
            })
        pools[name] = days
    return pools


def _summarize_rule_pool(
    *,
    rule: CandidateRule,
    days: list[dict[int, float]],
    day_p50: float,
    day_p10: float,
    day_p90: float,
    curve: dict[int, float],
    hours: list[int],
    eval_after_hour: int = 15,  # 16:00 checkpoint for all-days rest-of-day comparison
) -> dict[str, Any]:
    alerts = 0
    soft_notes = 0
    clock_hours: list[int] = []
    # Trigger-time error (only days where an alert fired before closing)
    trig_a, trig_m, trig_c = [], [], []
    # Fixed-hour (16:00) rest-of-day error across ALL days (untriggered days keep morning plan!)
    fix_a, fix_m, fix_c = [], [], []
    hurt_count = 0
    alerted_with_rem = 0

    for hu in days:
        r = _eval_rule_on_day(
            rule=rule, day_p50=day_p50, day_p10=day_p10, day_p90=day_p90,
            hour_units=hu, curve=curve, hours=hours,
        )
        if r["soft_note_triggered"]:
            soft_notes += 1
        if r["alerted"]:
            alerts += 1
            clock_hours.append(int(r["alert_clock_hour"]))
            if r["completed_hour_rem_check"] if False else (int(r["alert_completed_hour"]) < hours[-1]):
                a_rem = float(r["actual_rem_at_alert"])
                m_rem = float(r["morn_rem_at_alert"])
                c_rem = float(r["corr_rem_at_alert"])
                trig_a.append(a_rem)
                trig_m.append(m_rem)
                trig_c.append(c_rem)
                alerted_with_rem += 1
                if abs(a_rem - c_rem) > abs(a_rem - m_rem) + 1e-6:
                    hurt_count += 1

        # Fixed 16:00 checkpoint (after completed hour 15) across ALL days
        cum_s = sum(curve[h] for h in hours if h <= eval_after_hour)
        cum_a = sum(hu[h] for h in hours if h <= eval_after_hour)
        cum_e = day_p50 * cum_s
        rem_a = sum(hu[h] for h in hours if h > eval_after_hour)
        rem_m = max(0.0, day_p50 - cum_e)
        if r["alerted"] and int(r["alert_completed_hour"]) <= eval_after_hour:
            k = BASE_SHRINKAGE_PRIOR_SHARE
            mult = max(BASE_CORRECTION_MIN, min(BASE_CORRECTION_MAX, (cum_s * (cum_a / cum_e) + k) / (cum_s + k)))
            rem_c = rem_m * mult
        else:
            rem_c = rem_m
        fix_a.append(rem_a)
        fix_m.append(rem_m)
        fix_c.append(rem_c)

    def _mw(a_list: list[float], p_list: list[float]) -> tuple[float | None, float | None]:
        if not a_list:
            return None, None
        a = np.array(a_list, dtype=float)
        p = np.array(p_list, dtype=float)
        mae = round(float(np.mean(np.abs(a - p))), 2)
        den = float(np.sum(np.abs(a)))
        wape = round(100.0 * float(np.sum(np.abs(a - p))) / den, 2) if den > 0 else None
        return mae, wape

    t_mae_m, t_wape_m = _mw(trig_a, trig_m)
    t_mae_c, t_wape_c = _mw(trig_a, trig_c)
    f_mae_m, f_wape_m = _mw(fix_a, fix_m)
    f_mae_c, f_wape_c = _mw(fix_a, fix_c)
    n = len(days)
    alerts_per_100 = round(100.0 * alerts / max(1, n), 2)
    mean_clk = float(np.mean(clock_hours)) if clock_hours else None
    med_clk = float(np.median(clock_hours)) if clock_hours else None

    return {
        "n_days": n,
        "alerts": alerts,
        "alerts_per_100_days": alerts_per_100,
        "alerts_per_week": round(alerts_per_100 * 7.0 / 100.0, 2),
        "soft_notes_per_100_days": round(100.0 * soft_notes / max(1, n), 2),
        "detection_rate_pct": round(100.0 * alerts / max(1, n), 1),
        "mean_alert_clock": _clock_str(mean_clk),
        "median_alert_clock": _clock_str(med_clk),
        "alerted_with_remaining_hours": alerted_with_rem,
        "correction_hurt_count_at_alert": hurt_count,
        "correction_hurt_pct_of_alerted": round(100.0 * hurt_count / alerted_with_rem, 1) if alerted_with_rem else 0.0,
        "correction_hurt_pct_of_all_days": round(100.0 * hurt_count / max(1, n), 1),
        "at_alert_hour_morn_mae": t_mae_m,
        "at_alert_hour_morn_wape_pct": t_wape_m,
        "at_alert_hour_corr_mae": t_mae_c,
        "at_alert_hour_corr_wape_pct": t_wape_c,
        "all_days_1600_morn_mae": f_mae_m,
        "all_days_1600_morn_wape_pct": f_wape_m,
        "all_days_1600_corr_mae": f_mae_c,
        "all_days_1600_corr_wape_pct": f_wape_c,
        "all_days_1600_wape_reduction_pp": round((f_wape_m - f_wape_c), 2) if (f_wape_m is not None and f_wape_c is not None) else 0.0,
        "all_days_1600_mae_reduction": round((f_mae_m - f_mae_c), 2) if (f_mae_m is not None and f_mae_c is not None) else 0.0,
    }


def run_seed(seed: int) -> dict[str, Any]:
    curve = default_assumed_curve()
    hours = list(range(DEFAULT_CONFIG.service_open_hour, DEFAULT_CONFIG.service_close_hour))
    mean_p50, rel_day_sd, rel_half_band = _measure_day_error_params()
    day_p50 = round(mean_p50, 1)
    day_p10 = round(max(0.0, mean_p50 * (1.0 - rel_half_band)), 1)
    day_p90 = round(mean_p50 * (1.0 + rel_half_band), 1)
    pools = _generate_seed_days(seed=seed, day_p50=day_p50, rel_day_sd=rel_day_sd, curve=curve, hours=hours)

    rules_out = {}
    for rule in CANDIDATE_RULES:
        normal = _summarize_rule_pool(rule=rule, days=pools["normal"], day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, curve=curve, hours=hours)
        power = {}
        for m in POWER_MULTIPLIERS:
            power[f"{m:.1f}"] = _summarize_rule_pool(
                rule=rule, days=pools[f"mult_{m:.1f}"], day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, curve=curve, hours=hours
            )
        t_rush = _summarize_rule_pool(rule=rule, days=pools["transient_rush_1.50"], day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, curve=curve, hours=hours)
        t_rain = _summarize_rule_pool(rule=rule, days=pools["transient_rain_0.55"], day_p50=day_p50, day_p10=day_p10, day_p90=day_p90, curve=curve, hours=hours)

        # Primary pre-registered objective: mean WAPE reduction (pp) across persistent anomalies (0.7,0.8,1.2,1.3)
        # MINUS mean WAPE increase (pp) on transient shock days (rush + rain)
        pers_wape_gain = float(np.mean([power[f"{m:.1f}"]["all_days_1600_wape_reduction_pp"] for m in PERSISTENT_ANOMALY_MULTIPLIERS]))
        trans_wape_loss = float(np.mean([
            -(t_rush["all_days_1600_wape_reduction_pp"]),
            -(t_rain["all_days_1600_wape_reduction_pp"]),
        ]))
        composite = round(pers_wape_gain - max(0.0, trans_wape_loss), 2)
        within_budget = normal["alerts_per_100_days"] <= MAX_ALERTS_PER_100_NORMAL_DAYS

        rules_out[rule.rule_id] = {
            "rule": rule.to_dict(),
            "within_alert_budget": within_budget,
            "persistent_mean_wape_gain_pp": round(pers_wape_gain, 2),
            "transient_mean_wape_loss_pp": round(trans_wape_loss, 2),
            "composite_objective_pp": composite,
            "normal_days": normal,
            "power_curve": power,
            "transient_rush_150": t_rush,
            "transient_rain_055": t_rain,
        }

    return {"seed": seed, "rules": rules_out}


def main() -> None:
    res_a = run_seed(SEED_A_CALIBRATE)
    res_b = run_seed(SEED_B_HOLDOUT)
    res_c = run_seed(SEED_C_NEW_HOLDOUT)

    # Select winner strictly on Seed A among rules meeting alert budget <= 7.0 / 100 normal days
    eligible = [(rid, r["composite_objective_pp"]) for rid, r in res_a["rules"].items() if r["within_alert_budget"]]
    if eligible:
        winner_id = max(eligible, key=lambda x: x[1])[0]
    else:
        winner_id = min(res_a["rules"].items(), key=lambda kv: kv[1]["normal_days"]["alerts_per_100_days"])[0]

    payload = {
        "preregistered_commit": "7c57700",
        "alert_budget_max_per_100_normal_days": MAX_ALERTS_PER_100_NORMAL_DAYS,
        "alert_budget_per_week_per_outlet": round(MAX_ALERTS_PER_100_NORMAL_DAYS * 7.0 / 100.0, 2),
        "selected_on_seed_a": winner_id,
        "selection_note": "Winner chosen strictly on Seed A (101) among rules within alert budget; NEVER tuned after seeing Seed B (202) or Seed C (303).",
        "seed_a_calibrate": res_a,
        "seed_b_holdout": res_b,
        "seed_c_new_holdout": res_c,
        "honesty_note": (
            "Detector noise model is the simulation's own (empirical backtest day-error SD + overdispersed Poisson hourly counts "
            "around assumed curve), so false-alarm and delay figures are BEST-CASE. Zero real QR orders have been tested."
        ),
    }
    out_path = config.PROJECT_ROOT / "reports" / "intraday" / "preregistered_comparison.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {out_path}")
    print(f"SELECTED ON SEED A ({SEED_A_CALIBRATE}): {winner_id}\n")
    for s_label, s_obj in (("SEED A (101)", res_a), ("SEED B (202)", res_b), ("SEED C (303)", res_c)):
        print(f"=== {s_label} ===")
        print("  Rule                | Norm/100 (wk) | Soft/100 | Budget | PersWAPE+ | TransLoss | Comp  | RushHurt% | RainHurt%")
        for rid, r in s_obj["rules"].items():
            nd = r["normal_days"]
            tr = r["transient_rush_150"]
            tn = r["transient_rain_055"]
            print(
                f"  {rid:19s} | {nd['alerts_per_100_days']:5.1f} ({nd['alerts_per_week']:4.2f}) | "
                f"{nd['soft_notes_per_100_days']:8.1f} | {str(r['within_alert_budget']):6s} | "
                f"{r['persistent_mean_wape_gain_pp']:+9.2f} | {r['transient_mean_wape_loss_pp']:+9.2f} | "
                f"{r['composite_objective_pp']:+5.2f} | {tr['correction_hurt_pct_of_all_days']:8.1f}% | {tn['correction_hurt_pct_of_all_days']:8.1f}%"
            )


if __name__ == "__main__":
    main()
