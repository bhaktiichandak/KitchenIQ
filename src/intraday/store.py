"""Isolated SQLite store for Phase 1 Intraday Replan (anomaly logs + demo hourly orders).

Database path: ``data/simulated/intraday_replan_v1.sqlite`` (explicitly gitignored).
NEVER writes into ``customer_orders`` or ``real_daily_sales`` — demo hourly orders are
strictly isolated in ``demo_hourly_orders`` with ``is_demo = 1``.
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.intraday.config import DEFAULT_INTRADAY_DB

VALID_REASONS = ("event", "weather", "promo", "other")

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS intraday_anomaly_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        outlet_id TEXT NOT NULL,
        sale_date TEXT NOT NULL,
        direction TEXT NOT NULL CHECK (direction IN ('above', 'below')),
        evaluated_through_hour INTEGER NOT NULL,
        completed_hours INTEGER NOT NULL,
        actual_so_far REAL NOT NULL,
        expected_so_far REAL NOT NULL,
        miss_pct REAL NOT NULL,
        old_forecast_p50 REAL NOT NULL,
        new_forecast_p50 REAL NOT NULL,
        multiplier REAL NOT NULL,
        data_source TEXT NOT NULL,
        is_demo INTEGER NOT NULL DEFAULT 0,
        reason_tag TEXT CHECK (reason_tag IS NULL OR reason_tag IN ('event', 'weather', 'promo', 'other')),
        reason_note TEXT NOT NULL DEFAULT '',
        logged_by TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        UNIQUE (outlet_id, sale_date, data_source)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS demo_hourly_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        outlet_id TEXT NOT NULL,
        sale_date TEXT NOT NULL,
        scenario TEXT NOT NULL CHECK (scenario IN ('busy_day', 'slow_day')),
        hour_local INTEGER NOT NULL CHECK (hour_local >= 0 AND hour_local <= 23),
        menu_item_id TEXT NOT NULL,
        menu_item_name TEXT NOT NULL,
        qty INTEGER NOT NULL CHECK (qty > 0),
        revenue_inr REAL NOT NULL,
        is_demo INTEGER NOT NULL DEFAULT 1,
        created_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS intraday_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        action TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        actor TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        detail TEXT NOT NULL,
        created_at_utc TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_intraday_anom_outlet ON intraday_anomaly_logs (outlet_id, sale_date DESC);",
    "CREATE INDEX IF NOT EXISTS idx_demo_hourly_osd ON demo_hourly_orders (outlet_id, sale_date, hour_local);",
)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def backup_sqlite_if_exists(sqlite_path: Path) -> Path | None:
    """Create a timestamped backup copy before modifying an existing SQLite database."""
    if not sqlite_path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bak = sqlite_path.with_name(f"{sqlite_path.name}.bak.{stamp}")
    shutil.copy2(sqlite_path, bak)
    return bak


class IntradayStore:
    """SQLite persistence for flagged anomaly days, manager labels, and isolated demo hourly orders."""

    def __init__(self, sqlite_path: Path = DEFAULT_INTRADAY_DB) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
            conn.commit()

    def log_anomaly(
        self,
        *,
        outlet_id: str,
        sale_date: str,
        direction: str,
        evaluated_through_hour: int,
        completed_hours: int,
        actual_so_far: float,
        expected_so_far: float,
        miss_pct: float,
        old_forecast_p50: float,
        new_forecast_p50: float,
        multiplier: float,
        data_source: str,
        is_demo: bool,
    ) -> dict[str, Any]:
        """Insert or update today's flagged anomaly record without overwriting a manager's reason."""
        now = _now_utc_iso()
        oid = str(outlet_id).strip().upper()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO intraday_anomaly_logs (
                    outlet_id, sale_date, direction, evaluated_through_hour, completed_hours,
                    actual_so_far, expected_so_far, miss_pct, old_forecast_p50, new_forecast_p50,
                    multiplier, data_source, is_demo, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(outlet_id, sale_date, data_source) DO UPDATE SET
                    direction = excluded.direction,
                    evaluated_through_hour = excluded.evaluated_through_hour,
                    completed_hours = excluded.completed_hours,
                    actual_so_far = excluded.actual_so_far,
                    expected_so_far = excluded.expected_so_far,
                    miss_pct = excluded.miss_pct,
                    old_forecast_p50 = excluded.old_forecast_p50,
                    new_forecast_p50 = excluded.new_forecast_p50,
                    multiplier = excluded.multiplier,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    oid,
                    sale_date,
                    direction,
                    int(evaluated_through_hour),
                    int(completed_hours),
                    round(float(actual_so_far), 2),
                    round(float(expected_so_far), 2),
                    round(float(miss_pct), 2),
                    round(float(old_forecast_p50), 2),
                    round(float(new_forecast_p50), 2),
                    round(float(multiplier), 4),
                    data_source,
                    1 if is_demo else 0,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM intraday_anomaly_logs WHERE outlet_id = ? AND sale_date = ? AND data_source = ?",
                (oid, sale_date, data_source),
            ).fetchone()
            conn.commit()
        return dict(row) if row else {}

    def list_anomalies(self, *, outlet_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if outlet_id:
                rows = conn.execute(
                    "SELECT * FROM intraday_anomaly_logs WHERE outlet_id = ? ORDER BY sale_date DESC, id DESC LIMIT ?",
                    (str(outlet_id).strip().upper(), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM intraday_anomaly_logs ORDER BY sale_date DESC, id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [dict(r) for r in rows]

    def set_anomaly_reason(
        self,
        *,
        log_id: int,
        reason_tag: str,
        reason_note: str,
        actor: str,
        actor_role: str,
    ) -> dict[str, Any]:
        tag = str(reason_tag).strip().lower()
        if tag not in VALID_REASONS:
            raise ValueError(f"reason_tag must be one of {VALID_REASONS}.")
        now = _now_utc_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM intraday_anomaly_logs WHERE id = ?", (int(log_id),)).fetchone()
            if existing is None:
                raise KeyError(f"Anomaly log {log_id} not found.")
            clean_note = str(reason_note or "").strip()[:300]
            conn.execute(
                """
                UPDATE intraday_anomaly_logs
                SET reason_tag = ?, reason_note = ?, logged_by = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (tag, clean_note, actor, now, int(log_id)),
            )
            conn.execute(
                """
                INSERT INTO intraday_audit_log (action, outlet_id, actor, actor_role, detail, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "anomaly_reason_logged",
                    str(existing["outlet_id"]),
                    actor,
                    actor_role,
                    f"log_id={log_id} tag={tag} note={clean_note}",
                    now,
                ),
            )
            updated = conn.execute("SELECT * FROM intraday_anomaly_logs WHERE id = ?", (int(log_id),)).fetchone()
            conn.commit()
        return dict(updated)

    def replace_demo_orders(
        self,
        *,
        outlet_id: str,
        sale_date: str,
        scenario: str,
        rows: list[dict[str, Any]],
        actor: str,
        actor_role: str,
    ) -> int:
        if scenario not in ("busy_day", "slow_day"):
            raise ValueError("scenario must be 'busy_day' or 'slow_day'.")
        oid = str(outlet_id).strip().upper()
        now = _now_utc_iso()
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM demo_hourly_orders WHERE outlet_id = ? AND sale_date = ?",
                (oid, sale_date),
            )
            conn.executemany(
                """
                INSERT INTO demo_hourly_orders
                    (outlet_id, sale_date, scenario, hour_local, menu_item_id, menu_item_name, qty, revenue_inr, is_demo, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                [
                    (
                        oid,
                        sale_date,
                        scenario,
                        int(r["hour_local"]),
                        str(r["menu_item_id"]),
                        str(r["menu_item_name"]),
                        int(r["qty"]),
                        round(float(r["revenue_inr"]), 2),
                        now,
                    )
                    for r in rows
                    if int(r["qty"]) > 0
                ],
            )
            conn.execute(
                """
                INSERT INTO intraday_audit_log (action, outlet_id, actor, actor_role, detail, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("demo_hourly_seeded", oid, actor, actor_role, f"date={sale_date} scenario={scenario} rows={len(rows)}", now),
            )
            conn.commit()
        return len(rows)

    def clear_demo_orders(
        self,
        *,
        outlet_id: str,
        sale_date: str | None = None,
        actor: str = "system",
        actor_role: str = "system",
    ) -> int:
        oid = str(outlet_id).strip().upper()
        now = _now_utc_iso()
        with self._connect() as conn:
            if sale_date:
                cur = conn.execute(
                    "DELETE FROM demo_hourly_orders WHERE outlet_id = ? AND sale_date = ?",
                    (oid, sale_date),
                )
            else:
                cur = conn.execute("DELETE FROM demo_hourly_orders WHERE outlet_id = ?", (oid,))
            deleted = cur.rowcount or 0
            conn.execute(
                """
                INSERT INTO intraday_audit_log (action, outlet_id, actor, actor_role, detail, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("demo_hourly_cleared", oid, actor, actor_role, f"date={sale_date or 'all'} deleted={deleted}", now),
            )
            conn.commit()
        return deleted

    def get_demo_orders(self, *, outlet_id: str, sale_date: str) -> tuple[str | None, list[dict[str, Any]]]:
        oid = str(outlet_id).strip().upper()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT scenario, hour_local, menu_item_id, menu_item_name, qty, revenue_inr
                FROM demo_hourly_orders
                WHERE outlet_id = ? AND sale_date = ?
                ORDER BY hour_local ASC, menu_item_id ASC
                """,
                (oid, sale_date),
            ).fetchall()
        if not rows:
            return None, []
        return str(rows[0]["scenario"]), [dict(r) for r in rows]

    def has_demo_orders(self, *, outlet_id: str, sale_date: str) -> str | None:
        oid = str(outlet_id).strip().upper()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT scenario FROM demo_hourly_orders WHERE outlet_id = ? AND sale_date = ? LIMIT 1",
                (oid, sale_date),
            ).fetchone()
        return str(row["scenario"]) if row else None
