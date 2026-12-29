"""SQLite-backed inter-outlet batch-level transfer workflow & audit log.

STATE MACHINE (strict, human-approved at every consequential step):
  requested -> approved (donor) -> in_transit (donor ships; stock leaves donor HERE)
            -> received (receiver confirms receipt, partial allowed; stock enters receiver HERE)
  requested / approved -> rejected (donor) | cancelled (receiver/owner)

INVARIANTS:
- Original ``expiry_date`` and ``batch_code`` travel with every batch.
- At ``in_transit``, donor batch remaining qty is re-checked inside a SQLite transaction;
  if stock dropped since approval, fails cleanly with ``ConflictError`` (HTTP 409).
- Conservation per batch: ``shipped_qty == received_usable_qty + loss_qty + expired_on_arrival_qty``.
- Every transition is appended to ``transfer_audit_log``.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.ledger.stock_ledger import DEFAULT_LEDGER_DB, StockLedger
from src.transfers.policy import TransferPolicy, TransferRoute, load_ingredient_meta, load_transfer_policy, load_transfer_routes

TRANSFER_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS transfer_requests (
        transfer_id TEXT PRIMARY KEY,
        from_outlet_id TEXT NOT NULL,
        to_outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        ingredient_name TEXT NOT NULL,
        unit TEXT NOT NULL,
        requires_cold_chain INTEGER NOT NULL DEFAULT 0,
        source_type TEXT NOT NULL CHECK (source_type IN ('suggestion', 'manual')),
        requested_qty REAL NOT NULL,
        approved_qty REAL,
        shipped_qty REAL NOT NULL DEFAULT 0.0,
        received_qty REAL NOT NULL DEFAULT 0.0,
        loss_qty REAL NOT NULL DEFAULT 0.0,
        expired_on_arrival_qty REAL NOT NULL DEFAULT 0.0,
        status TEXT NOT NULL CHECK (status IN (
            'requested', 'approved', 'in_transit', 'received', 'rejected', 'cancelled'
        )),
        est_transport_cost_inr REAL NOT NULL DEFAULT 0.0,
        lead_time_days INTEGER NOT NULL DEFAULT 0,
        expected_arrival_date TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        approved_by TEXT,
        dispatched_by TEXT,
        received_by TEXT,
        reason TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS transfer_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        transfer_id TEXT NOT NULL,
        source_batch_id INTEGER NOT NULL,
        batch_code TEXT,
        expiry_date TEXT NOT NULL,
        allocated_qty REAL NOT NULL,
        shipped_qty REAL NOT NULL DEFAULT 0.0,
        received_qty REAL NOT NULL DEFAULT 0.0,
        loss_qty REAL NOT NULL DEFAULT 0.0,
        expired_on_arrival_qty REAL NOT NULL DEFAULT 0.0,
        dest_batch_id INTEGER,
        FOREIGN KEY (transfer_id) REFERENCES transfer_requests (transfer_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS transfer_audit_log (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        transfer_id TEXT NOT NULL,
        from_status TEXT,
        to_status TEXT NOT NULL,
        actor TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        qty REAL,
        note TEXT NOT NULL DEFAULT '',
        timestamp_utc TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_tr_status ON transfer_requests (status, to_outlet_id, ingredient_id);",
    "CREATE INDEX IF NOT EXISTS idx_tr_batches_tid ON transfer_batches (transfer_id);",
)

ACTIVE_STATUSES: tuple[str, ...] = ("requested", "approved", "in_transit")


class TransferConflictError(RuntimeError):
    """Raised on invalid state transitions, stale stock, or duplicate requests (HTTP 409)."""


class TransferValidationError(ValueError):
    """Raised on invalid quantities, missing routes, or cold-chain violations (HTTP 400)."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class TransferStore:
    """Manages inter-outlet batch transfers sharing the StockLedger SQLite database."""

    def __init__(
        self,
        ledger: StockLedger,
        *,
        routes_override: dict[tuple[str, str], TransferRoute] | None = None,
        policy_override: TransferPolicy | None = None,
    ) -> None:
        self.ledger = ledger
        self.sqlite_path = Path(ledger.sqlite_path)
        self.routes_override = routes_override
        self.policy_override = policy_override
        with sqlite3.connect(self.sqlite_path) as conn:
            for stmt in TRANSFER_DDL:
                conn.execute(stmt)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _routes(self) -> dict[tuple[str, str], TransferRoute]:
        return self.routes_override if self.routes_override is not None else load_transfer_routes()

    def _policy(self) -> TransferPolicy:
        return self.policy_override if self.policy_override is not None else load_transfer_policy()

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        transfer_id: str,
        from_status: str | None,
        to_status: str,
        actor: str,
        actor_role: str,
        qty: float | None,
        note: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO transfer_audit_log (transfer_id, from_status, to_status, actor, actor_role, qty, note, timestamp_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (transfer_id, from_status, to_status, actor, actor_role, qty, note, _now_utc()),
        )

    def _next_id(self, conn: sqlite3.Connection, today_d: date) -> str:
        prefix = f"TRF-{today_d.strftime('%Y%m%d')}-"
        cnt = conn.execute(
            "SELECT COUNT(*) FROM transfer_requests WHERE transfer_id LIKE ?",
            (f"{prefix}%",),
        ).fetchone()[0]
        return f"{prefix}{int(cnt) + 1:04d}"

    def active_pairs(self) -> set[tuple[str, str]]:
        """Return {(to_outlet_id, ingredient_id)} with an open or in-transit transfer."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT to_outlet_id, ingredient_id FROM transfer_requests WHERE status IN ('requested', 'approved', 'in_transit')"
            ).fetchall()
        return {(str(r["to_outlet_id"]), str(r["ingredient_id"])) for r in rows}

    def get_transfer(self, transfer_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM transfer_requests WHERE transfer_id = ?", (transfer_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Transfer '{transfer_id}' not found.")
            batches = conn.execute(
                "SELECT * FROM transfer_batches WHERE transfer_id = ? ORDER BY expiry_date ASC, id ASC",
                (transfer_id,),
            ).fetchall()
            audits = conn.execute(
                "SELECT * FROM transfer_audit_log WHERE transfer_id = ? ORDER BY audit_id ASC",
                (transfer_id,),
            ).fetchall()
        return {
            **dict(row),
            "requires_cold_chain": bool(int(row["requires_cold_chain"])),
            "batches": [dict(b) for b in batches],
            "audit_log": [dict(a) for a in audits],
        }

    def list_transfers(self, *, allowed_outlets: list[str] | None = None, status: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if allowed_outlets is not None:
            placeholders = ",".join("?" for _ in allowed_outlets)
            clauses.append(f"(from_outlet_id IN ({placeholders}) OR to_outlet_id IN ({placeholders}))")
            params.extend(allowed_outlets)
            params.extend(allowed_outlets)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT transfer_id FROM transfer_requests {where} ORDER BY created_at_utc DESC",
                params,
            ).fetchall()
        return [self.get_transfer(str(r["transfer_id"])) for r in rows]

    def _allocate_donor_batches_conn(
        self,
        conn: sqlite3.Connection,
        *,
        from_outlet_id: str,
        ingredient_id: str,
        qty_needed: float,
        min_expiry_date: str,
        preferred_batch_ids: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Select usable donor batches FEFO meeting min_expiry_date and remaining_qty > 0."""
        if preferred_batch_ids:
            placeholders = ",".join("?" for _ in preferred_batch_ids)
            rows = conn.execute(
                f"""
                SELECT batch_id, batch_code, remaining_qty, expiry_date
                FROM ledger_batches
                WHERE outlet_id = ? AND ingredient_id = ? AND remaining_qty > 0
                  AND expiry_date >= ? AND batch_id IN ({placeholders})
                ORDER BY expiry_date ASC, batch_id ASC
                """,
                [from_outlet_id, ingredient_id, min_expiry_date, *preferred_batch_ids],
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT batch_id, batch_code, remaining_qty, expiry_date
                FROM ledger_batches
                WHERE outlet_id = ? AND ingredient_id = ? AND remaining_qty > 0 AND expiry_date >= ?
                ORDER BY expiry_date ASC, batch_id ASC
                """,
                (from_outlet_id, ingredient_id, min_expiry_date),
            ).fetchall()

        total_avail = sum(float(r["remaining_qty"]) for r in rows)
        if total_avail + 1e-6 < qty_needed:
            raise TransferConflictError(
                f"Insufficient eligible donor stock at {from_outlet_id}: need {qty_needed:.2f}, "
                f"only {total_avail:.2f} available with expiry >= {min_expiry_date}."
            )
        allocs: list[dict[str, Any]] = []
        rem = float(qty_needed)
        for r in rows:
            if rem <= 1e-6:
                break
            take = round(min(float(r["remaining_qty"]), rem), 4)
            allocs.append({
                "source_batch_id": int(r["batch_id"]),
                "batch_code": str(r["batch_code"] or f"B-{int(r['batch_id']):04d}"),
                "expiry_date": str(r["expiry_date"])[:10],
                "allocated_qty": take,
            })
            rem = round(rem - take, 4)
        return allocs

    def create_request(
        self,
        *,
        from_outlet_id: str,
        to_outlet_id: str,
        ingredient_id: str,
        requested_qty: float,
        actor: str,
        actor_role: str,
        source_type: str = "manual",
        reason: str = "",
        preferred_batches: list[dict[str, Any]] | None = None,
        today: date | None = None,
    ) -> dict[str, Any]:
        frm = str(from_outlet_id).strip().upper()
        to = str(to_outlet_id).strip().upper()
        iid = str(ingredient_id).strip().upper()
        qty = round(float(requested_qty), 4)
        from src.orders import sales_progress
        today_d = today if today is not None else sales_progress.today_local_date()

        if frm == to:
            raise TransferValidationError("Donor and receiver outlets must be different.")
        if qty <= 0 or math.isnan(qty) or math.isinf(qty):
            raise TransferValidationError("Transfer quantity must be a positive number.")

        ing_map = load_ingredient_meta()
        if iid not in ing_map:
            raise TransferValidationError(f"Unknown ingredient '{iid}'.")
        meta = ing_map[iid]

        routes = self._routes()
        route = routes.get((frm, to))
        if route is None:
            raise TransferValidationError(f"No transfer route configured from {frm} to {to}.")
        if meta["requires_cold_chain"] and not route.cold_chain_allowed:
            raise TransferValidationError(
                f"{meta['ingredient_name']} requires cold chain, which is not allowed on route {frm} → {to}."
            )

        policy = self._policy()
        arrival_d = today_d + timedelta(days=route.lead_time_days)
        min_exp = (arrival_d + timedelta(days=policy.expiry_buffer_days)).isoformat()
        est_cost = route.transport_cost(qty)
        ts = _now_utc()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                # Duplicate active transfer guard for same (to_outlet_id, ingredient_id)
                dup = conn.execute(
                    """
                    SELECT transfer_id, status FROM transfer_requests
                    WHERE to_outlet_id = ? AND ingredient_id = ?
                      AND status IN ('requested', 'approved', 'in_transit')
                    LIMIT 1
                    """,
                    (to, iid),
                ).fetchone()
                if dup is not None:
                    raise TransferConflictError(
                        f"An open transfer ({dup['transfer_id']}, status={dup['status']}) already exists "
                        f"for {iid} to {to}."
                    )

                if preferred_batches:
                    pref_ids = [int(b["source_batch_id"]) for b in preferred_batches]
                    # Verify each preferred batch is still eligible and within remaining_qty
                    allocs = []
                    total_pref = 0.0
                    for pb in preferred_batches:
                        bid = int(pb["source_batch_id"])
                        pqty = round(float(pb["qty"]), 4)
                        if pqty <= 0:
                            continue
                        brow = conn.execute(
                            "SELECT batch_id, batch_code, remaining_qty, expiry_date FROM ledger_batches WHERE batch_id = ? AND outlet_id = ? AND ingredient_id = ?",
                            (bid, frm, iid),
                        ).fetchone()
                        if brow is None:
                            raise TransferConflictError(f"Donor batch {bid} not found at {frm}.")
                        if str(brow["expiry_date"])[:10] < min_exp:
                            raise TransferValidationError(
                                f"Batch {brow['batch_code']} expires {brow['expiry_date']}, below required buffer {min_exp}."
                            )
                        if float(brow["remaining_qty"]) + 1e-6 < pqty:
                            raise TransferConflictError(
                                f"Batch {brow['batch_code']} has only {float(brow['remaining_qty']):.2f} remaining (requested {pqty:.2f})."
                            )
                        allocs.append({
                            "source_batch_id": bid,
                            "batch_code": str(brow["batch_code"] or f"B-{bid:04d}"),
                            "expiry_date": str(brow["expiry_date"])[:10],
                            "allocated_qty": pqty,
                        })
                        total_pref = round(total_pref + pqty, 4)
                    if total_pref <= 0:
                        raise TransferValidationError("Preferred batches must sum to a positive quantity.")
                    qty = total_pref
                    est_cost = route.transport_cost(qty)
                    _ = pref_ids
                else:
                    allocs = self._allocate_donor_batches_conn(
                        conn,
                        from_outlet_id=frm,
                        ingredient_id=iid,
                        qty_needed=qty,
                        min_expiry_date=min_exp,
                    )

                tid = self._next_id(conn, today_d)
                conn.execute(
                    """
                    INSERT INTO transfer_requests (
                        transfer_id, from_outlet_id, to_outlet_id, ingredient_id, ingredient_name, unit,
                        requires_cold_chain, source_type, requested_qty, status,
                        est_transport_cost_inr, lead_time_days, expected_arrival_date,
                        requested_by, reason, created_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'requested', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid, frm, to, iid, meta["ingredient_name"], meta["unit"],
                        1 if meta["requires_cold_chain"] else 0,
                        source_type if source_type in ("suggestion", "manual") else "manual",
                        qty, est_cost, route.lead_time_days, arrival_d.isoformat(),
                        actor, reason.strip()[:300], ts, ts,
                    ),
                )
                for a in allocs:
                    conn.execute(
                        """
                        INSERT INTO transfer_batches (transfer_id, source_batch_id, batch_code, expiry_date, allocated_qty)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (tid, a["source_batch_id"], a["batch_code"], a["expiry_date"], a["allocated_qty"]),
                    )
                self._audit(
                    conn,
                    transfer_id=tid,
                    from_status=None,
                    to_status="requested",
                    actor=actor,
                    actor_role=actor_role,
                    qty=qty,
                    note=reason.strip()[:240] or f"Requested {qty} {meta['unit']} from {frm} to {to}",
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_transfer(tid)

    def approve(self, *, transfer_id: str, actor: str, actor_role: str, approved_qty: float | None = None, reason: str = "") -> dict[str, Any]:
        ts = _now_utc()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM transfer_requests WHERE transfer_id = ?", (transfer_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Transfer '{transfer_id}' not found.")
                if str(row["status"]) != "requested":
                    raise TransferConflictError(f"Cannot approve transfer in status '{row['status']}' (expected 'requested').")

                req_q = float(row["requested_qty"])
                app_q = round(float(approved_qty) if approved_qty is not None else req_q, 4)
                if app_q <= 0 or app_q > req_q + 1e-6:
                    raise TransferValidationError(f"Approved quantity ({app_q}) must be > 0 and ≤ requested ({req_q}).")

                # Re-verify donor batches still hold allocated quantity
                t_batches = conn.execute(
                    "SELECT * FROM transfer_batches WHERE transfer_id = ? ORDER BY expiry_date ASC, id ASC",
                    (transfer_id,),
                ).fetchall()
                rem_to_keep = app_q
                for b in t_batches:
                    live = conn.execute(
                        "SELECT remaining_qty FROM ledger_batches WHERE batch_id = ?",
                        (int(b["source_batch_id"]),),
                    ).fetchone()
                    live_rem = float(live["remaining_qty"]) if live else 0.0
                    keep = round(min(float(b["allocated_qty"]), rem_to_keep), 4)
                    if live_rem + 1e-6 < keep:
                        raise TransferConflictError(
                            f"Donor batch {b['batch_code']} changed: only {live_rem:.2f} left (need {keep:.2f})."
                        )
                    conn.execute("UPDATE transfer_batches SET allocated_qty = ? WHERE id = ?", (keep, int(b["id"])))
                    rem_to_keep = round(max(0.0, rem_to_keep - keep), 4)

                route = self._routes().get((str(row["from_outlet_id"]), str(row["to_outlet_id"])))
                new_cost = route.transport_cost(app_q) if route else float(row["est_transport_cost_inr"])
                conn.execute(
                    """
                    UPDATE transfer_requests
                    SET status = 'approved', approved_qty = ?, est_transport_cost_inr = ?,
                        approved_by = ?, updated_at_utc = ?
                    WHERE transfer_id = ?
                    """,
                    (app_q, new_cost, actor, ts, transfer_id),
                )
                self._audit(
                    conn, transfer_id=transfer_id, from_status="requested", to_status="approved",
                    actor=actor, actor_role=actor_role, qty=app_q,
                    note=reason.strip()[:240] or "Donor approved transfer.",
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_transfer(transfer_id)

    def reject(self, *, transfer_id: str, actor: str, actor_role: str, reason: str = "") -> dict[str, Any]:
        ts = _now_utc()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT status, requested_qty FROM transfer_requests WHERE transfer_id = ?", (transfer_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Transfer '{transfer_id}' not found.")
                cur = str(row["status"])
                if cur not in ("requested", "approved"):
                    raise TransferConflictError(f"Cannot reject transfer in status '{cur}'.")
                conn.execute(
                    "UPDATE transfer_requests SET status = 'rejected', updated_at_utc = ? WHERE transfer_id = ?",
                    (ts, transfer_id),
                )
                self._audit(
                    conn, transfer_id=transfer_id, from_status=cur, to_status="rejected",
                    actor=actor, actor_role=actor_role, qty=float(row["requested_qty"]),
                    note=reason.strip()[:240] or "Rejected by donor/owner.",
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_transfer(transfer_id)

    def cancel(self, *, transfer_id: str, actor: str, actor_role: str, reason: str = "") -> dict[str, Any]:
        ts = _now_utc()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT status, requested_qty FROM transfer_requests WHERE transfer_id = ?", (transfer_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Transfer '{transfer_id}' not found.")
                cur = str(row["status"])
                if cur not in ("requested", "approved"):
                    raise TransferConflictError(f"Cannot cancel transfer in status '{cur}' (stock already left donor if in transit).")
                conn.execute(
                    "UPDATE transfer_requests SET status = 'cancelled', updated_at_utc = ? WHERE transfer_id = ?",
                    (ts, transfer_id),
                )
                self._audit(
                    conn, transfer_id=transfer_id, from_status=cur, to_status="cancelled",
                    actor=actor, actor_role=actor_role, qty=float(row["requested_qty"]),
                    note=reason.strip()[:240] or "Cancelled by receiver/owner.",
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_transfer(transfer_id)

    def dispatch(self, *, transfer_id: str, actor: str, actor_role: str, today: date | None = None, note: str = "") -> dict[str, Any]:
        """Move status ``approved -> in_transit``: deducts exact donor batches atomically."""
        from src.orders import sales_progress
        today_s = (today if today is not None else sales_progress.today_local_date()).isoformat()
        ts = _now_utc()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM transfer_requests WHERE transfer_id = ?", (transfer_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Transfer '{transfer_id}' not found.")
                if str(row["status"]) != "approved":
                    raise TransferConflictError(f"Cannot dispatch transfer in status '{row['status']}' (expected 'approved').")

                batches = conn.execute(
                    "SELECT * FROM transfer_batches WHERE transfer_id = ? AND allocated_qty > 0 ORDER BY expiry_date ASC, id ASC",
                    (transfer_id,),
                ).fetchall()
                total_shipped = 0.0
                # Re-verify ALL donor batches BEFORE deducting any (all-or-nothing!)
                for b in batches:
                    live = conn.execute(
                        "SELECT remaining_qty FROM ledger_batches WHERE batch_id = ? AND outlet_id = ?",
                        (int(b["source_batch_id"]), str(row["from_outlet_id"])),
                    ).fetchone()
                    live_rem = float(live["remaining_qty"]) if live else 0.0
                    ship_q = round(float(b["allocated_qty"]), 4)
                    if live_rem + 1e-6 < ship_q:
                        raise TransferConflictError(
                            f"Stock changed after approval: donor batch {b['batch_code']} has only "
                            f"{live_rem:.2f} left, cannot ship {ship_q:.2f}."
                        )

                for b in batches:
                    ship_q = round(float(b["allocated_qty"]), 4)
                    bid = int(b["source_batch_id"])
                    conn.execute(
                        "UPDATE ledger_batches SET remaining_qty = MAX(0.0, ROUND(remaining_qty - ?, 6)) WHERE batch_id = ?",
                        (ship_q, bid),
                    )
                    conn.execute(
                        """
                        INSERT INTO stock_ledger_events
                            (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, po_id, note, actor, is_demo, timestamp_utc)
                        VALUES ('transfer_out', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            today_s, str(row["from_outlet_id"]), str(row["ingredient_id"]), -ship_q,
                            str(row["unit"]), str(b["expiry_date"])[:10], transfer_id,
                            f"Dispatched {b['batch_code']} to {row['to_outlet_id']} ({transfer_id})", actor, ts,
                        ),
                    )
                    conn.execute("UPDATE transfer_batches SET shipped_qty = ? WHERE id = ?", (ship_q, int(b["id"])))
                    total_shipped = round(total_shipped + ship_q, 4)

                conn.execute(
                    """
                    UPDATE transfer_requests
                    SET status = 'in_transit', shipped_qty = ?, dispatched_by = ?, updated_at_utc = ?
                    WHERE transfer_id = ?
                    """,
                    (total_shipped, actor, ts, transfer_id),
                )
                self._audit(
                    conn, transfer_id=transfer_id, from_status="approved", to_status="in_transit",
                    actor=actor, actor_role=actor_role, qty=total_shipped,
                    note=note.strip()[:240] or f"Dispatched {total_shipped} {row['unit']} from {row['from_outlet_id']}.",
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_transfer(transfer_id)

    def receive(
        self,
        *,
        transfer_id: str,
        actor: str,
        actor_role: str,
        receipts: list[dict[str, Any]],
        receipt_date: date | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Confirm receipt per batch (partial allowed; expired-on-arrival never enters usable stock)."""
        from src.orders import sales_progress
        rec_d = receipt_date if receipt_date is not None else sales_progress.today_local_date()
        rec_s = rec_d.isoformat()
        ts = _now_utc()
        receipt_map = {int(x["source_batch_id"]): round(float(x["received_qty"]), 4) for x in receipts}

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM transfer_requests WHERE transfer_id = ?", (transfer_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Transfer '{transfer_id}' not found.")
                if str(row["status"]) != "in_transit":
                    raise TransferConflictError(f"Cannot receive transfer in status '{row['status']}' (expected 'in_transit').")

                batches = conn.execute(
                    "SELECT * FROM transfer_batches WHERE transfer_id = ? AND shipped_qty > 0 ORDER BY expiry_date ASC, id ASC",
                    (transfer_id,),
                ).fetchall()

                tot_usable = 0.0
                tot_loss = 0.0
                tot_expired = 0.0
                to_oid = str(row["to_outlet_id"])
                iid = str(row["ingredient_id"])
                unit = str(row["unit"])

                for b in batches:
                    sbid = int(b["source_batch_id"])
                    ship_q = round(float(b["shipped_qty"]), 4)
                    rec_q = receipt_map.get(sbid, ship_q)
                    if rec_q < 0 or rec_q > ship_q + 1e-6:
                        raise TransferValidationError(
                            f"Received qty ({rec_q}) for batch {b['batch_code']} must be between 0 and shipped ({ship_q})."
                        )
                    loss_q = round(max(0.0, ship_q - rec_q), 4)
                    exp_s = str(b["expiry_date"])[:10]
                    is_expired = exp_s < rec_s
                    dest_batch_id = None

                    if is_expired:
                        expired_q = rec_q
                        usable_q = 0.0
                        if expired_q > 0:
                            # Record expired-on-arrival strictly as excluded waste event (NEVER usable stock!)
                            conn.execute(
                                """
                                INSERT INTO stock_ledger_events
                                    (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, po_id, note, actor, is_demo, timestamp_utc)
                                VALUES ('waste', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                                """,
                                (
                                    rec_s, to_oid, iid, -expired_q, unit, exp_s, transfer_id,
                                    f"Expired on arrival from {row['from_outlet_id']} (batch {b['batch_code']}, exp {exp_s})",
                                    actor, ts,
                                ),
                            )
                    else:
                        expired_q = 0.0
                        usable_q = rec_q
                        if usable_q > 0:
                            ev_cur = conn.execute(
                                """
                                INSERT INTO stock_ledger_events
                                    (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, po_id, note, actor, is_demo, timestamp_utc)
                                VALUES ('transfer_in', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                                """,
                                (
                                    rec_s, to_oid, iid, usable_q, unit, exp_s, transfer_id,
                                    f"Received {b['batch_code']} from {row['from_outlet_id']} ({transfer_id})", actor, ts,
                                ),
                            )
                            b_cur = conn.execute(
                                """
                                INSERT INTO ledger_batches
                                    (outlet_id, ingredient_id, unit, opening_qty, remaining_qty, received_date, expiry_date, source_event_id, is_demo, note, batch_code)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                                """,
                                (
                                    to_oid, iid, unit, usable_q, usable_q, rec_s, exp_s,
                                    int(ev_cur.lastrowid), f"Transfer {transfer_id} from {row['from_outlet_id']}",
                                    str(b["batch_code"]),
                                ),
                            )
                            dest_batch_id = int(b_cur.lastrowid)

                    if loss_q > 0:
                        conn.execute(
                            """
                            INSERT INTO stock_ledger_events
                                (event_type, event_date, outlet_id, ingredient_id, qty_delta, unit, expiry_date, po_id, note, actor, is_demo, timestamp_utc)
                            VALUES ('transfer_loss', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                            """,
                            (
                                rec_s, to_oid, iid, -loss_q, unit, exp_s, transfer_id,
                                f"Transit shortfall on {b['batch_code']} ({transfer_id}): shipped {ship_q}, received {rec_q}",
                                actor, ts,
                            ),
                        )

                    conn.execute(
                        """
                        UPDATE transfer_batches
                        SET received_qty = ?, loss_qty = ?, expired_on_arrival_qty = ?, dest_batch_id = ?
                        WHERE id = ?
                        """,
                        (usable_q, loss_q, expired_q, dest_batch_id, int(b["id"])),
                    )
                    tot_usable = round(tot_usable + usable_q, 4)
                    tot_loss = round(tot_loss + loss_q, 4)
                    tot_expired = round(tot_expired + expired_q, 4)

                conn.execute(
                    """
                    UPDATE transfer_requests
                    SET status = 'received', received_qty = ?, loss_qty = ?, expired_on_arrival_qty = ?,
                        received_by = ?, updated_at_utc = ?
                    WHERE transfer_id = ?
                    """,
                    (tot_usable, tot_loss, tot_expired, actor, ts, transfer_id),
                )
                self._audit(
                    conn, transfer_id=transfer_id, from_status="in_transit", to_status="received",
                    actor=actor, actor_role=actor_role, qty=tot_usable,
                    note=note.strip()[:240]
                    or f"Received {tot_usable} usable, {tot_loss} transit loss, {tot_expired} expired on arrival.",
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_transfer(transfer_id)
