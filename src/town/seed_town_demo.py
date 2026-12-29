r"""Owner-triggered DEMO town ledger seeder (all 5 outlets, distinct display-only profiles).

SAFETY RULES:
- Runs ONLY when explicitly triggered by the owner via CLI or confirmed API button (``confirm=True``).
- ALWAYS creates a timestamped backup of ``ledger_v1.sqlite`` BEFORE writing anything.
- REFUSES to overwrite real / non-demo stock or uploaded events (``is_demo == 0``).
- **Display only:** the hand-made imbalances across outlets are NOT evidence that stock
  sharing reduces waste — that must be measured separately on real operational data.

Usage:
    .\venv\Scripts\python.exe -m src.town.seed_town_demo --confirm
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src import config
from src.io_utils import read_csv_safe
from src.ledger.seed_demo_ledger import _load_recent_sales_window
from src.ledger.stock_ledger import DEFAULT_LEDGER_DB, StockLedger

ALL_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")


def backup_sqlite_db(db_path: Path) -> Path | None:
    """Create a timestamped backup copy of ``db_path`` if it exists on disk."""
    p = Path(db_path)
    if not p.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bak = p.with_name(f"{p.name}.bak.{stamp}")
    shutil.copy2(p, bak)
    return bak


def _non_demo_row_count(db_path: Path) -> int:
    """Count real (non-demo) stock rows — blocks DEMO seed if ANY real/uploaded stock exists."""
    if not db_path.exists():
        return 0
    with sqlite3.connect(db_path) as conn:
        total = 0
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_batches'").fetchone():
            total += int(conn.execute("SELECT COUNT(*) FROM ledger_batches WHERE is_demo = 0").fetchone()[0])
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_ledger_events'").fetchone():
            total += int(
                conn.execute(
                    "SELECT COUNT(*) FROM stock_ledger_events WHERE is_demo = 0 AND event_type IN ('opening_count', 'delivery')"
                ).fetchone()[0]
            )
    return total


def _clear_demo_rows_only(db_path: Path) -> None:
    """Remove only demo batches and events (never called when non-demo stock rows exist)."""
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM ledger_batches WHERE is_demo = 1")
        conn.execute("DELETE FROM stock_ledger_events WHERE is_demo = 1 OR event_type = 'sales_depletion'")
        conn.execute("DELETE FROM sales_depletion_applied")
        conn.commit()


def _profile_for_outlet(outlet_id: str) -> dict[str, Any]:
    """Distinct hand-made DEMO profiles so Town Dashboard shows surplus, shortage & expiry contrast."""
    if outlet_id == "OUT01":
        # Balanced with 2 near-shortages + Cream near-expiry surplus (amber)
        return {
            "label": "Balanced + Cream near-expiry (DEMO)",
            "qty": {"ING006": 118.0, "ING017": 102.0, "ING012": 180.0, "ING009": 122.0, "ING004": 18.0},
            "expiry_override": {"ING009": 2, "ING017": 4, "ING006": 3},
            "waste": [("ING017", 2.0, 1, "DEMO spoilage — Dharampeth")],
            "expired_batch": None,
        }
    if outlet_id == "OUT02":
        # Healthy donor-style outlet with high surplus Paneer & Milk (green)
        return {
            "label": "Surplus Paneer & Milk (DEMO)",
            "qty": {"ING017": 420.0, "ING012": 360.0, "ING006": 320.0, "ING009": 90.0, "ING004": 140.0},
            "expiry_override": {"ING017": 10, "ING012": 8, "ING006": 9},
            "waste": [("ING018", 0.5, 2, "DEMO minor trim waste — Sitabuldi")],
            "expired_batch": None,
        }
    if outlet_id == "OUT03":
        # Shortage-heavy + higher demo waste (red)
        return {
            "label": "Shortage-heavy + higher waste (DEMO)",
            "qty": {"ING006": 95.0, "ING017": 82.0, "ING012": 32.0, "ING003": 14.0, "ING004": 16.0},
            "expiry_override": {"ING006": 2, "ING017": 3, "ING012": 2},
            "waste": [
                ("ING017", 4.5, 1, "DEMO spoilage — Sadar"),
                ("ING006", 3.0, 2, "DEMO cold-chain discard — Sadar"),
            ],
            "expired_batch": None,
        }
    if outlet_id == "OUT04":
        # Near-expiry heavy (Cream, Yogurt, Tomato 1-2d left) + mild shortage (amber)
        return {
            "label": "Near-expiry heavy (DEMO)",
            "qty": {"ING009": 150.0, "ING026": 135.0, "ING024": 165.0, "ING004": 15.0, "ING017": 210.0},
            "expiry_override": {"ING009": 1, "ING026": 1, "ING024": 2},
            "waste": [("ING009", 2.5, 1, "DEMO curdled cream — Manish Nagar")],
            "expired_batch": None,
        }
    # OUT05 — Healthy surplus Chicken & Cabbage + 1 expired Milk batch excluded
    return {
        "label": "Surplus Chicken & Cabbage + 1 expired batch (DEMO)",
        "qty": {"ING006": 440.0, "ING004": 260.0, "ING017": 195.0, "ING012": 160.0, "ING009": 75.0},
        "expiry_override": {"ING006": 9, "ING004": 10},
        "waste": [("ING012", 1.5, 3, "DEMO expired discard — Hingna")],
        "expired_batch": ("ING012", 3.5, -1, "MLK-EX-O5"),
    }


def seed_town_demo_ledger(
    ledger: StockLedger,
    *,
    confirm: bool,
    today: date | None = None,
    opening_days_ago: int = 3,
    replace_existing_demo: bool = True,
    outlets: tuple[str, ...] = ALL_OUTLETS,
) -> dict[str, Any]:
    """Seed distinct synthetic DEMO stock profiles across all 5 outlets with backup & safety guard."""
    if not confirm:
        raise ValueError("Confirmation required (confirm=True) to run DEMO town stock seed.")

    db_path = Path(ledger.sqlite_path)
    real_rows = _non_demo_row_count(db_path)
    if real_rows > 0:
        raise RuntimeError(
            f"Refusing to overwrite ledger: found {real_rows} non-demo (real/uploaded) row(s). "
            "DEMO town seed never modifies real or uploaded data."
        )

    # Always back up BEFORE modifying anything
    backup_path = backup_sqlite_db(db_path)
    if replace_existing_demo and db_path.exists():
        _clear_demo_rows_only(db_path)

    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    open_d = today_d - timedelta(days=opening_days_ago)
    yesterday_d = today_d - timedelta(days=1)
    open_str = open_d.isoformat()

    ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    summary_by_outlet: list[dict[str, Any]] = []

    for oid in outlets:
        prof = _profile_for_outlet(oid)
        seeded = 0
        for r in ing_df.itertuples(index=False):
            iid = str(r.ingredient_id)
            qty = float(prof["qty"].get(iid, 220.0))
            d_off = int(prof["expiry_override"].get(iid, 10))
            ledger.add_opening_or_delivery(
                event_type="opening_count",
                event_date=open_str,
                outlet_id=oid,
                ingredient_id=iid,
                qty=qty,
                expiry_date=(today_d + timedelta(days=d_off)).isoformat(),
                actor="town_demo_seed",
                note=f"DEMO town opening ({prof['label']})",
                is_demo=True,
                batch_code=f"TD-{oid}-{iid}",
            )
            seeded += 1

        exp_cfg = prof.get("expired_batch")
        if exp_cfg is not None:
            e_iid, e_qty, e_off, e_code = exp_cfg
            ledger.add_opening_or_delivery(
                event_type="opening_count",
                event_date=open_str,
                outlet_id=oid,
                ingredient_id=e_iid,
                qty=float(e_qty),
                expiry_date=(today_d + timedelta(days=int(e_off))).isoformat(),
                actor="town_demo_seed",
                note=f"DEMO pre-expired batch {e_code} (excluded from usable stock)",
                is_demo=True,
                batch_code=e_code,
            )
            seeded += 1

        # Apply automatic idempotent sales depletion for the last opening_days_ago days
        sales_win = _load_recent_sales_window(oid, open_d, yesterday_d)
        depleted_days = 0
        if not sales_win.empty:
            depl = ledger.apply_sales_depletion(sales_win)
            depleted_days = int(depl.get("applied_pairs", 0))

        # Apply outlet-specific demo waste events (marked is_demo = 1 explicitly)
        waste_count = 0
        for w_iid, w_qty, w_days_ago, w_note in prof["waste"]:
            w_date = (today_d - timedelta(days=int(w_days_ago))).isoformat()
            w_res = ledger.record_waste(
                event_date=w_date,
                outlet_id=oid,
                ingredient_id=w_iid,
                qty=float(w_qty),
                actor="town_demo_seed",
                note=w_note,
            )
            ev_id = w_res.get("event_id")
            if ev_id is not None:
                with sqlite3.connect(db_path) as conn:
                    conn.execute("UPDATE stock_ledger_events SET is_demo = 1 WHERE event_id = ?", (int(ev_id),))
                    conn.commit()
            waste_count += 1

        summary_by_outlet.append({
            "outlet_id": oid,
            "profile": prof["label"],
            "batches_seeded": seeded,
            "sales_days_depleted": depleted_days,
            "waste_events_seeded": waste_count,
        })

    return {
        "status": "seeded_demo_town",
        "is_demo": True,
        "backup_path": str(backup_path) if backup_path else None,
        "opening_date": open_str,
        "outlets": summary_by_outlet,
        "disclaimer": (
            "Hand-made DEMO imbalances are for display only. "
            "They are NOT evidence that stock sharing reduces waste; that will be measured separately."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed DEMO stock across all 5 outlets (backs up ledger first).")
    parser.add_argument("--db", type=Path, default=DEFAULT_LEDGER_DB, help="Path to ledger SQLite DB")
    parser.add_argument("--confirm", action="store_true", help="Required flag confirming DEMO town seed")
    args = parser.parse_args(argv)
    if not args.confirm:
        print("ABORTED: Pass --confirm explicitly. This backs up ledger_v1.sqlite and seeds DEMO stock across OUT01-OUT05.")
        return 1
    ledger = StockLedger(args.db)
    res = seed_town_demo_ledger(ledger, confirm=True)
    print(f"Backup saved: {res['backup_path']}")
    print(f"Opening date: {res['opening_date']}")
    for row in res["outlets"]:
        print(f"  {row['outlet_id']}: {row['batches_seeded']} batches, {row['sales_days_depleted']} depl. days, {row['waste_events_seeded']} waste events — {row['profile']}")
    print(f"Disclaimer: {res['disclaimer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
