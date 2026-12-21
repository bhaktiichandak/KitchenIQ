"""Clearly labelled DEMO opening stock count seeder for Stage 8 Steps 1-2.

Creates realistic **synthetic DEMO** opening batches at ``OUT01`` anchored to ``date.today()``:
  - Healthy stock for most ingredients (expiring ``today + 10d``).
  - A few deliberate **near-shortage** items (low cover so frozen ``baseline_sS`` triggers orders!).
  - 1 **expired** batch (``today - 1d``) to prove strict exclusion.
  - 1 **near-expiry surplus** batch (``today + 2d``) so Expiry Offers reads the same ledger.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from src import config
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger


def seed_demo_opening_count(
    ledger: StockLedger,
    *,
    outlet_id: str = "OUT01",
    today: date | None = None,
) -> dict[str, Any]:
    today_d = today if today is not None else date.today()
    today_str = today_d.isoformat()
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")

    # Deliberate near-shortage items (synthetic demo)
    low_stock_demo = {
        "ING006": 12.0,   # Chicken (heavy daily usage -> critical shortage before arrival)
        "ING017": 18.0,   # Paneer (critical/high shortage)
        "ING012": 10.0,   # Milk (low cover)
        "ING004": 4.0,    # Cabbage (low cover)
    }

    seeded = 0
    for r in ing.itertuples(index=False):
        iid = str(r.ingredient_id)
        if iid in low_stock_demo:
            qty = low_stock_demo[iid]
            exp = (today_d + timedelta(days=4)).isoformat()
            note = "DEMO near-shortage opening count (synthetic)"
        elif iid == "ING009":
            # Healthy main batch + extra near-expiry batch so Expiry Offers also reads the ledger
            qty = 95.0
            exp = (today_d + timedelta(days=2)).isoformat()
            note = "DEMO near-expiry surplus Cream (synthetic)"
        else:
            qty = 180.0
            exp = (today_d + timedelta(days=10)).isoformat()
            note = "DEMO healthy opening count (synthetic)"

        ledger.add_opening_or_delivery(
            event_type="opening_count",
            event_date=today_str,
            outlet_id=outlet_id,
            ingredient_id=iid,
            qty=qty,
            expiry_date=exp,
            actor="demo_seed",
            note=note,
            is_demo=True,
        )
        seeded += 1

    # Add 1 clearly EXPIRED batch (today - 1d) to prove strict exclusion
    ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date=(today_d - timedelta(days=5)).isoformat(),
        outlet_id=outlet_id,
        ingredient_id="ING012",
        qty=3.5,
        expiry_date=(today_d - timedelta(days=1)).isoformat(),
        actor="demo_seed",
        note="DEMO expired batch (must be excluded)",
        is_demo=True,
    )
    seeded += 1

    return {
        "status": "ok",
        "outlet_id": outlet_id,
        "today": today_str,
        "batches_seeded": seeded,
        "is_demo": True,
        "note": "DEMO synthetic opening count with 4 near-shortage items, 1 near-expiry surplus batch, and 1 expired batch.",
    }
