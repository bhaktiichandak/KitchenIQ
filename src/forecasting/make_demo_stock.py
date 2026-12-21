"""Generate a clearly labelled DEMO current-stock CSV anchored to the system date.

NOT real inventory! Dates are computed dynamically from ``date.today()`` so the demo
includes:
  - 1 expired batch (``today - 1 day``) to demonstrate strict exclusion.
  - Several near-expiry batches (``today + 1..3 days``) for honest offer/use_first/review checks.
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


def generate_demo_stock_csv(*, today: date | None = None, out_path: Path = DEMO_STOCK_CSV) -> pd.DataFrame:
    today_d = today if today is not None else date.today()
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")

    rows = []
    # Seed healthy stock for all 31 ingredients at OUT01 (expiring today + 10d)
    for r in ing.itertuples(index=False):
        rows.append({
            "outlet_id": "OUT01",
            "ingredient_id": str(r.ingredient_id),
            "available_qty": 80.0,
            "expiry_date": (today_d + timedelta(days=10)).isoformat(),
        })

    # Add 1 clearly EXPIRED batch (today - 1d) to verify exclusion
    rows.append({
        "outlet_id": "OUT01",
        "ingredient_id": "ING012",  # Milk
        "available_qty": 6.0,
        "expiry_date": (today_d - timedelta(days=1)).isoformat(),
    })
    # Add near-expiry batches at OUT01 (today + 1d, +2d, +3d)
    rows.extend([
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 45.0, "expiry_date": (today_d + timedelta(days=1)).isoformat()},  # Paneer
        {"outlet_id": "OUT01", "ingredient_id": "ING006", "available_qty": 55.0, "expiry_date": (today_d + timedelta(days=2)).isoformat()},  # Chicken
        {"outlet_id": "OUT01", "ingredient_id": "ING009", "available_qty": 25.0, "expiry_date": (today_d + timedelta(days=3)).isoformat()},  # Cream
    ])

    df = pd.DataFrame(rows)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False)
    return df


if __name__ == "__main__":
    df = generate_demo_stock_csv()
    print(f"Generated DEMO stock CSV ({len(df)} rows, anchored to {date.today().isoformat()}) -> {DEMO_STOCK_CSV}")
