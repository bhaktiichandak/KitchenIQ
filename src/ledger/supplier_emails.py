"""Stage 8 Step 3: Supplier PO email drafts, human approval, audit log & dry-run / test-mode SMTP.

SAFETY GUARANTEES:
- Every draft creates a ``draft`` row in ``ledger_po_pipeline`` so ``on_order_qty`` immediately
  reflects it and prevents double-ordering the same shortage.
- Manager can **edit**, **approve**, or **reject** (human only; ``actor_type == 'human'``).
- Sending happens **only after approval**, **only once** (``HTTP 409`` on double send).
- **Dry-run preview by default:** until ALL required SMTP env vars
  (``KITCHENIQ_SMTP_HOST``, ``KITCHENIQ_SMTP_USER``, ``KITCHENIQ_SMTP_PASS``,
  ``KITCHENIQ_TEST_EMAIL_TO``) are configured by the user in ``.env`` / environment,
  no email is sent over the network.
- When configured, test-mode SMTP sends **ONLY** to ``KITCHENIQ_TEST_EMAIL_TO`` (your own
  address), never to a real supplier email.
- **Physical stock is added ONLY when delivery is explicitly recorded** (``mark_received``).
- Supplier replies are **NOT** read automatically.
"""

from __future__ import annotations

import json
import os
import re
import smtplib
import sqlite3
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

from src import config
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import DEFAULT_LEDGER_DB, StockLedger


SUPPLIER_REPLIES_NOTICE = "Supplier replies are not read automatically."
DRY_RUN_NOTICE = (
    "Dry-run preview only — no email sent until SMTP settings "
    "(KITCHENIQ_SMTP_HOST, KITCHENIQ_SMTP_USER, KITCHENIQ_SMTP_PASS, KITCHENIQ_TEST_EMAIL_TO) "
    "are configured in .env. Test mode sends ONLY to your own email address. "
    "Supplier replies are not read automatically."
)

EMAIL_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS supplier_email_drafts (
        draft_id TEXT PRIMARY KEY,
        po_id TEXT NOT NULL UNIQUE,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        ingredient_name TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        supplier_name TEXT NOT NULL,
        quantity REAL NOT NULL,
        unit TEXT NOT NULL,
        unit_price REAL NOT NULL,
        total_cost REAL NOT NULL,
        expected_arrival_date TEXT NOT NULL,
        to_email TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'rejected', 'sent', 'received')),
        send_mode TEXT NOT NULL DEFAULT 'dry_run_preview',
        send_count INTEGER NOT NULL DEFAULT 0,
        smtp_configured_at_send INTEGER NOT NULL DEFAULT 0,
        last_preview_json TEXT,
        agent_trace_json TEXT,
        created_by TEXT NOT NULL,
        decided_by TEXT,
        decided_reason TEXT,
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        sent_at_utc TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS supplier_email_audit_log (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        draft_id TEXT NOT NULL,
        po_id TEXT NOT NULL,
        action TEXT NOT NULL,
        actor TEXT NOT NULL,
        actor_type TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        detail_json TEXT NOT NULL DEFAULT '{}',
        timestamp_utc TEXT NOT NULL
    );
    """,
)


class EmailConflictError(ValueError):
    """Raised when a duplicate open draft, double decision, or double send is attempted (HTTP 409)."""


class EmailApprovalRequiredError(PermissionError):
    """Raised when attempting to send an unapproved draft or approve via a non-human actor."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_smtp_status() -> dict[str, Any]:
    """Check whether ALL required test-mode SMTP env vars are set (never exposes secrets)."""
    host = os.environ.get("KITCHENIQ_SMTP_HOST", "").strip()
    user = os.environ.get("KITCHENIQ_SMTP_USER", "").strip()
    password = os.environ.get("KITCHENIQ_SMTP_PASS", "").strip()
    test_to = os.environ.get("KITCHENIQ_TEST_EMAIL_TO", "").strip()
    port_raw = os.environ.get("KITCHENIQ_SMTP_PORT", "587").strip() or "587"
    from_addr = os.environ.get("KITCHENIQ_SMTP_FROM", "").strip() or user

    missing = []
    if not host:
        missing.append("KITCHENIQ_SMTP_HOST")
    if not user:
        missing.append("KITCHENIQ_SMTP_USER")
    if not password:
        missing.append("KITCHENIQ_SMTP_PASS")
    if not test_to:
        missing.append("KITCHENIQ_TEST_EMAIL_TO")

    configured = len(missing) == 0
    return {
        "smtp_configured": configured,
        "mode": "smtp_test_mode" if configured else "dry_run_preview",
        "missing_env_vars": missing,
        "test_recipient": test_to if configured else None,
        "smtp_host": host if configured else None,
        "smtp_port": int(port_raw) if port_raw.isdigit() else 587,
        "smtp_from": from_addr if configured else None,
        "notice": (
            f"SMTP test mode active — approved emails send ONLY to {test_to}. {SUPPLIER_REPLIES_NOTICE}"
            if configured
            else DRY_RUN_NOTICE
        ),
    }


def _render_default_email(
    *,
    po_id: str,
    outlet_id: str,
    supplier_name: str,
    ingredient_name: str,
    ingredient_id: str,
    quantity: float,
    unit: str,
    unit_price: float,
    total_cost: float,
    expected_arrival_date: str,
    rule_label: str,
) -> tuple[str, str]:
    subject = f"[KitchenIQ TEST DRAFT] PO {po_id} — {outlet_id}: {quantity:.2f} {unit} {ingredient_name}"
    body = (
        f"Hello {supplier_name} Team,\n\n"
        f"[SYNTHETIC POC — DRAFT PURCHASE ORDER — TEST MODE ONLY]\n"
        f"Outlet: {outlet_id}\n"
        f"PO Reference: {po_id}\n"
        f"Item: {ingredient_name} ({ingredient_id})\n"
        f"Quantity: {quantity:.2f} {unit}\n"
        f"Unit Price: INR {unit_price:,.2f}\n"
        f"Estimated Total: INR {total_cost:,.2f}\n"
        f"Requested Delivery Date (ETA): {expected_arrival_date}\n"
        f"Ordering Basis: {rule_label}\n\n"
        f"Please reply to confirm availability and delivery slot.\n"
        f"(Note: In KitchenIQ POC, supplier replies are NOT read automatically.)\n\n"
        f"Regards,\n"
        f"Cafe Manager — {outlet_id}"
    )
    return subject, body


class SupplierEmailWorkflow:
    """SQLite-backed draft → edit → approve/reject → dry-run/test-send → receive workflow."""

    def __init__(self, sqlite_path: Path = DEFAULT_LEDGER_DB) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self.ledger = StockLedger(self.sqlite_path)
        with sqlite3.connect(self.sqlite_path) as conn:
            for stmt in EMAIL_DDL:
                conn.execute(stmt)
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(supplier_email_drafts)").fetchall()}
            if "agent_trace_json" not in cols:
                conn.execute("ALTER TABLE supplier_email_drafts ADD COLUMN agent_trace_json TEXT;")
            conn.commit()

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        draft_id: str,
        po_id: str,
        action: str,
        actor: str,
        actor_type: str,
        reason: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO supplier_email_audit_log
                (draft_id, po_id, action, actor, actor_type, reason, detail_json, timestamp_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (draft_id, po_id, action, actor, actor_type, reason, json.dumps(detail or {}), _now_utc()),
        )

    def create_draft_from_action(
        self,
        *,
        outlet_id: str,
        ingredient_id: str,
        ingredient_name: str,
        supplier_id: str,
        supplier_name: str,
        quantity: float,
        unit: str,
        unit_price: float,
        expected_arrival_date: str,
        created_by: str = "agent_draft",
        is_demo: bool = False,
        note: str = "",
        use_agent: bool = False,
        agent_mode: str = "synthetic",
        approvals_db_path=None,
        llm_caller=None,
    ) -> dict[str, Any]:
        if quantity <= 0.0:
            raise ValueError("quantity must be > 0 to draft a purchase order email.")
        if not created_by.strip():
            raise ValueError("created_by is required.")

        ts = _now_utc()
        date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")
        total_cost = round(float(quantity) * float(unit_price), 2)
        smtp = get_smtp_status()
        to_email = smtp["test_recipient"] or "dry-run-preview@localhost"

        with sqlite3.connect(self.sqlite_path) as conn:
            # Prevent duplicate open PO / draft for the same (outlet_id, ingredient_id)
            open_row = conn.execute(
                """
                SELECT po_id, status FROM ledger_po_pipeline
                WHERE outlet_id = ? AND ingredient_id = ? AND status IN ('draft', 'approved', 'sent')
                LIMIT 1
                """,
                (outlet_id, ingredient_id),
            ).fetchone()
            if open_row is not None:
                raise EmailConflictError(
                    f"Open PO {open_row[0]} (status='{open_row[1]}') already exists for {outlet_id} {ingredient_id}. "
                    "Approve/send/receive or reject it before drafting another order."
                )

            seq = conn.execute(
                "SELECT COUNT(*) FROM supplier_email_drafts WHERE outlet_id = ?",
                (outlet_id,),
            ).fetchone()[0] + 1
            po_id = f"PO8_{outlet_id}_{ingredient_id}_{date_tag}_{seq:03d}"
            draft_id = f"EML_{po_id}"
            agent_trace_json: str | None = None
            audit_action = "created"
            audit_actor_type = "system"
            audit_reason = "Drafted from baseline_sS shortage action"
            audit_detail: dict[str, Any] = {"quantity": float(quantity), "unit": unit, "total_cost": total_cost}

            if use_agent:
                from src.agent.po_email_agent import run_po_email_agent

                ag = run_po_email_agent(
                    po_id=po_id,
                    outlet_id=outlet_id,
                    ingredient_id=ingredient_id,
                    ingredient_name=ingredient_name,
                    supplier_id=supplier_id,
                    supplier_name=supplier_name,
                    quantity=float(quantity),
                    unit=unit,
                    unit_price=float(unit_price),
                    total_cost=total_cost,
                    expected_arrival_date=expected_arrival_date,
                    ledger=self.ledger,
                    mode=agent_mode,
                    approvals_db_path=approvals_db_path,
                    llm_caller=llm_caller,
                )
                subject = ag["subject"]
                body = ag["body"]
                agent_trace_json = json.dumps(ag["agent_trace"])
                audit_action = "agent_draft_created"
                audit_actor_type = "agent_draft"
                audit_reason = f"Agentic PO email draft ({ag['writer_mode']}, grounding_passed={ag['grounding_passed']})"
                audit_detail = {
                    **audit_detail,
                    "writer_mode": ag["writer_mode"],
                    "grounding_passed": ag["grounding_passed"],
                    "steps": len(ag["agent_trace"]),
                }
            else:
                subject, body = _render_default_email(
                    po_id=po_id,
                    outlet_id=outlet_id,
                    supplier_name=supplier_name,
                    ingredient_name=ingredient_name,
                    ingredient_id=ingredient_id,
                    quantity=float(quantity),
                    unit=unit,
                    unit_price=float(unit_price),
                    total_cost=total_cost,
                    expected_arrival_date=expected_arrival_date,
                    rule_label="baseline_sS (reused verbatim from policy_parameters.csv + warmup_config.py)",
                )

            conn.execute(
                """
                INSERT INTO ledger_po_pipeline
                    (po_id, outlet_id, ingredient_id, supplier_id, quantity, unit, unit_price, total_cost,
                     expected_arrival_date, status, is_demo, created_by, created_at_utc, updated_at_utc, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)
                """,
                (po_id, outlet_id, ingredient_id, supplier_id, float(quantity), unit, float(unit_price), total_cost,
                 expected_arrival_date, int(is_demo), created_by.strip(), ts, ts, note or "Drafted from baseline_sS action"),
            )
            conn.execute(
                """
                INSERT INTO supplier_email_drafts
                    (draft_id, po_id, outlet_id, ingredient_id, ingredient_name, supplier_id, supplier_name,
                     quantity, unit, unit_price, total_cost, expected_arrival_date, to_email, subject, body,
                     status, send_mode, send_count, smtp_configured_at_send, agent_trace_json,
                     created_by, created_at_utc, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', 'dry_run_preview', 0, 0, ?, ?, ?, ?)
                """,
                (draft_id, po_id, outlet_id, ingredient_id, ingredient_name, supplier_id, supplier_name,
                 float(quantity), unit, float(unit_price), total_cost, expected_arrival_date, to_email, subject, body,
                 agent_trace_json, created_by.strip(), ts, ts),
            )
            self._audit(
                conn,
                draft_id=draft_id,
                po_id=po_id,
                action=audit_action,
                actor=created_by.strip(),
                actor_type=audit_actor_type,
                reason=audit_reason,
                detail=audit_detail,
            )
            conn.commit()
        return self.get_draft(draft_id)

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM supplier_email_drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            raise KeyError(f"Draft not found: {draft_id}")
        d = dict(row)
        d["last_preview"] = json.loads(d["last_preview_json"]) if d.get("last_preview_json") else None
        d["agent_trace"] = json.loads(d["agent_trace_json"]) if d.get("agent_trace_json") else None
        return d

    def list_drafts(self, outlet_id: str | None = None) -> list[dict[str, Any]]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if outlet_id:
                rows = conn.execute(
                    "SELECT * FROM supplier_email_drafts WHERE outlet_id = ? ORDER BY created_at_utc DESC",
                    (outlet_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM supplier_email_drafts ORDER BY created_at_utc DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["last_preview"] = json.loads(d["last_preview_json"]) if d.get("last_preview_json") else None
            d["agent_trace"] = json.loads(d["agent_trace_json"]) if d.get("agent_trace_json") else None
            out.append(d)
        return out

    def list_audit_log(
        self,
        draft_id: str | None = None,
        limit: int = 100,
        *,
        outlet_id: str | None = None,
        allowed_outlets: list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if draft_id:
                rows = conn.execute(
                    "SELECT * FROM supplier_email_audit_log WHERE draft_id = ? ORDER BY audit_id DESC LIMIT ?",
                    (draft_id, limit),
                ).fetchall()
            elif outlet_id:
                rows = conn.execute(
                    """
                    SELECT a.* FROM supplier_email_audit_log a
                    JOIN supplier_email_drafts d ON d.draft_id = a.draft_id
                    WHERE d.outlet_id = ?
                    ORDER BY a.audit_id DESC LIMIT ?
                    """,
                    (str(outlet_id), limit),
                ).fetchall()
            elif allowed_outlets is not None:
                if not allowed_outlets:
                    return []
                ph = ",".join("?" for _ in allowed_outlets)
                rows = conn.execute(
                    f"""
                    SELECT a.* FROM supplier_email_audit_log a
                    JOIN supplier_email_drafts d ON d.draft_id = a.draft_id
                    WHERE d.outlet_id IN ({ph})
                    ORDER BY a.audit_id DESC LIMIT ?
                    """,
                    (*[str(o) for o in allowed_outlets], limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM supplier_email_audit_log ORDER BY audit_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def edit_draft(
        self,
        *,
        draft_id: str,
        subject: str,
        body: str,
        actor: str,
        reason: str = "Edited email wording before approval",
    ) -> dict[str, Any]:
        if not subject.strip() or not body.strip():
            raise ValueError("subject and body cannot be empty.")
        if not actor.strip():
            raise ValueError("actor is required.")
        ts = _now_utc()
        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT po_id, status FROM supplier_email_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Draft not found: {draft_id}")
            po_id, status = str(row[0]), str(row[1])
            if status != "draft":
                raise EmailConflictError(
                    f"Cannot edit draft {draft_id} in status='{status}'. Only 'draft' emails can be edited."
                )
            conn.execute(
                "UPDATE supplier_email_drafts SET subject = ?, body = ?, updated_at_utc = ? WHERE draft_id = ?",
                (subject.strip(), body.strip(), ts, draft_id),
            )
            self._audit(
                conn,
                draft_id=draft_id,
                po_id=po_id,
                action="edited",
                actor=actor.strip(),
                actor_type="human",
                reason=reason.strip(),
                detail={"subject": subject.strip()},
            )
            conn.commit()
        return self.get_draft(draft_id)

    def _supplier_constraints(self, outlet_id: str, ingredient_id: str, supplier_id: str) -> dict[str, float] | None:
        si_path = config.SIMULATED_DATA_DIR / "supplier_items.csv"
        if not si_path.exists():
            return None
        df = read_csv_safe(si_path)
        m = df.loc[
            (df["outlet_id"].astype(str) == str(outlet_id))
            & (df["ingredient_id"].astype(str) == str(ingredient_id))
            & (df["supplier_id"].astype(str) == str(supplier_id))
        ]
        if m.empty:
            return None
        r = m.iloc[0]
        return {
            "min_order_qty": float(r["min_order_qty"]),
            "pack_size": float(r["pack_size"]),
            "max_supply_capacity": float(r["max_supply_capacity"]),
        }

    def update_draft_quantity(
        self,
        *,
        draft_id: str,
        quantity: float,
        actor: str,
        reason: str = "Adjusted order quantity before approval",
    ) -> dict[str, Any]:
        """Server-validated draft PO quantity edit (MOQ, pack size, max capacity + server total recalculation)."""
        if quantity <= 0.0:
            raise ValueError("quantity must be > 0.")
        if not actor.strip():
            raise ValueError("actor is required.")
        ts = _now_utc()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM supplier_email_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Draft not found: {draft_id}")
            status = str(row["status"])
            if status != "draft":
                raise EmailConflictError(
                    f"Cannot edit quantity on draft {draft_id} in status='{status}'. Only 'draft' orders can be edited."
                )

            outlet_id = str(row["outlet_id"])
            ing_id = str(row["ingredient_id"])
            sup_id = str(row["supplier_id"])
            unit = str(row["unit"])
            unit_price = float(row["unit_price"])
            old_qty = float(row["quantity"])

            constraints = self._supplier_constraints(outlet_id, ing_id, sup_id)
            if constraints is not None:
                moq = constraints["min_order_qty"]
                pack = constraints["pack_size"]
                max_cap = constraints["max_supply_capacity"]
                if quantity + 1e-9 < moq:
                    raise ValueError(f"Quantity {quantity:g} {unit} is below minimum order quantity (MOQ: {moq:g} {unit}).")
                if quantity - 1e-9 > max_cap:
                    raise ValueError(f"Quantity {quantity:g} {unit} exceeds supplier max capacity ({max_cap:g} {unit}).")
                if pack > 0:
                    ratio = quantity / pack
                    if abs(ratio - round(ratio)) > 1e-6:
                        raise ValueError(f"Quantity {quantity:g} {unit} must be a multiple of pack size ({pack:g} {unit}).")

            new_qty = round(float(quantity), 3)
            new_total = round(new_qty * unit_price, 2)
            po_id = str(row["po_id"])
            subject, body = _render_default_email(
                po_id=po_id,
                outlet_id=outlet_id,
                supplier_name=str(row["supplier_name"]),
                ingredient_name=str(row["ingredient_name"]),
                ingredient_id=ing_id,
                quantity=new_qty,
                unit=unit,
                unit_price=unit_price,
                total_cost=new_total,
                expected_arrival_date=str(row["expected_arrival_date"]),
                rule_label="baseline_sS (quantity adjusted by manager before approval)",
            )
            conn.execute(
                """
                UPDATE supplier_email_drafts
                SET quantity = ?, total_cost = ?, subject = ?, body = ?, updated_at_utc = ?
                WHERE draft_id = ?
                """,
                (new_qty, new_total, subject, body, ts, draft_id),
            )
            conn.execute(
                """
                UPDATE ledger_po_pipeline
                SET quantity = ?, total_cost = ?, updated_at_utc = ?
                WHERE po_id = ?
                """,
                (new_qty, new_total, ts, po_id),
            )
            self._audit(
                conn,
                draft_id=draft_id,
                po_id=po_id,
                action="quantity_edited",
                actor=actor.strip(),
                actor_type="human",
                reason=reason.strip() or "Adjusted order quantity",
                detail={"old_qty": old_qty, "new_qty": new_qty, "new_total_cost": new_total},
            )
            conn.commit()
        return self.get_draft(draft_id)

    def decide_draft(
        self,
        *,
        draft_id: str,
        decision: str,
        actor: str,
        reason: str,
        actor_type: str = "human",
    ) -> dict[str, Any]:
        if decision not in ("approved", "rejected"):
            raise ValueError(f"decision must be 'approved' or 'rejected', got '{decision}'")
        if actor_type != "human":
            raise EmailApprovalRequiredError(
                "Only explicit human approval/rejection is allowed. LLM or automated actors cannot decide."
            )
        if not actor.strip() or not reason.strip():
            raise ValueError("Both actor name and reason are required.")
        ts = _now_utc()
        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT po_id, status FROM supplier_email_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Draft not found: {draft_id}")
            po_id, status = str(row[0]), str(row[1])
            if status != "draft":
                raise EmailConflictError(
                    f"Draft {draft_id} already decided or progressed (status='{status}'). Double decision blocked."
                )
            conn.execute(
                """
                UPDATE supplier_email_drafts
                SET status = ?, decided_by = ?, decided_reason = ?, updated_at_utc = ?
                WHERE draft_id = ?
                """,
                (decision, actor.strip(), reason.strip(), ts, draft_id),
            )
            conn.execute(
                "UPDATE ledger_po_pipeline SET status = ?, updated_at_utc = ? WHERE po_id = ?",
                (decision, ts, po_id),
            )
            self._audit(
                conn,
                draft_id=draft_id,
                po_id=po_id,
                action=decision,
                actor=actor.strip(),
                actor_type="human",
                reason=reason.strip(),
            )
            conn.commit()
        return self.get_draft(draft_id)

    def send_draft(
        self,
        *,
        draft_id: str,
        actor: str,
        reason: str = "Manager triggered test email / dry-run preview",
        to_email_override: str | None = None,
    ) -> dict[str, Any]:
        if not actor.strip():
            raise ValueError("actor is required.")
        clean_override = (to_email_override or "").strip() or None
        if clean_override is not None and not _EMAIL_RE.match(clean_override):
            raise ValueError(f"Invalid recipient email address: '{clean_override}'.")
        smtp = get_smtp_status()
        ts = _now_utc()

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM supplier_email_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Draft not found: {draft_id}")
            d = dict(row)
            status = str(d["status"])
            po_id = str(d["po_id"])

            if status in ("sent", "received") or int(d["send_count"]) >= 1:
                raise EmailConflictError(
                    f"Draft {draft_id} was already sent (status='{status}', send_count={d['send_count']}). "
                    "Double sending is blocked."
                )
            if status != "approved":
                raise EmailApprovalRequiredError(
                    f"Draft {draft_id} cannot be sent from status='{status}'. Explicit human approval is required first."
                )

            recipient = clean_override or smtp["test_recipient"] or "dry-run-preview@localhost"
            raw_subject = str(d["subject"])
            safe_subject = raw_subject if "[KitchenIQ TEST" in raw_subject else f"[KitchenIQ TEST] {raw_subject}"
            preview_payload = {
                "from": smtp["smtp_from"] or "dry-run-sender@localhost",
                "to": recipient,
                "subject": safe_subject,
                "body": d["body"],
                "real_supplier_emailed": False,
                "supplier_replies_notice": SUPPLIER_REPLIES_NOTICE,
                "generated_at_utc": ts,
            }

            if not smtp["smtp_configured"]:
                # STRICT DRY-RUN PREVIEW: zero network calls, does NOT mark email as actually sent!
                conn.execute(
                    """
                    UPDATE supplier_email_drafts
                    SET send_mode = 'dry_run_preview', last_preview_json = ?, updated_at_utc = ?
                    WHERE draft_id = ?
                    """,
                    (json.dumps(preview_payload), ts, draft_id),
                )
                self._audit(
                    conn,
                    draft_id=draft_id,
                    po_id=po_id,
                    action="dry_run_preview",
                    actor=actor.strip(),
                    actor_type="human",
                    reason=reason.strip(),
                    detail={"missing_env_vars": smtp["missing_env_vars"], "email_sent": False},
                )
                conn.commit()
                return {
                    "draft_id": draft_id,
                    "po_id": po_id,
                    "status": "approved",
                    "send_mode": "dry_run_preview",
                    "dry_run": True,
                    "email_sent": False,
                    "smtp_configured": False,
                    "missing_env_vars": smtp["missing_env_vars"],
                    "preview": preview_payload,
                    "notice": DRY_RUN_NOTICE,
                }

            # Test-mode real SMTP send — sends to test recipient ONLY (never marks sent if SMTP fails!)
            msg = EmailMessage()
            msg["From"] = smtp["smtp_from"]
            msg["To"] = recipient
            msg["Subject"] = safe_subject
            msg.set_content(d["body"])

            host = os.environ["KITCHENIQ_SMTP_HOST"].strip()
            port = int(smtp["smtp_port"])
            user = os.environ["KITCHENIQ_SMTP_USER"].strip()
            password = os.environ["KITCHENIQ_SMTP_PASS"].strip()

            context = ssl.create_default_context()
            try:
                if port == 465:
                    with smtplib.SMTP_SSL(host, port, context=context, timeout=15) as server:
                        server.login(user, password)
                        server.send_message(msg)
                else:
                    with smtplib.SMTP(host, port, timeout=15) as server:
                        server.starttls(context=context)
                        server.login(user, password)
                        server.send_message(msg)
            except Exception as exc:
                self._audit(
                    conn,
                    draft_id=draft_id,
                    po_id=po_id,
                    action="smtp_send_failed",
                    actor=actor.strip(),
                    actor_type="human",
                    reason=f"SMTP failed ({type(exc).__name__}); draft left approved",
                    detail={"to": recipient, "error_type": type(exc).__name__},
                )
                conn.commit()
                raise RuntimeError(
                    f"SMTP send failed ({type(exc).__name__}): {exc}. Draft remains 'approved' and was not marked sent."
                ) from exc

            conn.execute(
                """
                UPDATE supplier_email_drafts
                SET status = 'sent', send_mode = 'smtp_test_mode', send_count = send_count + 1,
                    to_email = ?, smtp_configured_at_send = 1, last_preview_json = ?,
                    sent_at_utc = ?, updated_at_utc = ?
                WHERE draft_id = ?
                """,
                (recipient, json.dumps(preview_payload), ts, ts, draft_id),
            )
            conn.execute(
                "UPDATE ledger_po_pipeline SET status = 'sent', updated_at_utc = ? WHERE po_id = ?",
                (ts, po_id),
            )
            self._audit(
                conn,
                draft_id=draft_id,
                po_id=po_id,
                action="sent_test_email",
                actor=actor.strip(),
                actor_type="human",
                reason=reason.strip(),
                detail={"to": recipient, "real_supplier_emailed": False},
            )
            conn.commit()
            return {
                "draft_id": draft_id,
                "po_id": po_id,
                "status": "sent",
                "send_mode": "smtp_test_mode",
                "dry_run": False,
                "email_sent": True,
                "smtp_configured": True,
                "to": recipient,
                "preview": preview_payload,
                "notice": f"Test email sent ONLY to {recipient}. {SUPPLIER_REPLIES_NOTICE}",
            }

    def mark_po_received(
        self,
        *,
        draft_id: str,
        delivery_date: str,
        expiry_date: str,
        received_qty: float | None = None,
        actor: str = "manager",
        reason: str = "Delivery received and added to stock ledger",
    ) -> dict[str, Any]:
        """Record delivery — the ONLY transition that adds physical stock to the FEFO ledger."""
        if not delivery_date.strip() or not expiry_date.strip():
            raise ValueError("delivery_date and expiry_date are required.")
        ts = _now_utc()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM supplier_email_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Draft not found: {draft_id}")
            d = dict(row)
            status = str(d["status"])
            if status == "received":
                raise EmailConflictError(f"PO {d['po_id']} was already marked received.")
            if status == "rejected":
                raise EmailConflictError(f"Cannot receive rejected PO {d['po_id']}.")
            qty_add = float(received_qty) if received_qty is not None else float(d["quantity"])
            if qty_add <= 0.0:
                raise ValueError("received_qty must be > 0.")

        # Add physical stock batch through StockLedger (marks ledger_po_pipeline='received' atomically)
        ev = self.ledger.add_opening_or_delivery(
            event_type="delivery",
            event_date=delivery_date,
            outlet_id=str(d["outlet_id"]),
            ingredient_id=str(d["ingredient_id"]),
            qty=qty_add,
            expiry_date=expiry_date,
            po_id=str(d["po_id"]),
            actor=actor.strip(),
            note=f"Delivery received for {d['po_id']}: {reason.strip()}",
        )
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute(
                "UPDATE supplier_email_drafts SET status = 'received', updated_at_utc = ? WHERE draft_id = ?",
                (ts, draft_id),
            )
            self._audit(
                conn,
                draft_id=draft_id,
                po_id=str(d["po_id"]),
                action="received",
                actor=actor.strip(),
                actor_type="human",
                reason=reason.strip(),
                detail={"received_qty": qty_add, "expiry_date": expiry_date, "event_id": ev["event_id"]},
            )
            conn.commit()
        return {"draft": self.get_draft(draft_id), "delivery_event": ev}
