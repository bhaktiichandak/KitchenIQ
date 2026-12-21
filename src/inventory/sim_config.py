"""Centralized configuration for Stage 2 synthetic inventory and supplier simulation.

All operational assumptions (shelf lives, supplier prices, fictional coordinates,
scenario mix, policy parameters) are synthetic stress-test design choices.
Nothing here is tuned to optimize downstream results, and no parameter uses
post-origin forecasts or realized future demand.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config import FORECAST_ORIGINS, RANDOM_SEED

# Historical consumption lookback used strictly at/before each forecast origin.
CONSUMPTION_LOOKBACK_DAYS: int = 28

# Snapshot origins anchored to the recursive backtest (historical replay only).
SNAPSHOT_ORIGINS: tuple[str, ...] = FORECAST_ORIGINS

# Stress-test scenario mix (must sum to 1.0).
SCENARIO_PROBABILITIES: dict[str, float] = {
    "normal": 0.64,
    "shortage_prone": 0.10,
    "excess": 0.10,
    "near_expiry": 0.08,
    "delayed_delivery": 0.08,
}

# Tolerance used when validating realized scenario mix against configured probabilities.
SCENARIO_MIX_TOLERANCE: float = 0.05

# Opening stock days-of-cover distributions (uniform [low, high]) per scenario type.
# Drawn strictly BEFORE inspecting any post-origin data.
COVER_DAYS_BY_SCENARIO: dict[str, tuple[float, float]] = {
    "normal": (3.5, 6.0),
    "shortage_prone": (0.6, 1.8),
    "excess": (8.5, 13.0),
    "near_expiry": (3.5, 6.0),
    "delayed_delivery": (1.8, 3.2),
}

# Fraction of available stock reserved for same-day kitchen prep / catering orders.
RESERVED_FRACTION_RANGE: tuple[float, float] = (0.04, 0.14)

# Small historical wastage fraction recorded on batches as of snapshot date.
WASTAGE_FRACTION_RANGE: tuple[float, float] = (0.00, 0.03)

# Cap shelf life of the oldest batch when scenario_type == "near_expiry" (days left at snapshot).
NEAR_EXPIRY_DAYS_LEFT_RANGE: tuple[int, int] = (1, 2)

# Single-source ingredients (exactly 1 supplier to introduce single-source risk).
SINGLE_SOURCE_INGREDIENTS: frozenset[str] = frozenset(
    {"ING007", "ING013", "ING021", "ING022", "ING030"}
)

# Storage category capacity buffer factor over peak pre-origin baseline demand.
# Sized strictly from earliest snapshot origin (2025-11-30) 28-day history.
CAPACITY_DAYS_MULTIPLIER: dict[str, float] = {
    "chilled": 18.0,
    "frozen": 24.0,
    "ambient": 32.0,
}

# Minimum floor capacity per (outlet, storage_category) for safety when baseline is tiny.
MIN_CATEGORY_CAPACITY: dict[str, float] = {
    "chilled": 500.0,
    "frozen": 200.0,
    "ambient": 800.0,
}

# Per-ingredient max storage capacity expressed as days of pre-origin daily consumption
# (plus an absolute floor so zero-consumption seasonal items remain valid).
ITEM_MAX_CAPACITY_DAYS: dict[str, float] = {
    "chilled": 16.0,
    "frozen": 22.0,
    "ambient": 30.0,
}
ITEM_MIN_CAPACITY_QTY: float = 10.0

# Fictional Nagpur outlet coordinates for deterministic transfer distance computation.
# Coordinates are fictional approximations for simulation only.
FICTIONAL_OUTLET_COORDS: dict[str, tuple[float, float]] = {
    "OUT01": (21.1430, 79.0600),  # Dharampeth
    "OUT02": (21.1466, 79.0882),  # Sitabuldi
    "OUT03": (21.1610, 79.0805),  # Sadar
    "OUT04": (21.0990, 79.0670),  # Manish Nagar
    "OUT05": (21.1060, 78.9850),  # Hingna
}

# Transfer cost parameters (fictional INR costs).
TRANSFER_FIXED_COST_INR: float = 150.0
TRANSFER_COLD_CHAIN_SURCHARGE_INR: float = 100.0
TRANSFER_COST_PER_KM_PER_UNIT_INR: float = 0.65
TRANSFER_BASE_HANDLING_PER_UNIT_INR: float = 2.0
TRANSFER_SAME_DAY_KM_THRESHOLD: float = 7.0


@dataclass(frozen=True)
class IngredientSpec:
    """Synthetic storage and cost specification for one ingredient."""

    storage_category: str  # 'ambient' | 'chilled' | 'frozen'
    shelf_life_days: int
    perishability_class: str  # 'high' | 'medium' | 'low'
    unit_cost_inr: float
    pack_size: float
    min_order_qty: float


# Illustrative synthetic specifications for all 31 ingredients (INR per kg or L).
INGREDIENT_SPECS: dict[str, IngredientSpec] = {
    "ING001": IngredientSpec("chilled", 7, "high", 90.0, 2.0, 4.0),       # Bell pepper
    "ING002": IngredientSpec("ambient", 180, "low", 140.0, 5.0, 10.0),    # Black lentils
    "ING003": IngredientSpec("chilled", 45, "medium", 520.0, 1.0, 4.0),   # Butter
    "ING004": IngredientSpec("chilled", 10, "high", 45.0, 5.0, 10.0),     # Cabbage
    "ING005": IngredientSpec("chilled", 14, "medium", 55.0, 5.0, 10.0),   # Carrot
    "ING006": IngredientSpec("frozen", 30, "high", 260.0, 5.0, 10.0),     # Chicken
    "ING007": IngredientSpec("ambient", 180, "low", 850.0, 1.0, 2.0),     # Coffee (single-source)
    "ING008": IngredientSpec("ambient", 180, "low", 65.0, 5.0, 5.0),      # Corn flour
    "ING009": IngredientSpec("chilled", 10, "high", 280.0, 1.0, 4.0),     # Cream (L)
    "ING010": IngredientSpec("ambient", 240, "low", 480.0, 1.0, 2.0),     # Cumin
    "ING011": IngredientSpec("ambient", 180, "low", 160.0, 5.0, 5.0),     # Kidney beans
    "ING012": IngredientSpec("chilled", 4, "high", 62.0, 5.0, 10.0),      # Milk (L)
    "ING013": IngredientSpec("ambient", 180, "low", 420.0, 2.0, 4.0),     # Milk powder (single-source)
    "ING014": IngredientSpec("ambient", 120, "low", 110.0, 5.0, 10.0),    # Noodles
    "ING015": IngredientSpec("ambient", 180, "low", 145.0, 5.0, 10.0),    # Oil (L)
    "ING016": IngredientSpec("ambient", 25, "medium", 42.0, 10.0, 20.0),  # Onion
    "ING017": IngredientSpec("chilled", 6, "high", 380.0, 2.0, 6.0),      # Paneer
    "ING018": IngredientSpec("frozen", 90, "medium", 110.0, 2.0, 6.0),    # Peas
    "ING019": IngredientSpec("ambient", 30, "medium", 32.0, 10.0, 20.0),  # Potato
    "ING020": IngredientSpec("ambient", 240, "low", 95.0, 10.0, 20.0),    # Rice
    "ING021": IngredientSpec("ambient", 180, "low", 190.0, 1.0, 3.0),     # Soy sauce (L, single-source)
    "ING022": IngredientSpec("ambient", 180, "low", 620.0, 1.0, 2.0),     # Spice mix (single-source)
    "ING023": IngredientSpec("ambient", 300, "low", 46.0, 5.0, 15.0),     # Sugar
    "ING024": IngredientSpec("ambient", 240, "low", 450.0, 1.0, 2.0),     # Tea
    "ING025": IngredientSpec("chilled", 6, "high", 48.0, 5.0, 10.0),      # Tomato
    "ING026": IngredientSpec("ambient", 180, "low", 155.0, 5.0, 10.0),    # Toor dal
    "ING027": IngredientSpec("ambient", 180, "low", 145.0, 5.0, 10.0),    # Urad dal
    "ING028": IngredientSpec("ambient", 365, "low", 10.0, 20.0, 40.0),    # Water (L)
    "ING029": IngredientSpec("ambient", 150, "low", 44.0, 10.0, 20.0),    # Wheat flour
    "ING030": IngredientSpec("ambient", 90, "medium", 750.0, 0.5, 1.0),   # Yeast (single-source)
    "ING031": IngredientSpec("chilled", 7, "high", 85.0, 2.0, 6.0),       # Yogurt
}

# Fictional suppliers (no real companies or contact info).
SUPPLIER_CATALOG: list[dict[str, object]] = [
    {
        "supplier_id": "SUP01",
        "supplier_name": "Vidarbha Fresh Farms (Synthetic)",
        "city": "Nagpur",
        "cold_chain_capable": 1,
        "reliability": 0.92,
        "payment_terms_days": 14,
        "delivery_days_of_week": "Mon,Tue,Wed,Thu,Fri,Sat",
        "lead_time_days_mean": 1.0,
        "lead_time_days_sd": 0.3,
        "ingredients": ["ING001", "ING004", "ING005", "ING016", "ING019", "ING025"],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP02",
        "supplier_name": "Deccan Dairy Cooperative (Synthetic)",
        "city": "Nagpur",
        "cold_chain_capable": 1,
        "reliability": 0.95,
        "payment_terms_days": 7,
        "delivery_days_of_week": "Mon,Tue,Wed,Thu,Fri,Sat,Sun",
        "lead_time_days_mean": 1.0,
        "lead_time_days_sd": 0.25,
        "ingredients": ["ING003", "ING009", "ING012", "ING017", "ING031"],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP03",
        "supplier_name": "Central India Grains & Staples (Synthetic)",
        "city": "Nagpur",
        "cold_chain_capable": 0,
        "reliability": 0.89,
        "payment_terms_days": 30,
        "delivery_days_of_week": "Mon,Wed,Fri",
        "lead_time_days_mean": 2.0,
        "lead_time_days_sd": 0.6,
        "ingredients": [
            "ING002", "ING008", "ING010", "ING011", "ING014", "ING015",
            "ING020", "ING023", "ING024", "ING026", "ING027", "ING028", "ING029",
        ],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP04",
        "supplier_name": "Orange City Cold Chain Foods (Synthetic)",
        "city": "Nagpur",
        "cold_chain_capable": 1,
        "reliability": 0.87,
        "payment_terms_days": 15,
        "delivery_days_of_week": "Tue,Thu,Sat",
        "lead_time_days_mean": 1.5,
        "lead_time_days_sd": 0.5,
        "ingredients": ["ING003", "ING006", "ING009", "ING012", "ING017", "ING018", "ING031"],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP05",
        "supplier_name": "Sahyadri Produce Traders (Synthetic)",
        "city": "Wardha",
        "cold_chain_capable": 1,
        "reliability": 0.84,
        "payment_terms_days": 21,
        "delivery_days_of_week": "Mon,Wed,Fri,Sun",
        "lead_time_days_mean": 2.0,
        "lead_time_days_sd": 0.7,
        "ingredients": ["ING001", "ING004", "ING005", "ING006", "ING016", "ING018", "ING019", "ING025"],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP06",
        "supplier_name": "Mahakoshal Wholesale Pantry (Synthetic)",
        "city": "Nagpur",
        "cold_chain_capable": 0,
        "reliability": 0.91,
        "payment_terms_days": 30,
        "delivery_days_of_week": "Tue,Thu,Sat",
        "lead_time_days_mean": 2.5,
        "lead_time_days_sd": 0.8,
        "ingredients": [
            "ING002", "ING008", "ING010", "ING011", "ING014", "ING015",
            "ING020", "ING023", "ING024", "ING026", "ING027", "ING028", "ING029",
        ],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP07",
        "supplier_name": "AromaCraft Specialty House (Synthetic)",
        "city": "Pune",
        "cold_chain_capable": 0,
        "reliability": 0.82,
        "payment_terms_days": 30,
        "delivery_days_of_week": "Mon,Thu",
        "lead_time_days_mean": 3.0,
        "lead_time_days_sd": 1.0,
        # Exclusively supplies the 5 single-source specialty ingredients!
        "ingredients": ["ING007", "ING013", "ING021", "ING022", "ING030"],
        "outlets": ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"],
    },
    {
        "supplier_id": "SUP08",
        "supplier_name": "Metro Express Provisions (Synthetic)",
        "city": "Nagpur",
        "cold_chain_capable": 1,
        "reliability": 0.90,
        "payment_terms_days": 14,
        "delivery_days_of_week": "Mon,Tue,Wed,Thu,Fri",
        "lead_time_days_mean": 1.5,
        "lead_time_days_sd": 0.4,
        "ingredients": ["ING001", "ING006", "ING012", "ING017", "ING020", "ING025"],
        "outlets": ["OUT01", "OUT02", "OUT03"],  # Regional subset (tests outlet coverage)
    },
]

# Policy parameters (authoritative table; later RAG policy docs must match these values).
POLICY_PARAMETERS: list[dict[str, object]] = [
    {
        "param_name": "safety_stock_days_high_perish",
        "param_value": "1.0",
        "param_type": "float",
        "unit": "days",
        "description": "Default safety stock cover for high-perishability ingredients.",
        "source_doc": "policies/inventory_policy.md",
    },
    {
        "param_name": "safety_stock_days_medium_perish",
        "param_value": "2.0",
        "param_type": "float",
        "unit": "days",
        "description": "Default safety stock cover for medium-perishability ingredients.",
        "source_doc": "policies/inventory_policy.md",
    },
    {
        "param_name": "safety_stock_days_low_perish",
        "param_value": "3.0",
        "param_type": "float",
        "unit": "days",
        "description": "Default safety stock cover for low-perishability ingredients.",
        "source_doc": "policies/inventory_policy.md",
    },
    {
        "param_name": "min_donor_cover_days_after_transfer",
        "param_value": "2.5",
        "param_type": "float",
        "unit": "days",
        "description": "Donor outlet must retain at least this many days of cover after any outbound transfer.",
        "source_doc": "policies/transfer_policy.md",
    },
    {
        "param_name": "max_transfer_share_of_surplus",
        "param_value": "0.60",
        "param_type": "float",
        "unit": "ratio",
        "description": "Maximum fraction of donor surplus above min_donor_cover_days transferable in one event.",
        "source_doc": "policies/transfer_policy.md",
    },
    {
        "param_name": "expiry_buffer_days",
        "param_value": "2",
        "param_type": "int",
        "unit": "days",
        "description": "Minimum remaining shelf life required to transfer a batch; below this triggers promotion/FEFO alert.",
        "source_doc": "policies/inventory_policy.md",
    },
    {
        "param_name": "stockout_risk_alert_threshold",
        "param_value": "0.20",
        "param_type": "float",
        "unit": "probability",
        "description": "Simulated stock-out probability above which an ingredient is flagged high risk.",
        "source_doc": "policies/inventory_policy.md",
    },
    {
        "param_name": "po_auto_approval_allowed",
        "param_value": "false",
        "param_type": "bool",
        "unit": "flag",
        "description": "Hard governance rule: no purchase order runs without explicit human approval.",
        "source_doc": "policies/approval_policy.md",
    },
    {
        "param_name": "transfer_approval_threshold_inr",
        "param_value": "0.0",
        "param_type": "float",
        "unit": "INR",
        "description": "All inter-outlet transfers require explicit human approval (simulated execution only).",
        "source_doc": "policies/approval_policy.md",
    },
    {
        "param_name": "po_manager_approval_threshold_inr",
        "param_value": "15000.0",
        "param_type": "float",
        "unit": "INR",
        "description": "POs above INR 15,000 require senior/regional manager sign-off.",
        "source_doc": "policies/approval_policy.md",
    },
    {
        "param_name": "max_promo_discount_pct",
        "param_value": "25.0",
        "param_type": "float",
        "unit": "percent",
        "description": "Maximum allowed promotional discount to clear near-expiry surplus stock.",
        "source_doc": "policies/promotion_policy.md",
    },
    {
        "param_name": "simulation_random_seed",
        "param_value": str(RANDOM_SEED),
        "param_type": "int",
        "unit": "seed",
        "description": "Master numpy Generator seed for reproducible synthetic simulation.",
        "source_doc": "src/config.py",
    },
]

# Re-export RANDOM_SEED for callers importing only sim_config.
DEFAULT_SEED: int = RANDOM_SEED
