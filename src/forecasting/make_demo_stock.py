"""Generate clearly labelled DEMO current-stock CSVs anchored to the system date, with multi-batch examples.

NOT real inventory! Dates are computed dynamically from ``date.today()`` so the demos include:
  - Expired batches (``today - 1 day``) to demonstrate strict exclusion.
  - Multiple staggered batches per ingredient (2–3 batches) with distinct ``batch_id`` values.
  - Healthy partner ingredient stocks (``today + 10 days``).

Does NOT tune quantities to force a profitable offer; reports whatever the policy formula yields.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from src import config
from src.io_utils import read_csv_safe

DEMO_STOCK_CSV: Path = config.PROJECT_ROOT / "data" / "examples" / "sample_current_stock_demo.csv"
SURPLUS_DEMO_STOCK_CSV: Path = config.PROJECT_ROOT / "data" / "examples" / "sample_surplus_stock_demo.csv"
MULTIBATCH_DEMO_STOCK_CSV: Path = config.PROJECT_ROOT / "data" / "examples" / "sample_multibatch_stock_demo.csv"


def generate_demo_stock_csv(*, today: date | None = None, out_path: Path = DEMO_STOCK_CSV) -> pd.DataFrame:
    today_d = today if today is not None else date.today()
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")

    rows = []
    # Seed healthy stock for all 31 ingredients at OUT01 (expiring today + 10d)
    for r in ing.itertuples(index=False):
        iid = str(r.ingredient_id)
        rows.append({
            "outlet_id": "OUT01",
            "ingredient_id": iid,
            "available_qty": 80.0,
            "expiry_date": (today_d + timedelta(days=10)).isoformat(),
            "batch_id": f"{iid}-H1",
        })

    # Staggered multi-batch examples (2–3 batches per ingredient!)
    rows.extend([
        # Milk: 3 batches (expired, use_first +1d, healthy +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING012", "available_qty": 6.0, "expiry_date": (today_d - timedelta(days=1)).isoformat(), "batch_id": "MLK-EXP"},
        {"outlet_id": "OUT01", "ingredient_id": "ING012", "available_qty": 18.0, "expiry_date": (today_d + timedelta(days=1)).isoformat(), "batch_id": "MLK-UF1"},
        # Paneer: 2 batches (use_first +1d, healthy +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 45.0, "expiry_date": (today_d + timedelta(days=1)).isoformat(), "batch_id": "PNR-UF1"},
        # Chicken: 2 batches (use_first +2d, healthy +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING006", "available_qty": 55.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "CHK-UF1"},
        # Cream: 3 batches (use_first +2d, +3d, healthy +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 15.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "CRM-UF1"},
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 25.0, "expiry_date": (today_d + timedelta(days=3)).isoformat(), "batch_id": "CRM-UF2"},
    ])

    df = pd.DataFrame(rows)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False)
    return df


def generate_surplus_demo_stock_csv(
    *,
    today: date | None = None,
    out_path: Path = SURPLUS_DEMO_STOCK_CSV,
) -> pd.DataFrame:
    """Surplus demo scenario: ample staggered near-expiry batches + healthy partner stock."""
    today_d = today if today is not None else date.today()
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")

    rows = []
    for r in ing.itertuples(index=False):
        iid = str(r.ingredient_id)
        rows.append({
            "outlet_id": "OUT01",
            "ingredient_id": iid,
            "available_qty": 250.0,
            "expiry_date": (today_d + timedelta(days=10)).isoformat(),
            "batch_id": f"{iid}-S1",
        })

    rows.extend([
        # Expired Milk batch (excluded)
        {"outlet_id": "OUT01", "ingredient_id": "ING012", "available_qty": 4.0, "expiry_date": (today_d - timedelta(days=1)).isoformat(), "batch_id": "MLK-S-EXP"},
        # Paneer: 3 batches (+1d, +2d, +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 70.0, "expiry_date": (today_d + timedelta(days=1)).isoformat(), "batch_id": "PNR-S-A"},
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 50.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "PNR-S-B"},
        # Chicken: 2 batches (+2d, +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING006", "available_qty": 180.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "CHK-S-A"},
        # Cream: 3 batches (+2d, +3d, +10d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 55.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "CRM-S-A"},
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 40.0, "expiry_date": (today_d + timedelta(days=3)).isoformat(), "batch_id": "CRM-S-B"},
    ])

    df = pd.DataFrame(rows)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False)
    return df


def generate_multibatch_demo_stock_csv(
    *,
    today: date | None = None,
    out_path: Path = MULTIBATCH_DEMO_STOCK_CSV,
) -> pd.DataFrame:
    """Dedicated multi-batch FEFO demo CSV covering multiple outlets & 2–3 batches per key ingredient."""
    today_d = today if today is not None else date.today()
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")

    rows = []
    for r in ing.itertuples(index=False):
        iid = str(r.ingredient_id)
        rows.append({
            "outlet_id": "OUT01",
            "ingredient_id": iid,
            "available_qty": 120.0,
            "expiry_date": (today_d + timedelta(days=12)).isoformat(),
            "batch_id": f"{iid}-MB-H",
        })

    rows.extend([
        # Bell pepper: 3 batches (expired, +1d, +12d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING001", "available_qty": 3.0, "expiry_date": (today_d - timedelta(days=2)).isoformat(), "batch_id": "BP-MB-EXP"},
        {"outlet_id": "OUT01", "ingredient_id": "ING001", "available_qty": 12.0, "expiry_date": (today_d + timedelta(days=1)).isoformat(), "batch_id": "BP-MB-01"},
        # Cabbage: 2 batches (+2d, +12d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING004", "available_qty": 14.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "CAB-MB-01"},
        # Cream: 3 batches (+1d, +3d, +12d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 35.0, "expiry_date": (today_d + timedelta(days=1)).isoformat(), "batch_id": "CRM-MB-01"},
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 60.0, "expiry_date": (today_d + timedelta(days=3)).isoformat(), "batch_id": "CRM-MB-02"},
        # Paneer: 3 batches (+0d today, +2d, +12d above)
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 20.0, "expiry_date": today_d.isoformat(), "batch_id": "PNR-MB-00"},
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 30.0, "expiry_date": (today_d + timedelta(days=2)).isoformat(), "batch_id": "PNR-MB-02"},
        # OUT02 example: Milk 2 batches
        {"outlet_id": "OUT02", "ingredient_id": "ING012", "available_qty": 15.0, "expiry_date": (today_d + timedelta(days=1)).isoformat(), "batch_id": "O2-MLK-01"},
        {"outlet_id": "OUT02", "ingredient_id": "ING012", "available_qty": 45.0, "expiry_date": (today_d + timedelta(days=8)).isoformat(), "batch_id": "O2-MLK-02"},
    ])

    df = pd.DataFrame(rows)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False)
    return df


if __name__ == "__main__":
    df1 = generate_demo_stock_csv()
    df2 = generate_surplus_demo_stock_csv()
    df3 = generate_multibatch_demo_stock_csv()
    print(f"Generated DEMO stock CSV ({len(df1)} rows) -> {DEMO_STOCK_CSV}")
    print(f"Generated SURPLUS DEMO stock CSV ({len(df2)} rows) -> {SURPLUS_DEMO_STOCK_CSV}")
    print(f"Generated MULTIBATCH DEMO stock CSV ({len(df3)} rows) -> {MULTIBATCH_DEMO_STOCK_CSV}")
