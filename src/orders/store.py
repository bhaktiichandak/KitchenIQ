"""SQLite store for Customer Menu selections, orders, live manager notifications & GST billing.

SECURITY & INVARIANTS:
- All prices, offer discounts, CGST/SGST, and grand totals are computed ONLY on the server.
- Customer lookup requires the random ``order_token`` issued on order placement.
- Customer-facing payloads strictly whitelist public fields (zero cost, margin, stock batch,
  ingredient, forecast, or "expiry" strings).
- Rapid selection pings for the same ``(session_id, menu_item_id)`` are debounced (10s)
  so tapping ``+`` does not spam the manager notification bell.
- Billing is strictly single-shot (double-billing returns ``OrderConflictError`` -> HTTP 409).
- Sequential human-friendly numbers: ``ORD-0001`` and ``INV-0001``.
- Local prototype only: payment recording is simulated (cash/upi/card) with no real gateway
  and no card details stored.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from src import config

DEFAULT_ORDERS_DB: Path = config.SIMULATED_DATA_DIR / "customer_orders_v1.sqlite"
DEFAULT_GST_RATE_PCT: float = 5.0  # 2.5% CGST + 2.5% SGST
SELECTION_DEBOUNCE_SECONDS: int = 10

# Abuse-prevention limits for public customer ordering endpoints
MAX_CUSTOMER_BODY_BYTES: int = 16 * 1024  # 16 KB
MAX_ORDER_ITEMS: int = 15
MAX_ITEM_QTY: int = 10
MAX_ORDER_TOTAL_QTY: int = 25
MAX_OPEN_ORDERS_PER_TABLE: int = 3
DUP_ORDER_WINDOW_SECONDS: int = 15

RATE_MENU_PER_IP_MIN: int = 60
RATE_ORDER_GET_PER_IP_MIN: int = 60
RATE_SELECT_PER_IP_MIN: int = 30
RATE_SELECT_PER_TABLE_MIN: int = 20
RATE_ORDER_POST_PER_IP_MIN: int = 10
RATE_ORDER_POST_PER_TABLE_10MIN: int = 5

OrderStatus = Literal["placed", "preparing", "ready", "served", "billed", "cancelled"]
PaymentMethod = Literal["cash", "upi", "card"]

VALID_TRANSITIONS: dict[str, set[str]] = {
    "placed": {"preparing", "ready", "cancelled"},
    "preparing": {"ready", "served", "cancelled"},
    "ready": {"served", "cancelled"},
    "served": set(),  # moves to 'billed' only via generate_bill()
    "billed": set(),
    "cancelled": set(),
}

ORDERS_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS customer_selection_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        outlet_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        table_label TEXT NOT NULL,
        menu_item_id TEXT NOT NULL,
        menu_item_name TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('selected', 'removed')),
        qty INTEGER NOT NULL,
        created_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS customer_orders (
        order_id TEXT PRIMARY KEY,
        order_number TEXT NOT NULL UNIQUE,
        order_token TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        outlet_name TEXT NOT NULL,
        table_label TEXT NOT NULL,
        customer_name TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL CHECK (status IN ('placed', 'preparing', 'ready', 'served', 'billed', 'cancelled')),
        subtotal_inr REAL NOT NULL,
        discount_inr REAL NOT NULL,
        tax_rate_pct REAL NOT NULL,
        cgst_inr REAL NOT NULL,
        sgst_inr REAL NOT NULL,
        grand_total_inr REAL NOT NULL,
        stock_depleted INTEGER NOT NULL DEFAULT 0,
        stock_depleted_qty REAL NOT NULL DEFAULT 0.0,
        idempotency_key TEXT,
        items_fingerprint TEXT NOT NULL DEFAULT '',
        handled_by TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS customer_order_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id TEXT NOT NULL,
        menu_item_id TEXT NOT NULL,
        menu_item_name TEXT NOT NULL,
        qty INTEGER NOT NULL CHECK (qty > 0),
        unit_regular_price_inr REAL NOT NULL,
        unit_final_price_inr REAL NOT NULL,
        offer_id TEXT,
        offer_label TEXT,
        line_total_inr REAL NOT NULL,
        FOREIGN KEY (order_id) REFERENCES customer_orders (order_id) ON DELETE CASCADE
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS customer_bills (
        invoice_number TEXT PRIMARY KEY,
        order_id TEXT NOT NULL UNIQUE,
        payment_method TEXT NOT NULL CHECK (payment_method IN ('cash', 'upi', 'card')),
        payment_status TEXT NOT NULL CHECK (payment_status IN ('paid')),
        amount_paid_inr REAL NOT NULL,
        billed_by TEXT NOT NULL,
        paid_at_utc TEXT NOT NULL,
        FOREIGN KEY (order_id) REFERENCES customer_orders (order_id) ON DELETE CASCADE
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS manager_notifications (
        notif_id INTEGER PRIMARY KEY AUTOINCREMENT,
        outlet_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('item_selected', 'order_placed', 'order_cancelled', 'bill_paid')),
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        order_id TEXT,
        menu_item_name TEXT,
        is_read INTEGER NOT NULL DEFAULT 0,
        read_by TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS order_counters (
        name TEXT PRIMARY KEY,
        val INTEGER NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS customer_rate_limits (
        hit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        bucket_key TEXT NOT NULL,
        hit_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS real_daily_sales (
        sale_date TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        menu_item_id TEXT NOT NULL,
        menu_item_name TEXT NOT NULL,
        qty_sold INTEGER NOT NULL DEFAULT 0,
        gross_revenue_inr REAL NOT NULL DEFAULT 0.0,
        discount_inr REAL NOT NULL DEFAULT 0.0,
        net_revenue_inr REAL NOT NULL DEFAULT 0.0,
        order_count INTEGER NOT NULL DEFAULT 0,
        data_source TEXT NOT NULL DEFAULT 'real_qr_orders',
        is_synthetic INTEGER NOT NULL DEFAULT 0,
        updated_at_utc TEXT NOT NULL,
        PRIMARY KEY (sale_date, outlet_id, menu_item_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS real_sales_order_links (
        order_id TEXT PRIMARY KEY,
        sale_date TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        status_at_sync TEXT NOT NULL,
        synced_at_utc TEXT NOT NULL,
        FOREIGN KEY (order_id) REFERENCES customer_orders (order_id) ON DELETE CASCADE
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_cust_orders_outlet ON customer_orders (outlet_id, created_at_utc DESC);",
    "CREATE INDEX IF NOT EXISTS idx_mgr_notif_outlet ON manager_notifications (outlet_id, is_read, created_at_utc DESC);",
    "CREATE INDEX IF NOT EXISTS idx_sel_events_debounce ON customer_selection_events (outlet_id, session_id, menu_item_id, created_at_utc DESC);",
    "CREATE INDEX IF NOT EXISTS idx_cust_rl_bucket_time ON customer_rate_limits (bucket_key, hit_at_utc DESC);",
    "CREATE INDEX IF NOT EXISTS idx_real_daily_sales_od ON real_daily_sales (outlet_id, sale_date DESC);",
)


class OrderConflictError(Exception):
    """Raised on invalid status transition, duplicate submit, table cap, or double-billing (HTTP 409)."""


class OrderRateLimitError(Exception):
    """Raised when a public customer rate limit is exceeded (HTTP 429)."""

    def __init__(self, message: str, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class OrderNotFoundError(Exception):
    """Raised when an order does not exist (HTTP 404)."""


class OrderAuthError(Exception):
    """Raised when customer order token does not match (HTTP 403)."""


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _next_counter(conn: sqlite3.Connection, name: str, prefix: str) -> str:
    conn.execute(
        "INSERT OR IGNORE INTO order_counters (name, val) VALUES (?, 0)",
        (name,),
    )
    conn.execute("UPDATE order_counters SET val = val + 1 WHERE name = ?", (name,))
    val = int(conn.execute("SELECT val FROM order_counters WHERE name = ?", (name,)).fetchone()[0])
    return f"{prefix}-{val:04d}"


def _format_inr_plain(amount: float) -> str:
    return f"₹{amount:,.2f}"


class CustomerOrderStore:
    """Thread-safe SQLite store for customer menu ordering, notifications & GST billing."""

    def __init__(self, sqlite_path: Path = DEFAULT_ORDERS_DB) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            for stmt in ORDERS_DDL:
                conn.execute(stmt)
            # Safe idempotent migration for pre-hardening DBs
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(customer_orders)").fetchall()}
            if "idempotency_key" not in cols:
                conn.execute("ALTER TABLE customer_orders ADD COLUMN idempotency_key TEXT;")
            if "items_fingerprint" not in cols:
                conn.execute("ALTER TABLE customer_orders ADD COLUMN items_fingerprint TEXT NOT NULL DEFAULT '';")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_cust_orders_idem "
                "ON customer_orders (outlet_id, idempotency_key) WHERE idempotency_key IS NOT NULL;"
            )

    def check_rate_limit(
        self,
        *,
        bucket_key: str,
        max_hits: int,
        window_seconds: int,
        label: str = "Too many requests",
    ) -> None:
        """Record a hit and raise OrderRateLimitError if bucket exceeds max_hits in window_seconds."""
        now = _now_utc()
        cutoff = (now - timedelta(seconds=window_seconds)).isoformat()
        prune_before = (now - timedelta(hours=1)).isoformat()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("DELETE FROM customer_rate_limits WHERE hit_at_utc < ?", (prune_before,))
            row = conn.execute(
                """
                SELECT COUNT(*), MIN(hit_at_utc)
                FROM customer_rate_limits
                WHERE bucket_key = ? AND hit_at_utc >= ?
                """,
                (bucket_key, cutoff),
            ).fetchone()
            cnt = int(row[0] or 0)
            oldest_iso = row[1]
            if cnt >= max_hits:
                retry = window_seconds
                if oldest_iso:
                    try:
                        oldest = datetime.fromisoformat(str(oldest_iso))
                        retry = max(1, int((oldest + timedelta(seconds=window_seconds) - now).total_seconds()))
                    except ValueError:
                        retry = window_seconds
                raise OrderRateLimitError(f"{label}. Please wait and try again.", retry_after_seconds=retry)
            conn.execute(
                "INSERT INTO customer_rate_limits (bucket_key, hit_at_utc) VALUES (?, ?)",
                (bucket_key, now.isoformat()),
            )
            conn.commit()

    def record_item_selection(
        self,
        *,
        outlet_id: str,
        session_id: str,
        table_label: str,
        menu_item_id: str,
        menu_item_name: str,
        action: Literal["selected", "removed"],
        qty: int,
    ) -> dict[str, Any]:
        """Log customer dish selection and emit a debounced manager notification."""
        now = _now_utc()
        now_str = now.isoformat()
        clean_table = table_label.strip()[:40] or "Walk-in"
        clean_session = session_id.strip()[:80]
        notified = False
        notif_id: int | None = None

        with sqlite3.connect(self.sqlite_path) as conn:
            # Debounce repeated 'selected' pings for same (session, dish) within 10s
            if action == "selected":
                cutoff = (now - timedelta(seconds=SELECTION_DEBOUNCE_SECONDS)).isoformat()
                recent = conn.execute(
                    """
                    SELECT event_id FROM customer_selection_events
                    WHERE outlet_id = ? AND session_id = ? AND menu_item_id = ?
                      AND action = 'selected' AND created_at_utc >= ?
                    LIMIT 1
                    """,
                    (outlet_id, clean_session, menu_item_id, cutoff),
                ).fetchone()
                should_notify = recent is None
            else:
                should_notify = False

            conn.execute(
                """
                INSERT INTO customer_selection_events
                    (outlet_id, session_id, table_label, menu_item_id, menu_item_name, action, qty, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (outlet_id, clean_session, clean_table, menu_item_id, menu_item_name, action, int(qty), now_str),
            )

            if should_notify:
                title = f"{clean_table} selected {menu_item_name}"
                msg = f"Customer at {clean_table} added {menu_item_name} (qty {int(qty)}) to their order."
                cur = conn.execute(
                    """
                    INSERT INTO manager_notifications
                        (outlet_id, kind, title, message, order_id, menu_item_name, is_read, created_at_utc)
                    VALUES (?, 'item_selected', ?, ?, NULL, ?, 0, ?)
                    """,
                    (outlet_id, title, msg, menu_item_name, now_str),
                )
                notif_id = int(cur.lastrowid) if cur.lastrowid is not None else None
                notified = True

        return {
            "ok": True,
            "notified": notified,
            "notif_id": notif_id,
            "menu_item_name": menu_item_name,
            "table_label": clean_table,
            "action": action,
            "qty": int(qty),
        }

    def place_order(
        self,
        *,
        outlet_id: str,
        outlet_name: str,
        table_label: str,
        customer_name: str,
        priced_items: list[dict[str, Any]],
        tax_rate_pct: float = DEFAULT_GST_RATE_PCT,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Persist a new customer order using server-computed line prices, GST & abuse caps."""
        if not priced_items:
            raise ValueError("Order must contain at least one item.")
        if len(priced_items) > MAX_ORDER_ITEMS:
            raise ValueError(f"Order cannot exceed {MAX_ORDER_ITEMS} distinct items.")
        total_qty = sum(int(i["qty"]) for i in priced_items)
        if total_qty > MAX_ORDER_TOTAL_QTY:
            raise ValueError(f"Order cannot exceed {MAX_ORDER_TOTAL_QTY} total servings.")
        for item in priced_items:
            if int(item["qty"]) > MAX_ITEM_QTY:
                raise ValueError(f"Maximum {MAX_ITEM_QTY} servings per dish ({item['menu_item_name']}).")

        now = _now_utc()
        now_str = now.isoformat()
        order_id = f"ord_{secrets.token_hex(8)}"
        order_token = secrets.token_urlsafe(18)
        clean_table = table_label.strip()[:40] or "Walk-in"
        clean_name = customer_name.strip()[:80]
        clean_idem = (idempotency_key or "").strip()[:80] or None

        fp_src = "|".join(
            sorted(f"{i['menu_item_id']}:{int(i['qty'])}" for i in priced_items)
        )
        items_fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:24]

        regular_sum = round(
            sum(float(i["unit_regular_price_inr"]) * int(i["qty"]) for i in priced_items),
            2,
        )
        subtotal_after_offers = round(
            sum(float(i["unit_final_price_inr"]) * int(i["qty"]) for i in priced_items),
            2,
        )
        discount_inr = round(max(0.0, regular_sum - subtotal_after_offers), 2)
        half_rate = float(tax_rate_pct) / 2.0
        cgst_inr = round(subtotal_after_offers * (half_rate / 100.0), 2)
        sgst_inr = round(subtotal_after_offers * (half_rate / 100.0), 2)
        grand_total_inr = round(subtotal_after_offers + cgst_inr + sgst_inr, 2)

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")

            # 1. Duplicate idempotency key check
            if clean_idem is not None:
                dup_idem = conn.execute(
                    "SELECT order_number FROM customer_orders WHERE outlet_id = ? AND idempotency_key = ? LIMIT 1",
                    (outlet_id, clean_idem),
                ).fetchone()
                if dup_idem is not None:
                    raise OrderConflictError(f"Duplicate order submission ignored (already created {dup_idem[0]}).")

            # 2. Rapid identical-order fingerprint check (15s window per table)
            dup_cutoff = (now - timedelta(seconds=DUP_ORDER_WINDOW_SECONDS)).isoformat()
            dup_fp = conn.execute(
                """
                SELECT order_number FROM customer_orders
                WHERE outlet_id = ? AND LOWER(table_label) = LOWER(?)
                  AND items_fingerprint = ? AND created_at_utc >= ?
                LIMIT 1
                """,
                (outlet_id, clean_table, items_fp, dup_cutoff),
            ).fetchone()
            if dup_fp is not None:
                raise OrderConflictError(
                    f"Identical order just submitted for {clean_table} ({dup_fp[0]}). Wait {DUP_ORDER_WINDOW_SECONDS}s before reordering."
                )

            # 3. Open-orders-per-table cap
            open_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM customer_orders
                    WHERE outlet_id = ? AND LOWER(table_label) = LOWER(?)
                      AND status IN ('placed', 'preparing', 'ready', 'served')
                    """,
                    (outlet_id, clean_table),
                ).fetchone()[0]
            )
            if open_cnt >= MAX_OPEN_ORDERS_PER_TABLE:
                raise OrderConflictError(
                    f"{clean_table} already has {open_cnt} open orders (limit {MAX_OPEN_ORDERS_PER_TABLE}). Complete or bill one first."
                )

            order_number = _next_counter(conn, "order_number", "ORD")
            conn.execute(
                """
                INSERT INTO customer_orders
                    (order_id, order_number, order_token, outlet_id, outlet_name, table_label,
                     customer_name, status, subtotal_inr, discount_inr, tax_rate_pct,
                     cgst_inr, sgst_inr, grand_total_inr, stock_depleted, stock_depleted_qty,
                     idempotency_key, items_fingerprint, handled_by, created_at_utc, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'placed', ?, ?, ?, ?, ?, ?, 0, 0.0, ?, ?, '', ?, ?)
                """,
                (
                    order_id,
                    order_number,
                    order_token,
                    outlet_id,
                    outlet_name,
                    clean_table,
                    clean_name,
                    subtotal_after_offers,
                    discount_inr,
                    float(tax_rate_pct),
                    cgst_inr,
                    sgst_inr,
                    grand_total_inr,
                    clean_idem,
                    items_fp,
                    now_str,
                    now_str,
                ),
            )
            for item in priced_items:
                qty = int(item["qty"])
                final_unit = round(float(item["unit_final_price_inr"]), 2)
                reg_unit = round(float(item["unit_regular_price_inr"]), 2)
                line_total = round(final_unit * qty, 2)
                conn.execute(
                    """
                    INSERT INTO customer_order_items
                        (order_id, menu_item_id, menu_item_name, qty,
                         unit_regular_price_inr, unit_final_price_inr,
                         offer_id, offer_label, line_total_inr)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        str(item["menu_item_id"]),
                        str(item["menu_item_name"]),
                        qty,
                        reg_unit,
                        final_unit,
                        item.get("offer_id"),
                        item.get("offer_label"),
                        line_total,
                    ),
                )

            summary = f"{clean_table}" + (f" ({clean_name})" if clean_name else "")
            item_word = "item" if total_qty == 1 else "items"
            conn.execute(
                """
                INSERT INTO manager_notifications
                    (outlet_id, kind, title, message, order_id, menu_item_name, is_read, created_at_utc)
                VALUES (?, 'order_placed', ?, ?, ?, NULL, 0, ?)
                """,
                (
                    outlet_id,
                    f"New order {order_number} · {clean_table}",
                    f"{summary} placed {order_number} ({total_qty} {item_word}) — {_format_inr_plain(grand_total_inr)} incl. GST.",
                    order_id,
                    now_str,
                ),
            )

        order = self.get_order_internal(order_id)
        return self._to_customer_view(order, include_token=True)

    def _fetch_order_row(self, conn: sqlite3.Connection, order_id: str) -> dict[str, Any]:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM customer_orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if row is None:
            raise OrderNotFoundError(f"Order '{order_id}' not found.")
        order = dict(row)
        items = conn.execute(
            """
            SELECT menu_item_id, menu_item_name, qty, unit_regular_price_inr,
                   unit_final_price_inr, offer_id, offer_label, line_total_inr
            FROM customer_order_items
            WHERE order_id = ?
            ORDER BY id ASC
            """,
            (order_id,),
        ).fetchall()
        order["items"] = [dict(i) for i in items]
        bill = conn.execute(
            """
            SELECT invoice_number, payment_method, payment_status,
                   amount_paid_inr, billed_by, paid_at_utc
            FROM customer_bills
            WHERE order_id = ?
            """,
            (order_id,),
        ).fetchone()
        order["bill"] = dict(bill) if bill is not None else None
        return order

    def get_order_internal(self, order_id: str) -> dict[str, Any]:
        with sqlite3.connect(self.sqlite_path) as conn:
            return self._fetch_order_row(conn, order_id)

    def _to_customer_view(self, order: dict[str, Any], *, include_token: bool = False) -> dict[str, Any]:
        """Strict public whitelist for customer order tracker & printable bill."""
        out: dict[str, Any] = {
            "order_id": order["order_id"],
            "order_number": order["order_number"],
            "outlet_name": order["outlet_name"],
            "table_label": order["table_label"],
            "customer_name": order["customer_name"],
            "status": order["status"],
            "created_at_utc": order["created_at_utc"],
            "updated_at_utc": order["updated_at_utc"],
            "items": [
                {
                    "menu_item_name": i["menu_item_name"],
                    "qty": int(i["qty"]),
                    "unit_regular_price_inr": round(float(i["unit_regular_price_inr"]), 2),
                    "unit_final_price_inr": round(float(i["unit_final_price_inr"]), 2),
                    "offer_label": i["offer_label"],
                    "line_total_inr": round(float(i["line_total_inr"]), 2),
                }
                for i in order["items"]
            ],
            "billing": {
                "subtotal_inr": round(float(order["subtotal_inr"]), 2),
                "discount_inr": round(float(order["discount_inr"]), 2),
                "tax_rate_pct": float(order["tax_rate_pct"]),
                "cgst_inr": round(float(order["cgst_inr"]), 2),
                "sgst_inr": round(float(order["sgst_inr"]), 2),
                "grand_total_inr": round(float(order["grand_total_inr"]), 2),
                "invoice_number": order["bill"]["invoice_number"] if order["bill"] else None,
                "payment_method": order["bill"]["payment_method"] if order["bill"] else None,
                "payment_status": order["bill"]["payment_status"] if order["bill"] else "unpaid",
                "paid_at_utc": order["bill"]["paid_at_utc"] if order["bill"] else None,
                "payment_note": "Simulated local payment record — no real charge.",
            },
        }
        if include_token:
            out["order_token"] = order["order_token"]
        return out

    def get_customer_order(self, order_id: str, token: str) -> dict[str, Any]:
        """Return token-gated public customer order & bill view."""
        order = self.get_order_internal(order_id)
        if not token or not secrets.compare_digest(str(order["order_token"]), str(token)):
            raise OrderAuthError("Invalid order token.")
        return self._to_customer_view(order, include_token=False)

    def list_orders_for_outlet(
        self,
        outlet_id: str,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if status and status != "all":
                rows = conn.execute(
                    """
                    SELECT order_id FROM customer_orders
                    WHERE outlet_id = ? AND status = ?
                    ORDER BY created_at_utc DESC
                    LIMIT ?
                    """,
                    (outlet_id, status, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT order_id FROM customer_orders
                    WHERE outlet_id = ?
                    ORDER BY created_at_utc DESC
                    LIMIT ?
                    """,
                    (outlet_id, int(limit)),
                ).fetchall()
            result: list[dict[str, Any]] = []
            for r in rows:
                o = self._fetch_order_row(conn, str(r["order_id"]))
                # Never expose customer order_token unnecessarily in list view
                o.pop("order_token", None)
                result.append(o)
            return result

    def update_order_status(
        self,
        *,
        order_id: str,
        new_status: Literal["preparing", "ready", "served", "cancelled"],
        actor: str,
    ) -> dict[str, Any]:
        now_str = _now_iso()
        with sqlite3.connect(self.sqlite_path) as conn:
            order = self._fetch_order_row(conn, order_id)
            cur_status = str(order["status"])
            allowed = VALID_TRANSITIONS.get(cur_status, set())
            if new_status not in allowed:
                raise OrderConflictError(
                    f"Cannot move order {order['order_number']} from '{cur_status}' to '{new_status}'."
                )
            conn.execute(
                """
                UPDATE customer_orders
                SET status = ?, handled_by = ?, updated_at_utc = ?
                WHERE order_id = ?
                """,
                (new_status, actor, now_str, order_id),
            )
            if new_status == "cancelled":
                conn.execute(
                    """
                    INSERT INTO manager_notifications
                        (outlet_id, kind, title, message, order_id, menu_item_name, is_read, created_at_utc)
                    VALUES (?, 'order_cancelled', ?, ?, ?, NULL, 0, ?)
                    """,
                    (
                        order["outlet_id"],
                        f"Order {order['order_number']} cancelled",
                        f"{order['order_number']} ({order['table_label']}) was cancelled by {actor}.",
                        order_id,
                        now_str,
                    ),
                )
            updated = self._fetch_order_row(conn, order_id)
            updated.pop("order_token", None)
            return updated

    def mark_stock_depleted(self, *, order_id: str, total_depleted_qty: float) -> None:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute(
                """
                UPDATE customer_orders
                SET stock_depleted = 1, stock_depleted_qty = ?, updated_at_utc = ?
                WHERE order_id = ?
                """,
                (round(float(total_depleted_qty), 6), _now_iso(), order_id),
            )

    def generate_bill(
        self,
        *,
        order_id: str,
        payment_method: PaymentMethod,
        actor: str,
    ) -> dict[str, Any]:
        """Generate sequential GST invoice, record simulated payment & transition to 'billed'."""
        now_str = _now_iso()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            order = self._fetch_order_row(conn, order_id)
            if order["status"] == "billed" or order["bill"] is not None:
                raise OrderConflictError(f"Order {order['order_number']} is already billed.")
            if order["status"] == "cancelled":
                raise OrderConflictError(f"Cannot bill cancelled order {order['order_number']}.")
            if order["status"] != "served":
                raise OrderConflictError(
                    f"Mark order {order['order_number']} as 'served' before billing (currently '{order['status']}')."
                )
            invoice_no = _next_counter(conn, "invoice_number", "INV")
            amount_paid = round(float(order["grand_total_inr"]), 2)
            conn.execute(
                """
                INSERT INTO customer_bills
                    (invoice_number, order_id, payment_method, payment_status,
                     amount_paid_inr, billed_by, paid_at_utc)
                VALUES (?, ?, ?, 'paid', ?, ?, ?)
                """,
                (invoice_no, order_id, payment_method, amount_paid, actor, now_str),
            )
            conn.execute(
                """
                UPDATE customer_orders
                SET status = 'billed', handled_by = ?, updated_at_utc = ?
                WHERE order_id = ?
                """,
                (actor, now_str, order_id),
            )
            conn.execute(
                """
                INSERT INTO manager_notifications
                    (outlet_id, kind, title, message, order_id, menu_item_name, is_read, created_at_utc)
                VALUES (?, 'bill_paid', ?, ?, ?, NULL, 0, ?)
                """,
                (
                    order["outlet_id"],
                    f"Paid {invoice_no} · {order['order_number']}",
                    f"{_format_inr_plain(amount_paid)} recorded via {payment_method.upper()} by {actor} ({order['table_label']}).",
                    order_id,
                    now_str,
                ),
            )
            updated = self._fetch_order_row(conn, order_id)
            updated.pop("order_token", None)
            return updated

    def get_notifications(
        self,
        *,
        outlet_id: str,
        unread_only: bool = False,
        limit: int = 30,
    ) -> dict[str, Any]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            where = "WHERE outlet_id = ? AND is_read = 0" if unread_only else "WHERE outlet_id = ?"
            rows = conn.execute(
                f"""
                SELECT notif_id, outlet_id, kind, title, message, order_id, menu_item_name,
                       is_read, read_by, created_at_utc
                FROM manager_notifications
                {where}
                ORDER BY notif_id DESC
                LIMIT ?
                """,
                (outlet_id, int(limit)),
            ).fetchall()
            unread_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM manager_notifications WHERE outlet_id = ? AND is_read = 0",
                    (outlet_id,),
                ).fetchone()[0]
            )
            active_orders_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM customer_orders
                    WHERE outlet_id = ? AND status IN ('placed', 'preparing', 'ready', 'served')
                    """,
                    (outlet_id,),
                ).fetchone()[0]
            )
        return {
            "outlet_id": outlet_id,
            "unread_count": unread_count,
            "active_orders_count": active_orders_count,
            "notifications": [
                {
                    **dict(r),
                    "is_read": bool(r["is_read"]),
                }
                for r in rows
            ],
        }

    def mark_notifications_read(
        self,
        *,
        outlet_id: str,
        actor: str,
        notif_id: int | None = None,
    ) -> dict[str, Any]:
        with sqlite3.connect(self.sqlite_path) as conn:
            if notif_id is not None:
                cur = conn.execute(
                    """
                    UPDATE manager_notifications
                    SET is_read = 1, read_by = ?
                    WHERE outlet_id = ? AND notif_id = ? AND is_read = 0
                    """,
                    (actor, outlet_id, int(notif_id)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE manager_notifications
                    SET is_read = 1, read_by = ?
                    WHERE outlet_id = ? AND is_read = 0
                    """,
                    (actor, outlet_id),
                )
            updated = int(cur.rowcount or 0)
            unread_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM manager_notifications WHERE outlet_id = ? AND is_read = 0",
                    (outlet_id,),
                ).fetchone()[0]
            )
        return {"ok": True, "marked_read": updated, "unread_count": unread_count}

    def sync_real_daily_sales(self, *, tz_name: str | None = None) -> dict[str, Any]:
        """Atomically aggregate newly served/billed real QR orders into ``real_daily_sales`` EXACTLY ONCE.

        - Counts ONLY orders with ``status IN ('served', 'billed')``.
        - Excludes ``cancelled``, ``placed``, ``preparing``, and ``ready``.
        - Uses the order's ``created_at_utc`` converted to ``KITCHENIQ_TIMEZONE`` (default ``Asia/Kolkata``)
          as ``sale_date`` — never the time it was later served or billed!
        - ``real_sales_order_links`` enforces exactly-once aggregation even across ``served -> billed``.
        - Never touches synthetic or uploaded CSVs.
        """
        from src.orders.sales_progress import get_business_tz_name, order_created_date_local

        tz_label = get_business_tz_name(tz_name)
        now_str = _now_iso()
        synced_orders = 0
        synced_units = 0

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            pending = conn.execute(
                """
                SELECT o.order_id, o.outlet_id, o.status, o.created_at_utc
                FROM customer_orders o
                LEFT JOIN real_sales_order_links l ON l.order_id = o.order_id
                WHERE o.status IN ('served', 'billed') AND l.order_id IS NULL
                ORDER BY o.created_at_utc ASC
                """
            ).fetchall()

            for o in pending:
                oid_row = str(o["order_id"])
                outlet_id = str(o["outlet_id"])
                status_now = str(o["status"])
                sale_date = order_created_date_local(str(o["created_at_utc"]), tz_name=tz_label)

                items = conn.execute(
                    """
                    SELECT menu_item_id, menu_item_name, qty,
                           unit_regular_price_inr, unit_final_price_inr, line_total_inr
                    FROM customer_order_items
                    WHERE order_id = ?
                    """,
                    (oid_row,),
                ).fetchall()

                # Link first (PK prevents double-count even under concurrent calls)
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO real_sales_order_links
                        (order_id, sale_date, outlet_id, status_at_sync, synced_at_utc)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (oid_row, sale_date, outlet_id, status_now, now_str),
                )
                if cur.rowcount == 0:
                    continue

                seen_dishes: set[str] = set()
                for it in items:
                    mid = str(it["menu_item_id"])
                    mname = str(it["menu_item_name"])
                    qty = int(it["qty"])
                    gross = round(float(it["unit_regular_price_inr"]) * qty, 2)
                    net = round(float(it["line_total_inr"]), 2)
                    disc = round(max(0.0, gross - net), 2)
                    inc_ord = 1 if mid not in seen_dishes else 0
                    seen_dishes.add(mid)

                    conn.execute(
                        """
                        INSERT INTO real_daily_sales
                            (sale_date, outlet_id, menu_item_id, menu_item_name,
                             qty_sold, gross_revenue_inr, discount_inr, net_revenue_inr,
                             order_count, data_source, is_synthetic, updated_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'real_qr_orders', 0, ?)
                        ON CONFLICT (sale_date, outlet_id, menu_item_id) DO UPDATE SET
                            qty_sold = qty_sold + excluded.qty_sold,
                            gross_revenue_inr = ROUND(gross_revenue_inr + excluded.gross_revenue_inr, 2),
                            discount_inr = ROUND(discount_inr + excluded.discount_inr, 2),
                            net_revenue_inr = ROUND(net_revenue_inr + excluded.net_revenue_inr, 2),
                            order_count = order_count + excluded.order_count,
                            updated_at_utc = excluded.updated_at_utc
                        """,
                        (sale_date, outlet_id, mid, mname, qty, gross, disc, net, inc_ord, now_str),
                    )
                    synced_units += qty
                synced_orders += 1

            conn.commit()

        return {
            "synced_orders": synced_orders,
            "synced_units": synced_units,
            "timezone": tz_label,
            "data_source": "real_qr_orders",
            "is_synthetic": False,
        }

    def get_real_daily_sales(
        self,
        *,
        outlet_id: str | None = None,
        sale_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read separate ``real_daily_sales`` rows (never mixed silently with synthetic data)."""
        clauses: list[str] = []
        params: list[Any] = []
        if outlet_id:
            clauses.append("outlet_id = ?")
            params.append(outlet_id)
        if sale_date:
            clauses.append("sale_date = ?")
            params.append(sale_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT sale_date, outlet_id, menu_item_id, menu_item_name,
                       qty_sold, gross_revenue_inr, discount_inr, net_revenue_inr,
                       order_count, data_source, is_synthetic, updated_at_utc
                FROM real_daily_sales
                {where}
                ORDER BY sale_date DESC, outlet_id ASC, menu_item_id ASC
                """,
                tuple(params),
            ).fetchall()
        return [{**dict(r), "is_synthetic": bool(r["is_synthetic"])} for r in rows]

    def get_today_order_stats(
        self,
        *,
        outlet_id: str,
        sale_date: str,
        tz_name: str | None = None,
    ) -> dict[str, int]:
        """Count distinct served/billed orders & open in-kitchen orders created on ``sale_date``."""
        from src.orders.sales_progress import order_created_date_local

        real_count = 0
        open_count = 0
        open_units = 0
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT o.order_id, o.status, o.created_at_utc,
                       COALESCE((SELECT SUM(qty) FROM customer_order_items i WHERE i.order_id = o.order_id), 0) AS total_qty
                FROM customer_orders o
                WHERE o.outlet_id = ? AND o.status != 'cancelled'
                """,
                (outlet_id,),
            ).fetchall()
            for r in rows:
                o_date = order_created_date_local(str(r["created_at_utc"]), tz_name=tz_name)
                if o_date != sale_date:
                    continue
                st = str(r["status"])
                if st in ("served", "billed"):
                    real_count += 1
                elif st in ("placed", "preparing", "ready"):
                    open_count += 1
                    open_units += int(r["total_qty"] or 0)
        return {
            "real_order_count_today": real_count,
            "open_orders_count": open_count,
            "open_orders_units": open_units,
        }
