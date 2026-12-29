"""Clearly labelled DEMO opening stock count seeder (anchored 3 days before today).

Creates realistic **synthetic DEMO** opening batches at ``outlet_id`` dated ``today - 3 days``
so that **3 days of automatic sales depletion** (``today - 3d``, ``today - 2d``, ``today - 1d``)
appear right in ``stock_ledger_events`` — proving idempotent sales depletion and showing an
exact worked calculation: ``opening - sales × recipe - waste = current``.

- Includes 4 deliberate **near-shortage** items after 3 days of depletion (so frozen
  ``baseline_sS`` triggers orders in Today's Actions).
- Includes 1 small **demo waste** event (``2.0 kg`` Paneer on ``today - 1d``) so every term in
  the reconciliation formula is non-zero.
- Includes 1 **expired** batch (``today - 1d``) to prove strict exclusion.
- Includes 1 **near-expiry surplus** batch (Cream ``today + 2d``) so Expiry Offers reads the
  same ledger.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_SALES_CSV
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger


def _load_recent_sales_window(outlet_id: str, start_d: date, end_d: date) -> pd.DataFrame:
    """Load real historical/synthetic-2026 sales rows for ``[start_d, end_d]``."""
    frames: list[pd.DataFrame] = []
    if start_d.year <= 2025:
        raw = read_csv_safe(config.RAW_SALES_CSV)
        frames.append(raw[["date", "outlet_id", "menu_item_id", "demand_quantity"]])
    if EXTENDED_SYNTH_SALES_CSV.exists():
        ext = read_csv_safe(EXTENDED_SYNTH_SALES_CSV)
        frames.append(ext[["date", "outlet_id", "menu_item_id", "demand_quantity"]])
    if not frames:
        return pd.DataFrame(columns=["date", "outlet_id", "menu_item_id", "demand_quantity"])
    all_df = pd.concat(frames, ignore_index=True)
    all_df["date_str"] = pd.to_datetime(all_df["date"]).dt.strftime("%Y-%m-%d")
    s_str = start_d.isoformat()
    e_str = end_d.isoformat()
    sub = all_df.loc[
        (all_df["outlet_id"] == outlet_id)
        & (all_df["date_str"] >= s_str)
        & (all_df["date_str"] <= e_str),
        ["date_str", "outlet_id", "menu_item_id", "demand_quantity"],
    ].copy()
    sub = sub.rename(columns={"date_str": "date"})
    return sub


def seed_demo_opening_count(
    ledger: StockLedger,
    *,
    outlet_id: str = "OUT01",
    today: date | None = None,
    opening_days_ago: int = 3,
) -> dict[str, Any]:
    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    open_d = today_d - timedelta(days=opening_days_ago)
    yesterday_d = today_d - timedelta(days=1)
    open_str = open_d.isoformat()

    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")

    # Sized at (today - 3d) so AFTER 3 days of real synthetic sales depletion (+ 2 kg Paneer waste):
    #   ING006 Chicken: ~115 - ~99 ≈ ~16 kg (CRITICAL near-shortage)
    #   ING017 Paneer:  ~105 - ~86 - 2.0 waste ≈ ~17 kg (CRITICAL near-shortage + worked example!)
    #   ING012 Milk:    ~40  - ~29 ≈ ~11 L (CRITICAL near-shortage)
    #   ING004 Cabbage: ~20  - ~15 ≈ ~5 kg (CRITICAL near-shortage)
    #   ING009 Cream:   ~118 - ~22 ≈ ~96 L (near-expiry surplus for Expiry Offers!)
    #   Others:         250 units (healthy cover after 3 days of sales)
    opening_demo_qty = {
        "ING006": 115.0,  # Chicken
        "ING017": 105.0,  # Paneer (featured worked calculation!)
        "ING012": 40.0,   # Milk
        "ING004": 20.0,   # Cabbage
        "ING009": 118.0,  # Cream (near-expiry surplus)
    }

    seeded = 0
    for r in ing.itertuples(index=False):
        iid = str(r.ingredient_id)
        if iid == "ING006":  # Chicken: 2 staggered batches summing to 115 kg
            for bcode, bqty, d_off in [("CHK-D1", 55.0, 2), ("CHK-D2", 60.0, 6)]:
                ledger.add_opening_or_delivery(
                    event_type="opening_count",
                    event_date=open_str,
                    outlet_id=outlet_id,
                    ingredient_id=iid,
                    qty=bqty,
                    expiry_date=(today_d + timedelta(days=d_off)).isoformat(),
                    actor="demo_seed",
                    note=f"DEMO opening batch {bcode} ({opening_days_ago}d ago)",
                    is_demo=True,
                    batch_code=bcode,
                )
                seeded += 1
        elif iid == "ING017":  # Paneer: 2 staggered batches summing to 105 kg
            for bcode, bqty, d_off in [("PNR-D1", 55.0, 3), ("PNR-D2", 50.0, 7)]:
                ledger.add_opening_or_delivery(
                    event_type="opening_count",
                    event_date=open_str,
                    outlet_id=outlet_id,
                    ingredient_id=iid,
                    qty=bqty,
                    expiry_date=(today_d + timedelta(days=d_off)).isoformat(),
                    actor="demo_seed",
                    note=f"DEMO opening batch {bcode} ({opening_days_ago}d ago)",
                    is_demo=True,
                    batch_code=bcode,
                )
                seeded += 1
        elif iid == "ING012":  # Milk: 2 usable batches summing to 40 L (+ 1 expired batch below = 3 batches total)
            for bcode, bqty, d_off in [("MLK-D1", 22.0, 2), ("MLK-D2", 18.0, 5)]:
                ledger.add_opening_or_delivery(
                    event_type="opening_count",
                    event_date=open_str,
                    outlet_id=outlet_id,
                    ingredient_id=iid,
                    qty=bqty,
                    expiry_date=(today_d + timedelta(days=d_off)).isoformat(),
                    actor="demo_seed",
                    note=f"DEMO opening batch {bcode} ({opening_days_ago}d ago)",
                    is_demo=True,
                    batch_code=bcode,
                )
                seeded += 1
        elif iid == "ING004":  # Cabbage: 1 near-shortage batch
            ledger.add_opening_or_delivery(
                event_type="opening_count",
                event_date=open_str,
                outlet_id=outlet_id,
                ingredient_id=iid,
                qty=opening_demo_qty[iid],
                expiry_date=(today_d + timedelta(days=4)).isoformat(),
                actor="demo_seed",
                note=f"DEMO opening count ({opening_days_ago}d ago, near-shortage after depletion)",
                is_demo=True,
                batch_code="CAB-D1",
            )
            seeded += 1
        elif iid == "ING009":  # Cream: 3 batches (2 near-expiry surplus + 1 healthy)
            for bcode, bqty, d_off in [("CRM-D1", 68.0, 2), ("CRM-D2", 50.0, 3)]:
                ledger.add_opening_or_delivery(
                    event_type="opening_count",
                    event_date=open_str,
                    outlet_id=outlet_id,
                    ingredient_id=iid,
                    qty=bqty,
                    expiry_date=(today_d + timedelta(days=d_off)).isoformat(),
                    actor="demo_seed",
                    note=f"DEMO opening batch {bcode} (near-expiry surplus Cream)",
                    is_demo=True,
                    batch_code=bcode,
                )
                seeded += 1
        else:
            ledger.add_opening_or_delivery(
                event_type="opening_count",
                event_date=open_str,
                outlet_id=outlet_id,
                ingredient_id=iid,
                qty=250.0,
                expiry_date=(today_d + timedelta(days=10)).isoformat(),
                actor="demo_seed",
                note=f"DEMO opening count ({opening_days_ago}d ago, healthy stock)",
                is_demo=True,
                batch_code=f"{iid}-D1",
            )
            seeded += 1

    # 1 clearly EXPIRED batch (expired before opening_days_ago so sales depletion MUST skip it!)
    expired_d = open_d - timedelta(days=1)
    ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date=(expired_d - timedelta(days=5)).isoformat(),
        outlet_id=outlet_id,
        ingredient_id="ING012",
        qty=3.5,
        expiry_date=expired_d.isoformat(),
        actor="demo_seed",
        note="DEMO expired batch (expired before depletion window; must be excluded)",
        is_demo=True,
        batch_code="MLK-EXP",
    )
    seeded += 1

    # Automatically deplete real sales from [today - 3d .. today - 1d] ONCE per date!
    sales_window = _load_recent_sales_window(outlet_id, open_d, yesterday_d)
    dep_summary = ledger.apply_sales_depletion(sales_window)

    # Record 1 small clearly labelled DEMO waste event on ING017 Paneer so worked math shows waste > 0
    waste_res = ledger.record_waste(
        event_date=yesterday_d.isoformat(),
        outlet_id=outlet_id,
        ingredient_id="ING017",
        qty=2.0,
        actor="demo_seed",
        note="DEMO spoilage waste (synthetic example)",
    )

    reconciliation = ledger.get_ingredient_reconciliation(
        outlet_id, "ING017", as_of_date=today_d.isoformat()
    )

    return {
        "status": "ok",
        "outlet_id": outlet_id,
        "today": today_d.isoformat(),
        "opening_date": open_str,
        "sales_window": f"{open_str} to {yesterday_d.isoformat()}",
        "batches_seeded": seeded,
        "sales_depletion": dep_summary,
        "demo_waste_event": waste_res,
        "worked_example_reconciliation": reconciliation,
        "is_demo": True,
        "note": (
            f"DEMO synthetic opening count seeded {opening_days_ago} days before today ({open_str}), "
            f"auto-depleted across {dep_summary['applied_pairs']} sales day(s) "
            f"({open_str} to {yesterday_d.isoformat()}) + 2.0 kg DEMO Paneer waste."
        ),
    }
