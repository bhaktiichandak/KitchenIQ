"""Frozen configuration for Phase 2 Uncertainty-Aware Planning.

COMMITTED ALONE BEFORE RUNNING ANY EVALUATION ON ORIGINS 26–50.
Do NOT edit these values after seeing evaluation results.

CALIBRATION PROCEDURE (Origins 1–25 ONLY: 2026-01-04 .. 2026-06-21, 21,875 rows):
- Rule: each label ('high', 'medium', 'low') gets >= 15% of rows (tertiles give ~33.3% each).
- Features (strictly causal, zero leakage; drift_fallback EXCLUDED because it cannot be
  reproduced per historical 2026 origin):
    * rel_width = (p90 - p10) / max(p50, 1.0)
    * recent_wape_pct = trailing 28-day realized WAPE% for (outlet_id, menu_item_id)
      strictly before origin (date < origin), falling back to global trailing WAPE or
      med_recent_wape_pct when no prior 2026 rows exist.
    * uncertainty_score = 0.5 * (rel_width / med_rel_width)
                        + 0.5 * (recent_wape_pct / med_recent_wape_pct)
- Cutoffs frozen at the 33.333rd and 66.667th percentiles of uncertainty_score on origins 1–25.

EXACT SHELF-LIFE CAP FORMULA:
- For dish m with recipe ingredients R(m): L_m = min_{k in R(m)} shelf_life_days_k (days).
- Raw-ingredient shelf-life cap on a single day's prep of dish m:
    shelf_life_cap_qty = L_m * p50_{m,t}
- Evaluated both WITH and WITHOUT this cap in reports/uncertainty/phase2_eval.json.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class UncertaintyConfig:
    # Disjoint out-of-sample evaluation source (NEVER Dec 2025 recursive_forecast_backtest.csv)
    eval_csv_relpath: str = "data/extended/synthetic/backtest_2026_daily.csv"
    calibration_origin_count: int = 25   # origins 1..25 (2026-01-04 .. 2026-06-21)
    holdout_origin_start_idx: int = 25   # origins 26..50 (2026-06-28 .. 2026-12-13)

    # Confidence label parameters (frozen strictly from origins 1..25 tertiles)
    min_p50_denom: float = 1.0
    rolling_wape_window_days: int = 28
    weight_rel_width: float = 0.50
    weight_recent_wape: float = 0.50
    med_rel_width: float = 0.682085
    med_recent_wape_pct: float = 24.462456
    high_max_score: float = 0.905879
    low_min_score: float = 1.130726

    # Label usefulness guardrails (report plainly if violated; do NOT re-tune)
    max_single_label_share_pct: float = 70.0
    min_single_label_share_pct: float = 10.0

    # Critical-ratio (newsvendor) parameters — strict clipping, ZERO extrapolation
    min_quantile: float = 0.10
    max_quantile: float = 0.90
    default_salvage_fraction: float = 0.0

    # Fixed buffer baselines to compare alongside current app rule (P50)
    fixed_buffer_quantiles: tuple[float, ...] = (0.50, 0.60, 0.70, 0.80)

    # Bootstrap CI settings (paired per-origin differences across origins)
    bootstrap_n_resamples: int = 2000
    bootstrap_seed: int = 42
    bootstrap_ci_level: float = 0.95

    # Pre-registered secondary sensitivity grid
    sensitivity_salvage_fractions: tuple[float, ...] = (0.0, 0.25, 0.50)
    sensitivity_price_multipliers: tuple[float, ...] = (0.80, 1.00, 1.20)
    sensitivity_cost_multipliers: tuple[float, ...] = (0.80, 1.00, 1.20)

    # Known empirical coverage of 2026 continuation (for honest P90 under-coverage caveat)
    known_2026_p10_p90_coverage_pct: float = 69.08

    # Live-only drift note: NOT part of evaluated label!
    drift_overlay_evaluated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_UNCERTAINTY_CONFIG = UncertaintyConfig()
