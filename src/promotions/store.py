"""SQLite store for Phase 5 promotion calendar, marketing posters, audit log & uplift check.

Uses isolated runtime DB ``data/simulated/promotions_v1.sqlite`` (gitignored).
"""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src import config

DEFAULT_PROMOTIONS_DB: Path = config.SIMULATED_DATA_DIR / "promotions_v1.sqlite"
ALLOWED_EVENT_TYPES: tuple[str, ...] = ("promotion", "festival", "campaign", "local_event")
ALLOWED_PROMO_STATUSES: tuple[str, ...] = ("planned", "approved", "cancelled")
ALLOWED_TEMPLATES: tuple[str, ...] = ("cafe_warm", "bold_special", "fresh_mint")


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class PromotionsStore:
    """Thread-safe SQLite store for editable promotion calendar and poster approvals."""

    def __init__(self, sqlite_path: Path | None = None) -> None:
        self.sqlite_path = Path(sqlite_path) if sqlite_path is not None else DEFAULT_PROMOTIONS_DB
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.sqlite_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS promotion_calendar (
                    promo_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    outlet_id TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    title TEXT NOT NULL,
                    event_type TEXT NOT NULL DEFAULT 'promotion',
                    expected_uplift_pct REAL NOT NULL DEFAULT 30.0,
                    status TEXT NOT NULL DEFAULT 'planned',
                    notes TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_promo_cal_outlet_date
                    ON promotion_calendar (outlet_id, event_date);

                CREATE TABLE IF NOT EXISTS marketing_posters (
                    poster_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    outlet_id TEXT NOT NULL,
                    offer_id TEXT NOT NULL,
                    dish_name TEXT NOT NULL,
                    customer_label TEXT NOT NULL,
                    regular_price_inr REAL NOT NULL,
                    discounted_price_inr REAL NOT NULL,
                    discount_pct REAL NOT NULL,
                    valid_until TEXT NOT NULL,
                    template_style TEXT NOT NULL DEFAULT 'cafe_warm',
                    tagline TEXT NOT NULL,
                    tagline_source TEXT NOT NULL DEFAULT 'offline',
                    qr_url TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    created_by TEXT NOT NULL,
                    approved_by TEXT,
                    approved_at_utc TEXT,
                    updated_at_utc TEXT NOT NULL,
                    UNIQUE (outlet_id, offer_id)
                );
                CREATE INDEX IF NOT EXISTS idx_posters_outlet_status
                    ON marketing_posters (outlet_id, status);

                CREATE TABLE IF NOT EXISTS promotions_audit_log (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    outlet_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at_utc TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        action: str,
        entity_type: str,
        entity_id: str,
        outlet_id: str,
        actor: str,
        actor_role: str,
        detail: str = "",
    ) -> None:
        conn.execute(
            """
            INSERT INTO promotions_audit_log
                (action, entity_type, entity_id, outlet_id, actor, actor_role, detail, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (action, entity_type, str(entity_id), outlet_id, actor, actor_role, detail[:500], _now_utc()),
        )

    # ── Promotion Calendar CRUD ─────────────────────────────────────────
    def list_calendar(self, *, outlet_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if outlet_id:
                rows = conn.execute(
                    "SELECT * FROM promotion_calendar WHERE outlet_id = ? ORDER BY event_date ASC, promo_id ASC",
                    (outlet_id.strip().upper(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM promotion_calendar ORDER BY event_date ASC, outlet_id ASC, promo_id ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def get_calendar_item(self, promo_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM promotion_calendar WHERE promo_id = ?", (int(promo_id),)).fetchone()
        return dict(row) if row is not None else None

    def create_calendar_item(
        self,
        *,
        outlet_id: str,
        event_date: str,
        title: str,
        event_type: str = "promotion",
        expected_uplift_pct: float = 30.0,
        status: str = "planned",
        notes: str = "",
        actor: str,
        actor_role: str,
    ) -> dict[str, Any]:
        oid = outlet_id.strip().upper()
        et = event_type.strip().lower()
        st = status.strip().lower()
        if et not in ALLOWED_EVENT_TYPES:
            raise ValueError(f"Unsupported event_type '{event_type}'. Allowed: {', '.join(ALLOWED_EVENT_TYPES)}.")
        if st not in ALLOWED_PROMO_STATUSES:
            raise ValueError(f"Unsupported status '{status}'. Allowed: {', '.join(ALLOWED_PROMO_STATUSES)}.")
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("title is required.")
        ts = _now_utc()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO promotion_calendar
                    (outlet_id, event_date, title, event_type, expected_uplift_pct, status, notes, created_by, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (oid, event_date.strip()[:10], clean_title[:120], et, round(float(expected_uplift_pct), 2), st, notes.strip()[:300], actor, ts),
            )
            pid = int(cur.lastrowid)
            self._audit(
                conn,
                action="calendar_created",
                entity_type="promotion",
                entity_id=str(pid),
                outlet_id=oid,
                actor=actor,
                actor_role=actor_role,
                detail=f"{event_date[:10]} · {clean_title[:80]} ({et}, {st})",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM promotion_calendar WHERE promo_id = ?", (pid,)).fetchone()
        return dict(row)

    def update_calendar_item(
        self,
        promo_id: int,
        *,
        title: str | None = None,
        event_date: str | None = None,
        event_type: str | None = None,
        expected_uplift_pct: float | None = None,
        status: str | None = None,
        notes: str | None = None,
        actor: str,
        actor_role: str,
    ) -> dict[str, Any]:
        existing = self.get_calendar_item(promo_id)
        if existing is None:
            raise KeyError(f"Promotion {promo_id} not found.")
        new_title = title.strip()[:120] if title is not None else existing["title"]
        if not new_title:
            raise ValueError("title cannot be empty.")
        new_date = event_date.strip()[:10] if event_date is not None else existing["event_date"]
        new_type = event_type.strip().lower() if event_type is not None else existing["event_type"]
        if new_type not in ALLOWED_EVENT_TYPES:
            raise ValueError(f"Unsupported event_type '{new_type}'.")
        new_status = status.strip().lower() if status is not None else existing["status"]
        if new_status not in ALLOWED_PROMO_STATUSES:
            raise ValueError(f"Unsupported status '{new_status}'.")
        new_uplift = round(float(expected_uplift_pct), 2) if expected_uplift_pct is not None else float(existing["expected_uplift_pct"])
        new_notes = notes.strip()[:300] if notes is not None else existing["notes"]
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE promotion_calendar
                SET title=?, event_date=?, event_type=?, expected_uplift_pct=?, status=?, notes=?, updated_at_utc=?
                WHERE promo_id=?
                """,
                (new_title, new_date, new_type, new_uplift, new_status, new_notes, _now_utc(), int(promo_id)),
            )
            self._audit(
                conn,
                action="calendar_updated",
                entity_type="promotion",
                entity_id=str(promo_id),
                outlet_id=existing["outlet_id"],
                actor=actor,
                actor_role=actor_role,
                detail=f"{new_date} · {new_title[:80]} ({new_status})",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM promotion_calendar WHERE promo_id = ?", (int(promo_id),)).fetchone()
        return dict(row)

    def delete_calendar_item(self, promo_id: int, *, actor: str, actor_role: str) -> bool:
        existing = self.get_calendar_item(promo_id)
        if existing is None:
            raise KeyError(f"Promotion {promo_id} not found.")
        with self._connect() as conn:
            conn.execute("DELETE FROM promotion_calendar WHERE promo_id = ?", (int(promo_id),))
            self._audit(
                conn,
                action="calendar_deleted",
                entity_type="promotion",
                entity_id=str(promo_id),
                outlet_id=existing["outlet_id"],
                actor=actor,
                actor_role=actor_role,
                detail=f"Deleted {existing['event_date']} · {existing['title'][:80]}",
            )
            conn.commit()
        return True

    def export_calendar_csv(self, *, outlet_id: str | None = None) -> str:
        """Export non-cancelled calendar items as forecast-compatible CSV."""
        rows = [r for r in self.list_calendar(outlet_id=outlet_id) if r["status"] != "cancelled"]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["date", "outlet_id", "event_name", "event_type", "is_promo", "is_festival", "expected_uplift_pct", "status"])
        for r in rows:
            is_promo = 1 if r["event_type"] in ("promotion", "campaign") else 0
            is_fest = 1 if r["event_type"] == "festival" else 0
            writer.writerow([r["event_date"], r["outlet_id"], r["title"], r["event_type"], is_promo, is_fest, r["expected_uplift_pct"], r["status"]])
        return buf.getvalue()

    def measure_promotion_uplift(self, *, outlet_id: str, order_store: Any) -> dict[str, Any]:
        """Compare real served/billed QR sales on promo vs non-promo dates (honest when sparse)."""
        oid = outlet_id.strip().upper()
        promos = [r for r in self.list_calendar(outlet_id=oid) if r["status"] != "cancelled"]
        promo_dates = {r["event_date"] for r in promos}
        real_rows = order_store.get_real_daily_sales(outlet_id=oid) if order_store is not None else []
        if not real_rows or not promo_dates:
            return {
                "outlet_id": oid,
                "assumed_uplift_pct": 30.0,
                "measured": False,
                "promo_days_with_real_orders": 0,
                "baseline_days_with_real_orders": 0,
                "measured_uplift_pct": None,
                "message": "No real promo orders yet — +30% uplift is an assumption.",
            }
        by_date: dict[str, float] = {}
        for r in real_rows:
            d = str(r["sale_date"])
            by_date[d] = by_date.get(d, 0.0) + float(r.get("qty_sold") or 0.0)
        promo_vals = [v for d, v in by_date.items() if d in promo_dates]
        base_vals = [v for d, v in by_date.items() if d not in promo_dates]
        if not promo_vals or not base_vals:
            return {
                "outlet_id": oid,
                "assumed_uplift_pct": 30.0,
                "measured": False,
                "promo_days_with_real_orders": len(promo_vals),
                "baseline_days_with_real_orders": len(base_vals),
                "measured_uplift_pct": None,
                "message": "Not enough real promo and non-promo days yet — +30% uplift is an assumption.",
            }
        avg_promo = sum(promo_vals) / len(promo_vals)
        avg_base = sum(base_vals) / len(base_vals)
        uplift = round(100.0 * (avg_promo - avg_base) / avg_base, 1) if avg_base > 0 else None
        return {
            "outlet_id": oid,
            "assumed_uplift_pct": 30.0,
            "measured": uplift is not None,
            "promo_days_with_real_orders": len(promo_vals),
            "baseline_days_with_real_orders": len(base_vals),
            "avg_units_promo_day": round(avg_promo, 2),
            "avg_units_non_promo_day": round(avg_base, 2),
            "measured_uplift_pct": uplift,
            "message": f"Observed {uplift:+.1f}% on {len(promo_vals)} real promo day(s) vs {len(base_vals)} non-promo day(s) (small sample; assumed +30%)."
            if uplift is not None
            else "Baseline real sales are zero — +30% uplift remains an assumption.",
        }

    # ── Marketing Posters CRUD ──────────────────────────────────────────
    def list_posters(self, *, outlet_id: str, approved_only: bool = False) -> list[dict[str, Any]]:
        oid = outlet_id.strip().upper()
        with self._connect() as conn:
            if approved_only:
                rows = conn.execute(
                    "SELECT * FROM marketing_posters WHERE outlet_id = ? AND status = 'approved' ORDER BY poster_id DESC",
                    (oid,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM marketing_posters WHERE outlet_id = ? ORDER BY poster_id DESC",
                    (oid,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_poster(self, poster_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM marketing_posters WHERE poster_id = ?", (int(poster_id),)).fetchone()
        return dict(row) if row is not None else None

    def upsert_poster_draft(
        self,
        *,
        outlet_id: str,
        offer_id: str,
        dish_name: str,
        customer_label: str,
        regular_price_inr: float,
        discounted_price_inr: float,
        discount_pct: float,
        valid_until: str,
        template_style: str,
        tagline: str,
        tagline_source: str,
        qr_url: str,
        actor: str,
        actor_role: str,
    ) -> dict[str, Any]:
        if template_style not in ALLOWED_TEMPLATES:
            raise ValueError(f"Unsupported template_style '{template_style}'.")
        oid = outlet_id.strip().upper()
        ts = _now_utc()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT poster_id, status FROM marketing_posters WHERE outlet_id = ? AND offer_id = ?",
                (oid, offer_id),
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO marketing_posters
                        (outlet_id, offer_id, dish_name, customer_label, regular_price_inr, discounted_price_inr,
                         discount_pct, valid_until, template_style, tagline, tagline_source, qr_url,
                         status, created_by, approved_by, approved_at_utc, updated_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, NULL, NULL, ?)
                    """,
                    (
                        oid, offer_id, dish_name, customer_label,
                        round(float(regular_price_inr), 2), round(float(discounted_price_inr), 2),
                        round(float(discount_pct), 2), valid_until[:10], template_style,
                        tagline, tagline_source, qr_url, actor, ts,
                    ),
                )
                pid = int(cur.lastrowid)
                action = "poster_created"
            else:
                pid = int(existing["poster_id"])
                # Refreshing server prices/tagline resets status to 'draft' so manager re-approves
                conn.execute(
                    """
                    UPDATE marketing_posters
                    SET dish_name=?, customer_label=?, regular_price_inr=?, discounted_price_inr=?,
                        discount_pct=?, valid_until=?, template_style=?, tagline=?, tagline_source=?,
                        qr_url=?, status='draft', approved_by=NULL, approved_at_utc=NULL, updated_at_utc=?
                    WHERE poster_id=?
                    """,
                    (
                        dish_name, customer_label,
                        round(float(regular_price_inr), 2), round(float(discounted_price_inr), 2),
                        round(float(discount_pct), 2), valid_until[:10], template_style,
                        tagline, tagline_source, qr_url, ts, pid,
                    ),
                )
                action = "poster_regenerated"
            self._audit(
                conn,
                action=action,
                entity_type="poster",
                entity_id=str(pid),
                outlet_id=oid,
                actor=actor,
                actor_role=actor_role,
                detail=f"{offer_id} · {dish_name} · {template_style} · {tagline_source}",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM marketing_posters WHERE poster_id = ?", (pid,)).fetchone()
        return dict(row)

    def update_poster(
        self,
        poster_id: int,
        *,
        template_style: str | None = None,
        tagline: str | None = None,
        tagline_source: str = "manager_edit",
        actor: str,
        actor_role: str,
    ) -> dict[str, Any]:
        existing = self.get_poster(poster_id)
        if existing is None:
            raise KeyError(f"Poster {poster_id} not found.")
        new_tpl = template_style if template_style is not None else existing["template_style"]
        if new_tpl not in ALLOWED_TEMPLATES:
            raise ValueError(f"Unsupported template_style '{new_tpl}'.")
        new_tag = tagline if tagline is not None else existing["tagline"]
        new_src = tagline_source if tagline is not None else existing["tagline_source"]
        with self._connect() as conn:
            # Editing resets approval so only reviewed content stays approved
            conn.execute(
                """
                UPDATE marketing_posters
                SET template_style=?, tagline=?, tagline_source=?, status='draft',
                    approved_by=NULL, approved_at_utc=NULL, updated_at_utc=?
                WHERE poster_id=?
                """,
                (new_tpl, new_tag, new_src, _now_utc(), int(poster_id)),
            )
            self._audit(
                conn,
                action="poster_edited",
                entity_type="poster",
                entity_id=str(poster_id),
                outlet_id=existing["outlet_id"],
                actor=actor,
                actor_role=actor_role,
                detail=f"{new_tpl} · {new_tag[:80]}",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM marketing_posters WHERE poster_id = ?", (int(poster_id),)).fetchone()
        return dict(row)

    def approve_poster(self, poster_id: int, *, actor: str, actor_role: str) -> dict[str, Any]:
        existing = self.get_poster(poster_id)
        if existing is None:
            raise KeyError(f"Poster {poster_id} not found.")
        ts = _now_utc()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE marketing_posters
                SET status='approved', approved_by=?, approved_at_utc=?, updated_at_utc=?
                WHERE poster_id=?
                """,
                (actor, ts, ts, int(poster_id)),
            )
            self._audit(
                conn,
                action="poster_approved",
                entity_type="poster",
                entity_id=str(poster_id),
                outlet_id=existing["outlet_id"],
                actor=actor,
                actor_role=actor_role,
                detail=f"Approved {existing['offer_id']} ({existing['dish_name']}, {existing['template_style']})",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM marketing_posters WHERE poster_id = ?", (int(poster_id),)).fetchone()
        return dict(row)

    def list_audit_log(self, *, outlet_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._connect() as conn:
            if outlet_id:
                rows = conn.execute(
                    "SELECT * FROM promotions_audit_log WHERE outlet_id = ? ORDER BY audit_id DESC LIMIT ?",
                    (outlet_id.strip().upper(), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM promotions_audit_log ORDER BY audit_id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [dict(r) for r in rows]
