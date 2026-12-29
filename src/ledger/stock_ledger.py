"""Stage 8 Step 1: Batch-level FEFO Estimated Stock Ledger (SQLite).

DESIGN INVARIANTS:
- Stock is stored in **batches with expiry dates** (``ledger_batches``) and depleted
  strictly **first-expiry-first (FEFO)** from unexpired batches.
- **Estimated stock identity:** ``opening_count + deliveries - (sales * recipes) - waste``
  (re-anchored when a ``physical_count_correction`` is recorded, logging exact variance).
- **Idempotent sales depletion:** ``sales_depletion_applied`` enforces
  ``UNIQUE (sale_date, outlet_id)`` so re-uploading or re-running the same date NEVER
  deducts twice.
- **PO pipeline separation:** ``ledger_po_pipeline`` tracks
  ``draft -> approved -> sent -> received`` (or ``rejected``). Open orders
  (``draft``, ``approved``, ``sent``) count as ``on_order_qty`` ONLY; physical stock is
  added **only** when a delivery is explicitly recorded (``status -> received``).
- Expiry Offers reads directly from this same ledger when batches exist.
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from src import config
from src.io_utils import read_csv_safe

DEFAULT_LEDGER_DB: Path = config.SIMULATED_DATA_DIR / "ledger_v1.sqlite"

LEDGER_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS stock_ledger_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL CHECK (event_type IN (
            'opening_count', 'delivery', 'sales_depletion', 'waste',
            'physical_count_correction', 'transfer_out', 'transfer_in', 'transfer_loss'
        )),
        event_date TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        qty_delta REAL NOT NULL,
        unit TEXT NOT NULL,
        expiry_date TEXT,
        variance_qty REAL,
        po_id TEXT,
        note TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT 'system',
        is_demo INTEGER NOT NULL DEFAULT 0,
        timestamp_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ledger_batches (
        batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        unit TEXT NOT NULL,
        opening_qty REAL NOT NULL,
        remaining_qty REAL NOT NULL CHECK (remaining_qty >= -1e-6),
        received_date TEXT NOT NULL,
        expiry_date TEXT NOT NULL,
        source_event_id INTEGER,
        is_demo INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS sales_depletion_applied (
        sale_date TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        sales_rows INTEGER NOT NULL,
        total_depleted_qty REAL NOT NULL,
        applied_at_utc TEXT NOT NULL,
        PRIMARY KEY (sale_date, outlet_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ledger_po_pipeline (
        po_id TEXT PRIMARY KEY,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        quantity REAL NOT NULL,
        unit TEXT NOT NULL,
        unit_price REAL NOT NULL,
        total_cost REAL NOT NULL,
        expected_arrival_date TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'sent', 'received', 'rejected')),
        is_demo INTEGER NOT NULL DEFAULT 0,
        created_by TEXT NOT NULL,
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT ''
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_ledger_batches_oi ON ledger_batches (outlet_id, ingredient_id, expiry_date);",
    "CREATE INDEX IF NOT EXISTS idx_ledger_events_oi ON stock_ledger_events (outlet_id, ingredient_id, event_date);",
)


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ing_unit_map() -> dict[str, str]:
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    return dict(zip(ing["ingredient_id"].astype(str), ing["unit"].astype(str)))


class StockLedger:
    """SQLite-backed FEFO batch stock ledger with idempotent sales depletion."""

    def __init__(self, sqlite_path: Path = DEFAULT_LEDGER_DB) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.sqlite_path) as conn:
            for stmt in LEDGER_DDL:
                conn.execute(stmt)
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(ledger_batches)").fetchall()}
            if "batch_code" not in cols:
                conn.execute("ALTER TABLE ledger_batches ADD COLUMN batch_code TEXT")
            conn.commit()
        self._migrate_event_types_if_needed()

    def _migrate_event_types_if_needed(self) -> Path | None:
        """Safely extend stock_ledger_events CHECK constraint for transfer event types.

        Always creates a timestamped backup copy BEFORE modifying schema and preserves
        every existing row and event_type byte-for-byte unchanged.
        """
        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='stock_ledger_events'"
            ).fetchone()
            ddl = str(row[0] or "") if row else ""
            if not ddl or "'transfer_out'" in ddl:
                return None

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = self.sqlite_path.with_name(f"{self.sqlite_path.name}.bak.{stamp}")
        shutil.copy2(self.sqlite_path, backup_path)

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("PRAGMA foreign_keys = OFF;")
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    CREATE TABLE stock_ledger_events_new (
                        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_type TEXT NOT NULL CHECK (event_type IN (
                            'opening_count', 'delivery', 'sales_depletion', 'waste',
                            'physical_count_correction', 'transfer_out', 'transfer_in', 'transfer_loss'
                        )),
                        event_date TEXT NOT NULL,
                        outlet_id TEXT NOT NULL,
                        ingredient_id TEXT NOT NULL,
                        qty_delta REAL NOT NULL,
                        unit TEXT NOT NULL,
                        expiry_date TEXT,
                        variance_qty REAL,
                        po_id TEXT,
                        note TEXT NOT NULL DEFAULT '',
                        actor TEXT NOT NULL DEFAULT 'system',
                        is_demo INTEGER NOT NULL DEFAULT 0,
                        timestamp_utc TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    INSERT INTO stock_ledger_events_new (
                        event_id, event_type, event_date, outlet_id, ingredient_id, qty_delta,
                        unit, expiry_date, variance_qty, po_id, note, actor, is_demo, timestamp_utc
                    )
                    SELECT
                        event_id, event_type, event_date, outlet_id, ingredient_id, qty_delta,
                        unit, expiry_date, variance_qty, po_id, note, actor, is_demo, timestamp_utc
                    FROM stock_ledger_events;
                    """
                )
                conn.execute("DROP TABLE stock_ledger_events;")
                conn.execute("ALTER TABLE stock_ledger_events_new RENAME TO stock_ledger_events;")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ledger_events_oi ON stock_ledger_events (outlet_id, ingredient_id, event_date);"
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.execute("PRAGMA foreign_keys = ON;")
        return backup_path

    def has_stock_data(self, outlet_id: str | None = None) -> bool:
        with sqlite3.connect(self.sqlite_path) as conn:
            if outlet_id:
                row = conn.execute(
                    "SELECT 1 FROM ledger_batches WHERE outlet_id = ? LIMIT 1", (outlet_id,)
                ).fetchone()
            else:
                row = conn.execute("SELECT 1 FROM ledger_batches LIMIT 1").fetchone()
        return row is not None

    def _fefo_deduct_conn(
        self,
        conn: sqlite3.Connection,
        *,
        outlet_id: str,
        ingredient_id: str,
        qty_needed: float,
        as_of_date: str,
    ) -> float:
        """Deduct ``qty_needed`` FEFO from unexpired batches (``expiry_date >= as_of_date``).

        Returns actual quantity deducted (never drives any batch below 0).
        """
        if qty_needed <= 0.0:
            return 0.0
        rows = conn.execute(
            """
            SELECT batch_id, remaining_qty, expiry_date
            FROM ledger_batches
            WHERE outlet_id = ? AND ingredient_id = ? AND remaining_qty > 0 AND expiry_date >= ?
            ORDER BY expiry_date ASC, batch_id ASC
            """,
            (outlet_id, ingredient_id, as_of_date),
        ).fetchall()
        rem_need = float(qty_needed)
        deducted = 0.0
        for batch_id, rem_qty, _ in rows:
            if rem_need <= 1e-9:
                break
            take = min(float(rem_qty), rem_need)
            new_rem = max(0.0, round(float(rem_qty) - take, 6))
            conn.execute(
                "UPDATE ledger_batches SET remaining_qty = ? WHERE batch_id = ?",
                (new_rem, batch_id),
            )
            deducted += take
            rem_need -= take
        return round(deducted, 6)

    def add_opening_or_delivery(
        self,
        *,
        event_type: str,
        event_date: str,
        outlet_id: str,
        ingredient_id: str,
        qty: float,
        expiry_date: str,
        actor: str = "manager",
        note: str = "",
        po_id: str | None = None,
        is_demo: bool = False,
        batch_code: str | None = None,
    ) -> dict[str, Any]:
        """Record ``opening_count`` or ``delivery`` adding a batch with expiry date and optional batch_code."""
        if event_type not in ("opening_count", "delivery"):
            raise ValueError(f"Expected 'opening_count' or 'delivery', got '{event_type}'")
        if qty < 0.0:
            raise ValueError("qty cannot be negative")
        units = _ing_unit_map()
        if ingredient_id not in units:
            raise ValueError(f"Unknown ingredient_id: {ingredient_id}")
        try:
            date.fromisoformat(str(expiry_date)[:10])
        except ValueError as exc:
            raise ValueError(f"Invalid expiry_date: {expiry_date}") from exc
        clean_code = (batch_code or "").strip() or None
        unit = units[ingredient_id]
        ts = _now_utc()
        new_batch_id: int | None = None
        with sqlite3.connect(self.sqlite_path) as conn:
            if clean_code is not None:
                dup = conn.execute(
                    """
                    SELECT batch_id FROM ledger_batches
                    WHERE outlet_id = ? AND ingredient_id = ? AND batch_code = ? AND remaining_qty > 0
                    LIMIT 1
                    """,
                    (outlet_id, ingredient_id, clean_code),
                ).fetchone()
                if dup is not None:
                    raise ValueError(
                        f"Duplicate batch_id '{clean_code}' for {outlet_id} / {ingredient_id}."
                    )
            cur = conn.execute(
                """
                INSERT INTO stock_ledger_events
                    (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, po_id, note, actor, is_demo, timestamp_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_type, event_date, outlet_id, ingredient_id, float(qty), unit, expiry_date, po_id, note, actor, int(is_demo), ts),
            )
            ev_id = int(cur.lastrowid)
            if qty > 0.0:
                bcur = conn.execute(
                    """
                    INSERT INTO ledger_batches
                        (outlet_id, ingredient_id, unit, opening_qty, remaining_qty, received_date, expiry_date, source_event_id, is_demo, note, batch_code)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (outlet_id, ingredient_id, unit, float(qty), float(qty), event_date, expiry_date, ev_id, int(is_demo), note, clean_code),
                )
                new_batch_id = int(bcur.lastrowid)
            if po_id and event_type == "delivery":
                conn.execute(
                    "UPDATE ledger_po_pipeline SET status = 'received', updated_at_utc = ? WHERE po_id = ? AND status IN ('draft','approved','sent')",
                    (ts, po_id),
                )
            conn.commit()
        label = clean_code or (f"B-{new_batch_id:04d}" if new_batch_id is not None else "")
        return {
            "event_id": ev_id,
            "batch_id": new_batch_id,
            "batch_label": label,
            "event_type": event_type,
            "outlet_id": outlet_id,
            "ingredient_id": ingredient_id,
            "qty": float(qty),
            "expiry_date": expiry_date,
        }

    def import_stock_csv_batches(
        self,
        df: pd.DataFrame,
        *,
        actor: str,
        event_date: str | None = None,
    ) -> dict[str, Any]:
        """Atomically import validated multi-batch stock CSV rows into ledger_batches (all-or-nothing)."""
        units = _ing_unit_map()
        from src.orders import sales_progress
        ev_d = event_date or sales_progress.today_local_str()
        ts = _now_utc()
        has_batch_col = "batch_id" in df.columns
        imported = 0
        outlets_seen: set[str] = set()
        with sqlite3.connect(self.sqlite_path) as conn:
            try:
                for idx, row in enumerate(df.itertuples(index=False), start=2):
                    oid = str(row.outlet_id).strip()
                    iid = str(row.ingredient_id).strip()
                    qty = float(row.available_qty)
                    exp = str(row.expiry_date).strip()[:10]
                    raw_code = getattr(row, "batch_id", None) if has_batch_col else None
                    clean_code = str(raw_code).strip() if raw_code is not None and str(raw_code).strip() not in ("", "nan", "None") else None
                    if iid not in units:
                        raise ValueError(f"Line {idx}: unknown ingredient_id '{iid}'.")
                    if qty < 0.0:
                        raise ValueError(f"Line {idx}: quantity cannot be negative.")
                    date.fromisoformat(exp)
                    if clean_code is not None:
                        dup = conn.execute(
                            """
                            SELECT batch_id FROM ledger_batches
                            WHERE outlet_id = ? AND ingredient_id = ? AND batch_code = ? AND remaining_qty > 0
                            LIMIT 1
                            """,
                            (oid, iid, clean_code),
                        ).fetchone()
                        if dup is not None:
                            raise ValueError(f"Line {idx}: batch_id '{clean_code}' already exists in live ledger for {oid} / {iid}.")
                    unit = units[iid]
                    note = f"Imported from CSV ({clean_code})" if clean_code else "Imported from CSV"
                    cur = conn.execute(
                        """
                        INSERT INTO stock_ledger_events
                            (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, note, actor, is_demo, timestamp_utc)
                        VALUES ('opening_count', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (ev_d, oid, iid, qty, unit, exp, note, actor, ts),
                    )
                    ev_id = int(cur.lastrowid)
                    if qty > 0.0:
                        conn.execute(
                            """
                            INSERT INTO ledger_batches
                                (outlet_id, ingredient_id, unit, opening_qty, remaining_qty, received_date, expiry_date, source_event_id, is_demo, note, batch_code)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                            """,
                            (oid, iid, unit, qty, qty, ev_d, exp, ev_id, note, clean_code),
                        )
                    outlets_seen.add(oid)
                    imported += 1
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return {
            "status": "ok",
            "batches_imported": imported,
            "outlets_updated": sorted(outlets_seen),
        }

    def get_batch(self, batch_id: int) -> dict[str, Any]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM ledger_batches WHERE batch_id = ? LIMIT 1",
                (int(batch_id),),
            ).fetchone()
        if row is None:
            raise KeyError(f"Batch {batch_id} not found.")
        d = dict(row)
        code = (d.get("batch_code") or "").strip()
        d["batch_label"] = code if code else f"B-{int(d['batch_id']):04d}"
        return d

    def update_batch_qty(
        self,
        *,
        batch_id: int,
        outlet_id: str,
        new_qty: float,
        actor: str = "manager",
        reason: str = "",
        event_date: str | None = None,
    ) -> dict[str, Any]:
        """Update remaining quantity on one specific batch and log the adjustment."""
        if new_qty < 0.0:
            raise ValueError("new_qty cannot be negative.")
        from src.orders import sales_progress
        ev_d = event_date or sales_progress.today_local_str()
        ts = _now_utc()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM ledger_batches WHERE batch_id = ? LIMIT 1",
                (int(batch_id),),
            ).fetchone()
            if row is None:
                raise KeyError(f"Batch {batch_id} not found.")
            if str(row["outlet_id"]) != str(outlet_id):
                raise PermissionError(f"Batch {batch_id} does not belong to outlet {outlet_id}.")
            old_qty = float(row["remaining_qty"])
            delta = round(float(new_qty) - old_qty, 6)
            code = (row["batch_code"] or "").strip()
            label = code if code else f"B-{int(batch_id):04d}"
            conn.execute(
                "UPDATE ledger_batches SET remaining_qty = ? WHERE batch_id = ?",
                (float(new_qty), int(batch_id)),
            )
            note_txt = f"Batch {label}: {old_qty:.3f} -> {float(new_qty):.3f}"
            if reason and reason.strip():
                note_txt += f" ({reason.strip()})"
            cur = conn.execute(
                """
                INSERT INTO stock_ledger_events
                    (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, variance_qty, note, actor, is_demo, timestamp_utc)
                VALUES ('physical_count_correction', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    ev_d,
                    str(row["outlet_id"]),
                    str(row["ingredient_id"]),
                    delta,
                    str(row["unit"]),
                    str(row["expiry_date"]),
                    delta,
                    note_txt,
                    actor,
                    ts,
                ),
            )
            ev_id = int(cur.lastrowid)
            conn.commit()
        return {
            "event_id": ev_id,
            "batch_id": int(batch_id),
            "batch_label": label,
            "outlet_id": str(row["outlet_id"]),
            "ingredient_id": str(row["ingredient_id"]),
            "old_qty": round(old_qty, 3),
            "new_qty": round(float(new_qty), 3),
            "qty_delta": round(delta, 3),
        }

    def record_waste(
        self,
        *,
        event_date: str,
        outlet_id: str,
        ingredient_id: str,
        qty: float,
        actor: str = "manager",
        note: str = "",
        batch_id: int | None = None,
    ) -> dict[str, Any]:
        """Record waste deducting FEFO from unexpired batches, or from ONE specific batch when batch_id is set."""
        if qty <= 0.0:
            raise ValueError("waste qty must be > 0")
        units = _ing_unit_map()
        if ingredient_id not in units:
            raise ValueError(f"Unknown ingredient_id: {ingredient_id}")
        unit = units[ingredient_id]
        ts = _now_utc()
        batch_label: str | None = None
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if batch_id is not None:
                row = conn.execute(
                    "SELECT * FROM ledger_batches WHERE batch_id = ? LIMIT 1",
                    (int(batch_id),),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Batch {batch_id} not found.")
                if str(row["outlet_id"]) != str(outlet_id):
                    raise PermissionError(f"Batch {batch_id} does not belong to outlet {outlet_id}.")
                if str(row["ingredient_id"]) != str(ingredient_id):
                    raise ValueError(f"Batch {batch_id} belongs to {row['ingredient_id']}, not {ingredient_id}.")
                rem = float(row["remaining_qty"])
                if float(qty) > rem + 1e-6:
                    raise ValueError(f"Cannot discard {qty} {unit}; batch has only {rem:.3f} {unit} left.")
                new_rem = max(0.0, round(rem - float(qty), 6))
                conn.execute(
                    "UPDATE ledger_batches SET remaining_qty = ? WHERE batch_id = ?",
                    (new_rem, int(batch_id)),
                )
                code = (row["batch_code"] or "").strip()
                batch_label = code if code else f"B-{int(batch_id):04d}"
                deducted = round(float(qty), 6)
                ev_note = f"Batch {batch_label} discarded" + (f": {note.strip()}" if note and note.strip() else "")
                exp_val = str(row["expiry_date"])
            else:
                deducted = self._fefo_deduct_conn(
                    conn, outlet_id=outlet_id, ingredient_id=ingredient_id, qty_needed=qty, as_of_date=event_date
                )
                ev_note = note or f"requested={qty}"
                exp_val = None
            cur = conn.execute(
                """
                INSERT INTO stock_ledger_events
                    (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, note, actor, is_demo, timestamp_utc)
                VALUES ('waste', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (event_date, outlet_id, ingredient_id, -deducted, unit, exp_val, ev_note, actor, ts),
            )
            ev_id = int(cur.lastrowid)
            conn.commit()
        return {
            "event_id": ev_id,
            "event_type": "waste",
            "outlet_id": outlet_id,
            "ingredient_id": ingredient_id,
            "batch_id": int(batch_id) if batch_id is not None else None,
            "batch_label": batch_label,
            "requested_qty": float(qty),
            "deducted_qty": deducted,
        }

    def record_physical_count_correction(
        self,
        *,
        event_date: str,
        outlet_id: str,
        ingredient_id: str,
        counted_qty: float,
        expiry_date: str | None = None,
        actor: str = "manager",
        note: str = "",
    ) -> dict[str, Any]:
        """Re-anchor unexpired stock to physical count and log variance = counted - estimated."""
        if counted_qty < 0.0:
            raise ValueError("counted_qty cannot be negative")
        units = _ing_unit_map()
        if ingredient_id not in units:
            raise ValueError(f"Unknown ingredient_id: {ingredient_id}")
        unit = units[ingredient_id]
        ts = _now_utc()

        with sqlite3.connect(self.sqlite_path) as conn:
            cur_est_row = conn.execute(
                """
                SELECT COALESCE(SUM(remaining_qty), 0.0)
                FROM ledger_batches
                WHERE outlet_id = ? AND ingredient_id = ? AND remaining_qty > 0 AND expiry_date >= ?
                """,
                (outlet_id, ingredient_id, event_date),
            ).fetchone()
            est_before = float(cur_est_row[0])
            variance = round(float(counted_qty) - est_before, 6)

            if variance < 0.0:
                self._fefo_deduct_conn(
                    conn, outlet_id=outlet_id, ingredient_id=ingredient_id, qty_needed=-variance, as_of_date=event_date
                )
            elif variance > 0.0:
                if not expiry_date:
                    ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
                    sl = int(ing_df.loc[ing_df["ingredient_id"] == ingredient_id, "shelf_life_days"].iloc[0])
                    expiry_date = (pd.Timestamp(event_date) + pd.Timedelta(days=sl)).strftime("%Y-%m-%d")
                conn.execute(
                    """
                    INSERT INTO ledger_batches
                        (outlet_id, ingredient_id, unit, opening_qty, remaining_qty, received_date, expiry_date, is_demo, note)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (outlet_id, ingredient_id, unit, variance, variance, event_date, expiry_date, note or "physical count adjustment"),
                )

            cur = conn.execute(
                """
                INSERT INTO stock_ledger_events
                    (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, variance_qty, note, actor, is_demo, timestamp_utc)
                VALUES ('physical_count_correction', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (event_date, outlet_id, ingredient_id, variance, unit, expiry_date, variance, note, actor, ts),
            )
            ev_id = int(cur.lastrowid)
            conn.commit()
        return {
            "event_id": ev_id,
            "event_type": "physical_count_correction",
            "outlet_id": outlet_id,
            "ingredient_id": ingredient_id,
            "estimated_before": round(est_before, 4),
            "counted_qty": round(float(counted_qty), 4),
            "variance_qty": round(variance, 4),
        }

    def apply_sales_depletion(
        self,
        sales_df: pd.DataFrame,
        *,
        recipes_df: pd.DataFrame | None = None,
    ) -> dict[str, Any]:
        """Automatically deplete ``sales * recipes`` FEFO — STRICTLY ONCE per ``(sale_date, outlet_id)``.

        Re-running or re-uploading the same date/outlet is safely skipped!
        """
        if sales_df.empty:
            return {"applied_pairs": 0, "skipped_already_applied": 0, "total_depleted_qty": 0.0}
        if recipes_df is None:
            recipes_df = read_csv_safe(config.RECIPES_CSV)
        units = _ing_unit_map()

        sdf = sales_df[["date", "outlet_id", "menu_item_id", "demand_quantity"]].copy()
        sdf["date"] = pd.to_datetime(sdf["date"]).dt.strftime("%Y-%m-%d")
        sdf["demand_quantity"] = sdf["demand_quantity"].astype(float)

        applied_pairs = 0
        skipped_pairs = 0
        total_depleted = 0.0
        ts = _now_utc()

        with sqlite3.connect(self.sqlite_path) as conn:
            for (sale_date, outlet_id), grp in sdf.groupby(["date", "outlet_id"]):
                already = conn.execute(
                    "SELECT 1 FROM sales_depletion_applied WHERE sale_date = ? AND outlet_id = ?",
                    (str(sale_date), str(outlet_id)),
                ).fetchone()
                if already is not None:
                    skipped_pairs += 1
                    continue

                joined = grp.merge(
                    recipes_df[["menu_item_id", "ingredient_id", "qty_per_serving"]],
                    on="menu_item_id",
                    how="inner",
                )
                joined["need"] = joined["demand_quantity"] * joined["qty_per_serving"].astype(float)
                ing_need = joined.groupby("ingredient_id")["need"].sum().to_dict()

                pair_dep = 0.0
                for iid, need_q in ing_need.items():
                    need_f = float(need_q)
                    if need_f <= 0.0:
                        continue
                    dep = self._fefo_deduct_conn(
                        conn,
                        outlet_id=str(outlet_id),
                        ingredient_id=str(iid),
                        qty_needed=need_f,
                        as_of_date=str(sale_date),
                    )
                    if dep > 0.0:
                        conn.execute(
                            """
                            INSERT INTO stock_ledger_events
                                (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, note, actor, is_demo, timestamp_utc)
                            VALUES ('sales_depletion', ?, ?, ?, ?, ?, ?, 'auto_sales', 0, ?)
                            """,
                            (str(sale_date), str(outlet_id), str(iid), -dep, units.get(str(iid), ""), f"recipe_need={need_f:.3f}", ts),
                        )
                        pair_dep += dep

                conn.execute(
                    """
                    INSERT INTO sales_depletion_applied (sale_date, outlet_id, sales_rows, total_depleted_qty, applied_at_utc)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (str(sale_date), str(outlet_id), int(len(grp)), round(pair_dep, 6), ts),
                )
                applied_pairs += 1
                total_depleted += pair_dep
            conn.commit()

        return {
            "applied_pairs": applied_pairs,
            "skipped_already_applied": skipped_pairs,
            "total_depleted_qty": round(total_depleted, 4),
        }

    def deplete_for_customer_order(
        self,
        *,
        outlet_id: str,
        order_number: str,
        items: list[dict[str, Any]],
        as_of_date: str,
        actor: str = "system",
    ) -> float:
        """Deduct recipe ingredients FEFO from unexpired batches for a served customer order.

        Returns total ingredient quantity actually deducted (0.0 if no stock batches exist).
        """
        if not items:
            return 0.0
        recipes_path = config.RECIPES_CSV
        if not recipes_path.exists():
            return 0.0
        recipes_df = read_csv_safe(recipes_path)
        units = _ing_unit_map()

        ing_need: dict[str, float] = {}
        for item in items:
            mid = str(item["menu_item_id"])
            qty = float(item["qty"])
            if qty <= 0.0:
                continue
            sub = recipes_df.loc[recipes_df["menu_item_id"].astype(str) == mid]
            for r in sub.itertuples(index=False):
                iid = str(r.ingredient_id)
                ing_need[iid] = ing_need.get(iid, 0.0) + qty * float(r.qty_per_serving)

        if not ing_need:
            return 0.0

        ts = _now_utc()
        total_dep = 0.0
        with sqlite3.connect(self.sqlite_path) as conn:
            for iid, need_f in ing_need.items():
                if need_f <= 0.0:
                    continue
                dep = self._fefo_deduct_conn(
                    conn,
                    outlet_id=str(outlet_id),
                    ingredient_id=iid,
                    qty_needed=need_f,
                    as_of_date=str(as_of_date)[:10],
                )
                if dep > 0.0:
                    conn.execute(
                        """
                        INSERT INTO stock_ledger_events
                            (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, note, actor, is_demo, timestamp_utc)
                        VALUES ('sales_depletion', ?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            str(as_of_date)[:10],
                            str(outlet_id),
                            iid,
                            -dep,
                            units.get(iid, ""),
                            f"customer_order={order_number}",
                            actor,
                            ts,
                        ),
                    )
                    total_dep += dep
            conn.commit()
        return round(total_dep, 6)

    def add_po_to_pipeline(
        self,
        *,
        po_id: str,
        outlet_id: str,
        ingredient_id: str,
        supplier_id: str,
        quantity: float,
        unit: str,
        unit_price: float,
        expected_arrival_date: str,
        status: str = "draft",
        created_by: str = "manager",
        note: str = "",
        is_demo: bool = False,
    ) -> dict[str, Any]:
        if status not in ("draft", "approved", "sent"):
            raise ValueError(f"Initial PO pipeline status must be draft/approved/sent, got '{status}'")
        ts = _now_utc()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute(
                """
                INSERT INTO ledger_po_pipeline
                    (po_id, outlet_id, ingredient_id, supplier_id, quantity, unit, unit_price, total_cost, expected_arrival_date, status, is_demo, created_by, created_at_utc, updated_at_utc, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (po_id, outlet_id, ingredient_id, supplier_id, float(quantity), unit, float(unit_price), round(float(quantity) * float(unit_price), 2), expected_arrival_date, status, int(is_demo), created_by, ts, ts, note),
            )
            conn.commit()
        return {"po_id": po_id, "status": status, "quantity": float(quantity), "outlet_id": outlet_id, "ingredient_id": ingredient_id}

    def get_open_on_order_map(self, outlet_id: str | None = None) -> dict[tuple[str, str], float]:
        """Open on-order quantities (statuses: draft, approved, sent — excludes received/rejected)."""
        with sqlite3.connect(self.sqlite_path) as conn:
            if outlet_id:
                rows = conn.execute(
                    """
                    SELECT outlet_id, ingredient_id, SUM(quantity)
                    FROM ledger_po_pipeline
                    WHERE outlet_id = ? AND status IN ('draft', 'approved', 'sent')
                    GROUP BY outlet_id, ingredient_id
                    """,
                    (outlet_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT outlet_id, ingredient_id, SUM(quantity)
                    FROM ledger_po_pipeline
                    WHERE status IN ('draft', 'approved', 'sent')
                    GROUP BY outlet_id, ingredient_id
                    """
                ).fetchall()
        return {(str(o), str(i)): float(q) for o, i, q in rows}

    def get_po_pipeline(self, outlet_id: str | None = None) -> list[dict[str, Any]]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if outlet_id:
                rows = conn.execute("SELECT * FROM ledger_po_pipeline WHERE outlet_id = ? ORDER BY created_at_utc DESC", (outlet_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM ledger_po_pipeline ORDER BY created_at_utc DESC").fetchall()
        return [dict(r) for r in rows]

    def get_batches_df(self, outlet_id: str | None = None) -> pd.DataFrame:
        with sqlite3.connect(self.sqlite_path) as conn:
            if outlet_id:
                df = pd.read_sql_query(
                    "SELECT batch_id, batch_code, outlet_id, ingredient_id, unit, opening_qty, remaining_qty AS available_qty, received_date, expiry_date, is_demo, note FROM ledger_batches WHERE outlet_id = ? AND remaining_qty > 0 ORDER BY expiry_date ASC, batch_id ASC",
                    conn,
                    params=(outlet_id,),
                )
            else:
                df = pd.read_sql_query(
                    "SELECT batch_id, batch_code, outlet_id, ingredient_id, unit, opening_qty, remaining_qty AS available_qty, received_date, expiry_date, is_demo, note FROM ledger_batches WHERE remaining_qty > 0 ORDER BY outlet_id, expiry_date ASC, batch_id ASC",
                    conn,
                )
        if not df.empty:
            df["batch_label"] = [
                str(code).strip() if code and str(code).strip() and str(code) != "nan" else f"B-{int(bid):04d}"
                for bid, code in zip(df["batch_id"], df["batch_code"])
            ]
        else:
            df["batch_label"] = pd.Series(dtype=str)
        return df

    def get_batches_for_outlet(
        self,
        outlet_id: str,
        *,
        as_of_date: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Return active batches grouped by ingredient_id with days_left and status (ok/use_first/expired)."""
        from src.orders import sales_progress
        as_of_d = date.fromisoformat((as_of_date or sales_progress.today_local_str())[:10])
        df = self.get_batches_df(outlet_id)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in df.itertuples(index=False):
            exp_str = str(row.expiry_date)[:10]
            try:
                days_left = (date.fromisoformat(exp_str) - as_of_d).days
            except ValueError:
                days_left = 0
            if days_left < 0:
                status = "expired"
            elif days_left <= 3:
                status = "use_first"
            else:
                status = "ok"
            iid = str(row.ingredient_id)
            grouped.setdefault(iid, []).append({
                "batch_id": int(row.batch_id),
                "batch_label": str(row.batch_label),
                "batch_code": str(row.batch_code).strip() if row.batch_code and str(row.batch_code) != "nan" else None,
                "outlet_id": str(row.outlet_id),
                "ingredient_id": iid,
                "unit": str(row.unit),
                "opening_qty": round(float(row.opening_qty), 3),
                "remaining_qty": round(float(row.available_qty), 3),
                "received_date": str(row.received_date),
                "expiry_date": exp_str,
                "days_left": int(days_left),
                "status": status,
                "note": str(row.note or ""),
            })
        return grouped

    def get_estimated_balances(self, outlet_id: str, *, as_of_date: str | None = None) -> list[dict[str, Any]]:
        """Return estimated stock per ingredient with expired qty separated, on-order qty, batch list & last count."""
        from src.orders import sales_progress
        as_of = as_of_date or sales_progress.today_local_str()
        ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
        on_order = self.get_open_on_order_map(outlet_id)
        batches_by_ing = self.get_batches_for_outlet(outlet_id, as_of_date=as_of)

        with sqlite3.connect(self.sqlite_path) as conn:
            batch_rows = conn.execute(
                """
                SELECT ingredient_id,
                       SUM(CASE WHEN expiry_date >= ? THEN remaining_qty ELSE 0.0 END) AS usable_est,
                       SUM(CASE WHEN expiry_date < ? THEN remaining_qty ELSE 0.0 END) AS expired_qty,
                       MIN(CASE WHEN expiry_date >= ? AND remaining_qty > 0 THEN expiry_date ELSE NULL END) AS earliest_expiry
                FROM ledger_batches
                WHERE outlet_id = ? AND remaining_qty > 0
                GROUP BY ingredient_id
                """,
                (as_of, as_of, as_of, outlet_id),
            ).fetchall()
            b_map = {str(i): (float(u), float(e), ee) for i, u, e, ee in batch_rows}

            # Last physical count correction per ingredient
            pc_rows = conn.execute(
                """
                SELECT ingredient_id, event_date, variance_qty
                FROM stock_ledger_events
                WHERE outlet_id = ? AND event_type = 'physical_count_correction'
                ORDER BY event_id ASC
                """,
                (outlet_id,),
            ).fetchall()
            pc_map = {str(i): (str(d), float(v or 0.0)) for i, d, v in pc_rows}

        out = []
        for r in ing.itertuples(index=False):
            iid = str(r.ingredient_id)
            usable, expired, earliest = b_map.get(iid, (0.0, 0.0, None))
            oo = on_order.get((outlet_id, iid), 0.0)
            pc_d, pc_var = pc_map.get(iid, (None, None))
            ing_batches = batches_by_ing.get(iid, [])
            active_batches = [b for b in ing_batches if b["status"] != "expired"]
            has_use_first = any(b["status"] == "use_first" for b in ing_batches)
            if expired > 0 and usable <= 0:
                summary_status = "expired"
            elif has_use_first:
                summary_status = "use_first"
            elif usable <= 0:
                summary_status = "empty"
            else:
                summary_status = "ok"
            out.append({
                "outlet_id": outlet_id,
                "ingredient_id": iid,
                "ingredient_name": str(r.ingredient_name),
                "unit": str(r.unit),
                "estimated_stock_qty": round(usable, 3),
                "expired_qty_excluded": round(expired, 3),
                "earliest_expiry_date": earliest,
                "on_order_qty": round(oo, 3),
                "inventory_position_qty": round(usable + oo, 3),
                "last_physical_count_date": pc_d,
                "last_physical_variance_qty": round(pc_var, 3) if pc_var is not None else None,
                "batch_count": len(ing_batches),
                "active_batch_count": len(active_batches),
                "status": summary_status,
                "batches": ing_batches,
                "label": "Estimated stock",
            })
        return out

    def get_ingredient_reconciliation(
        self,
        outlet_id: str,
        ingredient_id: str,
        *,
        as_of_date: str | None = None,
    ) -> dict[str, Any]:
        """Exact ledger reconciliation for one ingredient: opening + delivery - sales×recipe - waste (+ count adj) = current."""
        from src.orders import sales_progress
        as_of = as_of_date or sales_progress.today_local_str()
        ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id")
        if ingredient_id not in ing.index:
            raise ValueError(f"Unknown ingredient_id: {ingredient_id}")
        ing_name = str(ing.loc[ingredient_id, "ingredient_name"])
        unit = str(ing.loc[ingredient_id, "unit"])

        with sqlite3.connect(self.sqlite_path) as conn:
            ev_rows = conn.execute(
                """
                SELECT event_type, event_date, qty_delta, expiry_date, note, actor
                FROM stock_ledger_events
                WHERE outlet_id = ? AND ingredient_id = ?
                ORDER BY event_date ASC, event_id ASC
                """,
                (outlet_id, ingredient_id),
            ).fetchall()

            b_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN expiry_date >= ? THEN remaining_qty ELSE 0.0 END), 0.0),
                    COALESCE(SUM(CASE WHEN expiry_date < ? THEN remaining_qty ELSE 0.0 END), 0.0)
                FROM ledger_batches
                WHERE outlet_id = ? AND ingredient_id = ? AND remaining_qty > 0
                """,
                (as_of, as_of, outlet_id, ingredient_id),
            ).fetchone()
            usable_est = float(b_row[0])
            expired_excl = float(b_row[1])

        opening_usable = 0.0
        opening_expired = 0.0
        delivery_qty = 0.0
        sales_dep_qty = 0.0
        waste_qty = 0.0
        pc_adj_qty = 0.0
        sales_dates: list[dict[str, Any]] = []

        for etype, edate, delta, exp, note, actor in ev_rows:
            d = float(delta)
            if etype == "opening_count":
                if exp and str(exp) < as_of:
                    opening_expired += d
                else:
                    opening_usable += d
            elif etype == "delivery":
                delivery_qty += d
            elif etype == "sales_depletion":
                sales_dep_qty += abs(d)
                sales_dates.append({"date": str(edate), "qty": round(abs(d), 3), "note": str(note)})
            elif etype == "waste":
                waste_qty += abs(d)
            elif etype == "physical_count_correction":
                pc_adj_qty += d

        computed_usable = round(opening_usable + delivery_qty - sales_dep_qty - waste_qty + pc_adj_qty, 4)
        diff = round(computed_usable - usable_est, 4)
        parts = [f"Opening {opening_usable:.2f} {unit}"]
        if delivery_qty > 0:
            parts.append(f"+ Deliveries {delivery_qty:.2f} {unit}")
        parts.append(f"− Sales × recipe {sales_dep_qty:.2f} {unit}")
        parts.append(f"− Waste {waste_qty:.2f} {unit}")
        if abs(pc_adj_qty) > 1e-6:
            sign = "+" if pc_adj_qty > 0 else "−"
            parts.append(f"{sign} Count adj {abs(pc_adj_qty):.2f} {unit}")
        formula_text = " ".join(parts) + f" = Current estimated stock {usable_est:.2f} {unit}"

        return {
            "outlet_id": outlet_id,
            "ingredient_id": ingredient_id,
            "ingredient_name": ing_name,
            "unit": unit,
            "as_of_date": as_of,
            "opening_qty": round(opening_usable, 3),
            "opening_expired_qty": round(opening_expired, 3),
            "delivery_qty": round(delivery_qty, 3),
            "sales_depletion_qty": round(sales_dep_qty, 3),
            "sales_depletion_by_date": sales_dates,
            "waste_qty": round(waste_qty, 3),
            "physical_adjustment_qty": round(pc_adj_qty, 3),
            "expired_qty_excluded": round(expired_excl, 3),
            "estimated_stock_qty": round(usable_est, 3),
            "identity_check_diff": diff,
            "formula_text": formula_text,
        }

    def get_events(self, outlet_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if outlet_id:
                rows = conn.execute(
                    "SELECT * FROM stock_ledger_events WHERE outlet_id = ? ORDER BY event_id DESC LIMIT ?",
                    (outlet_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM stock_ledger_events ORDER BY event_id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    def get_applied_sales_depletions(self, outlet_id: str | None = None) -> list[dict[str, Any]]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if outlet_id:
                rows = conn.execute(
                    "SELECT * FROM sales_depletion_applied WHERE outlet_id = ? ORDER BY sale_date DESC",
                    (outlet_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM sales_depletion_applied ORDER BY sale_date DESC").fetchall()
        return [dict(r) for r in rows]
