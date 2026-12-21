"""Frozen Stage 4 optimization and recommendation configuration.

COMMITTED BEFORE WRITING OR RUNNING ANY OPTIMIZATION CODE.
Do NOT modify these parameters after seeing optimization or policy-comparison results.
If a technical change is unavoidable, log the old value, new value, and reason in PROGRESS.md
and report both runs.
"""

from __future__ import annotations

from src.config import RANDOM_SEED
from src.inventory.warmup_config import (
    MAX_CYCLE_SHELF_LIFE_FRAC,
    TARGET_CYCLE_DAYS_BY_PERISH,
)

# Reproducibility seed (shared across project).
DEFAULT_SEED: int = RANDOM_SEED
HORIZON_DAYS: int = 7

# --- Economic cost parameters (synthetic INR assumptions) ---
# Unit stock-out penalty derived strictly from pre-existing menu regular prices
# (median pre-December or raw master list prices) and recipes.csv ingredient costs:
#
#   For each dish d using ingredient i:
#     dish_ing_cost_d = sum_j (qty_{d,j} * unit_cost_j)
#     contrib_margin_d = regular_price_d - dish_ing_cost_d
#     attributed_penalty_{d,i} = (contrib_margin_d * (cost_{d,i} / dish_ing_cost_d)) / qty_{d,i}
#                              = unit_cost_i * (contrib_margin_d / dish_ing_cost_d)
#   penalty_per_unit_i = max(unit_cost_i, mean_{d uses i}(attributed_penalty_{d,i}))
#
# Cost-share weighting guarantees sum_i (qty_{d,i} * penalty_{d,i}) == contrib_margin_d
# for every dish (no double-counting across shared ingredients).
STOCKOUT_PENALTY_METHOD: str = "cost_share_weighted_margin"
STOCKOUT_PENALTY_MIN_COST_MULT: float = 1.0
STOCKOUT_PENALTY_SENSITIVITY_MULTS: tuple[float, ...] = (0.5, 1.0, 2.0)

# Daily inventory holding cost rate (fraction of ingredient unit_cost per unit per day).
# Annualized ~18.25% carrying cost (cold storage, working capital, shrinkage risk).
HOLDING_COST_RATE_PER_DAY: float = 0.005

# Expiry waste cost equals 1.0x ingredient unit_cost (full sunk purchase loss).
EXPIRY_WASTE_COST_MULT: float = 1.0

# --- Action trigger thresholds ---
TRIGGER_STOCKOUT_PROB: float = 0.20          # Matches policy_parameters.stockout_risk_alert_threshold
TRIGGER_MIN_SHORTAGE_QTY: float = 0.50       # Avoid trivial sub-0.5 kg/L POs/transfers
CONSERVATIVE_DONOR_QUANTILE: str = "p90"     # Donor must protect its own p90 forecast + safety stock

# --- Donor & transfer rules (aligned with policy_parameters table) ---
MIN_DONOR_COVER_DAYS_AFTER_TRANSFER: float = 2.5
MAX_TRANSFER_SHARE_OF_SURPLUS: float = 0.60
EXPIRY_BUFFER_DAYS: int = 2                  # Min remaining days to transfer batch safely
MIN_TRANSFER_QTY: float = 1.0                # Avoid uneconomical tiny transfers
MAX_TRANSFER_COST_TO_PENALTY_RATIO: float = 0.90  # Transfer only if cost/unit < 90% of penalty/unit

# --- Supplier scoring weights (must sum to 1.0; lower weighted score = better) ---
SUPPLIER_SCORE_WEIGHTS: dict[str, float] = {
    "landed_cost": 0.40,
    "lead_time_vs_stockout": 0.30,
    "reliability": 0.20,
    "capacity_and_moq_fit": 0.10,
}

# Target order coverage for recommended replenishment POs (days beyond deficit):
# Same frozen cycle coverage as the warm-up (s, S) policy!
BASELINE_TARGET_CYCLE_DAYS_BY_PERISH: dict[str, float] = dict(TARGET_CYCLE_DAYS_BY_PERISH)
BASELINE_MAX_CYCLE_SHELF_LIFE_FRAC: float = MAX_CYCLE_SHELF_LIFE_FRAC

# --- Near-expiry & promotion assumptions (CLEARLY LABELLED SIMULATED!) ---
NEAR_EXPIRY_ALERT_DAYS: int = 2              # Batches expiring within <= 2 days
PROMO_MIN_SURPLUS_QTY: float = 2.0           # Min at-risk qty to consider promoting
PROMO_DEFAULT_DISCOUNT_PCT: float = 15.0     # Must be <= policy_parameters.max_promo_discount_pct (25%)
PROMO_SIMULATED_UPLIFT_FRACTION: float = 0.30  # SIMULATED assumption: +30% servings demand uplift
PROMO_MARKETING_COST_PER_EVENT_INR: float = 250.0  # SIMULATED fixed promo setup/signage cost

# --- Evaluation Monte Carlo draws (CRN across all 3 policies) ---
EVAL_N_SIMS: int = 500
EVAL_SEED: int = RANDOM_SEED
