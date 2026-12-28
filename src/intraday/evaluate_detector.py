r"""Measure Intraday Replan outlier detector false-alarm rate and detection delay.

Zero tuning: uses the EXACT frozen ``DEFAULT_CONFIG`` from ``src/intraday/config.py``.
Simulates realistic normal days using:
  - day-level forecast error measured from ``data/processed/recursive_forecast_backtest.csv``
  - hourly overdispersed Poisson count noise across service hours (10:00–22:00)
Then reports detection rate and delay (hours) on ``busy_day`` (+45%) and ``slow_day`` (-40%).

Usage:
    .\venv\Scripts\python.exe -m src.intraday.evaluate_detector
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from src import config
from src.intraday.config import DEFAULT_CONFIG, IntradayConfig, default_assumed_curve
from src.intraday.hourly import evaluate_intraday_series
from src.io_utils import read_csv_safe


def _measure_day_error_params() -> tuple[float, float, float]:
    """Measure typical outlet-day P50 level and relative error SD from the real backtest CSV."""
    bt = read_csv_safe(config.PROCESSED_DATA_DIR / "recursive_forecast_backtest.csv")
    bt["p10"] = bt["p10"].astype(float)
    bt["p50"] = bt["p50"].astype(float)
    bt["p90"] = bt["p90"].astype(float)
    bt["demand_quantity"] = bt["demand_quantity"].astype(float)
    daily = bt.groupby(["origin", "date", "outlet_id"], as_index=False)[["p10", "p50", "p90", "demand_quantity"]].sum()
    mean_p50 = float(daily["p50"].mean())
    rel_err = (daily["demand_quantity"] - daily["p50"]) / np.maximum(1.0, daily["p50"])
    rel_sd = float(np.std(rel_err, ddof=1))
    rel_half_band = float(np.mean((daily["p90"] - daily["p10"]) / (2.0 * np.maximum(1.0, daily["p50"]))))
    return mean_p50, rel_sd, rel_half_band


def _sample_overdispersed_poisson(rng: np.random.Generator, mu: float, phi: float) -> float:
    """Negative-binomial draw with mean ``mu`` and variance ``phi * mu`` (falls back to Poisson when phi <= 1)."""
    if mu <= 0:
        return 0.0
    if phi <= 1.0 + 1e-9:
        return float(rng.poisson(mu))
    # Gamma-Poisson mixture: Gamma(shape=r, scale=theta) with mean=mu, var=mu + mu^2/r = phi*mu => r = mu/(phi-1)
    r = mu / (phi - 1.0)
    lam = rng.gamma(shape=r, scale=(phi - 1.0))
    return float(rng.poisson(max(0.0, lam)))


def run_detector_evaluation(
    *,
    n_normal_days: int = 1000,
    n_scenario_days: int = 200,
    seed: int = 42,
    cfg: IntradayConfig = DEFAULT_CONFIG,
    output_path: Path | None = None,
) -> dict[str, Any]:
    rng = np.random.default_rng(int(seed))
    curve = default_assumed_curve()
    hours = list(range(cfg.service_open_hour, cfg.service_close_hour))
    mean_p50, rel_day_sd, rel_half_band = _measure_day_error_params()

    day_p50 = round(mean_p50, 1)
    day_p10 = round(max(0.0, mean_p50 * (1.0 - rel_half_band)), 1)
    day_p90 = round(mean_p50 * (1.0 + rel_half_band), 1)

    def _sim_batch(n_days: int, shock_mult: float | None) -> dict[str, Any]:
        alarms = 0
        alarms_above = 0
        alarms_below = 0
        delays_completed_hours: list[int] = []
        for _ in range(n_days):
            if shock_mult is None:
                # Normal day: realistic day-level forecast error from backtest (zero mean shift to isolate FPR)
                true_day = max(0.0, day_p50 * (1.0 + float(rng.normal(0.0, rel_day_sd))))
            else:
                # Scenario day: multiplicative demand shift + normal day-level noise
                true_day = max(0.0, day_p50 * shock_mult)
            hour_units = {
                h: _sample_overdispersed_poisson(rng, true_day * float(curve[h]), cfg.overdispersion_phi)
                for h in hours
            }
            res = evaluate_intraday_series(
                day_p50=day_p50,
                day_p10=day_p10,
                day_p90=day_p90,
                hour_units=hour_units,
                order_count=max(10, int(sum(hour_units.values()) / 2.5)),
                curve=curve,
                last_completed_hour=hours[-1],
                cfg=cfg,
            )
            if res["is_outlier"]:
                alarms += 1
                if res["outlier_direction"] == "above":
                    alarms_above += 1
                else:
                    alarms_below += 1
                if res["flagged_at_hour"] is not None:
                    delays_completed_hours.append(int(res["flagged_at_hour"]) - cfg.service_open_hour + 1)

        return {
            "days": n_days,
            "alarms": alarms,
            "alarms_per_100_days": round(100.0 * alarms / max(1, n_days), 2),
            "alarms_above": alarms_above,
            "alarms_below": alarms_below,
            "detection_rate_pct": round(100.0 * alarms / max(1, n_days), 1),
            "mean_delay_completed_hours": round(float(np.mean(delays_completed_hours)), 2) if delays_completed_hours else None,
            "median_delay_completed_hours": round(float(np.median(delays_completed_hours)), 2) if delays_completed_hours else None,
        }

    normal = _sim_batch(n_normal_days, None)
    busy = _sim_batch(n_scenario_days, cfg.demo_busy_multiplier)
    slow = _sim_batch(n_scenario_days, cfg.demo_slow_multiplier)

    report = {
        "is_synthetic_simulation": True,
        "seed": int(seed),
        "config": cfg.to_dict(),
        "day_model_from_backtest": {
            "mean_outlet_day_p50": day_p50,
            "day_p10": day_p10,
            "day_p90": day_p90,
            "empirical_rel_error_sd": round(rel_day_sd, 4),
            "empirical_rel_half_band_80": round(rel_half_band, 4),
        },
        "normal_days_fpr": normal,
        "busy_day_detection": busy,
        "slow_day_detection": slow,
        "honesty_note": (
            "Simulated evaluation using frozen config (NO tuning). Day-level error comes from the 2024–2025 "
            "backtest CSV; hourly counts use overdispersed Poisson noise around the assumed curve. "
            "Nowcast accuracy cannot be validated until real hourly data exists."
        ),
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    out_file = config.PROJECT_ROOT / "reports" / "intraday" / "detector_eval.json"
    res = run_detector_evaluation(output_path=out_file)
    print(json.dumps(res, indent=2))
