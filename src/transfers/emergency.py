"""Phase 3: Emergency Nearest-Outlet transfer ranking, worth-it margin gate, overrides & timeout escalations.

RULES:
- Whole-day ETAs only when ``travel_minutes`` is unset ("same day" / "next day" / "in N days").
  Never invents coordinates or fake hour-level ETAs.
- Margin saved uses ``min(requested_qty, real_shortage_after_on_order)`` (never requested qty above
  real shortage, never double-counting open normal POs or active inbound transfers). Clearly marked
  as a **synthetic assumption**.
- Worth-it gate override requires a written reason and is restricted strictly to ``owner`` or the
  **receiving outlet's** ``manager`` (never hardcoded to OUT01).
- Urgent requests have a configurable response timeout (default 30 min); overdue requests escalate
  to the next ranked donor and notify the owner, with every escalation logged.
- Still requires donor approval + receiver confirmation + full audit log (never auto-executes).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger
from src.transfers.policy import (
    TransferPolicy,
    TransferRoute,
    compute_daily_p50_demand_by_outlet,
    load_ingredient_meta,
    load_transfer_policy,
    load_transfer_routes,
)
from src.transfers.store import (
    TransferConflictError,
    TransferStore,
    TransferValidationError,
)

DEFAULT_URGENT_TIMEOUT_MINUTES: int = 30
ALL_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")

EMERGENCY_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS route_travel_times (
        from_outlet_id TEXT NOT NULL,
        to_outlet_id TEXT NOT NULL,
        travel_minutes REAL CHECK (travel_minutes IS NULL OR travel_minutes > 0),
        updated_by TEXT NOT NULL DEFAULT '',
        updated_at_utc TEXT NOT NULL,
        PRIMARY KEY (from_outlet_id, to_outlet_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS emergency_escalations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        transfer_id TEXT NOT NULL,
        step_num INTEGER NOT NULL,
        from_donor_id TEXT NOT NULL,
        next_donor_id TEXT,
        notified_owner INTEGER NOT NULL DEFAULT 1,
        timeout_minutes INTEGER NOT NULL,
        reason TEXT NOT NULL,
        created_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS emergency_worth_it_overrides (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        transfer_id TEXT NOT NULL,
        to_outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        shortage_qty REAL NOT NULL,
        margin_saved_inr REAL NOT NULL,
        transport_cost_inr REAL NOT NULL,
        net_benefit_inr REAL NOT NULL,
        override_reason TEXT NOT NULL,
        overridden_by TEXT NOT NULL,
        overridden_role TEXT NOT NULL,
        created_at_utc TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_emerg_esc_tid ON emergency_escalations (transfer_id, step_num);",
    "CREATE INDEX IF NOT EXISTS idx_emerg_ovr_to ON emergency_worth_it_overrides (to_outlet_id);",
)

TRANSFER_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("is_urgent", "INTEGER NOT NULL DEFAULT 0"),
    ("urgency", "TEXT NOT NULL DEFAULT 'normal'"),
    ("response_timeout_minutes", "INTEGER"),
    ("response_deadline_utc", "TEXT"),
    ("escalation_count", "INTEGER NOT NULL DEFAULT 0"),
    ("ranked_donors_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("worth_it_passed", "INTEGER"),
    ("worth_it_override_reason", "TEXT NOT NULL DEFAULT ''"),
    ("worth_it_override_by", "TEXT"),
    ("real_shortage_qty", "REAL"),
    ("margin_saved_inr", "REAL"),
    ("net_benefit_inr", "REAL"),
    ("eta_label", "TEXT NOT NULL DEFAULT ''"),
)


def _now_utc_dt(now_utc: datetime | None = None) -> datetime:
    if now_utc is None:
        return datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=timezone.utc)
    return now_utc.astimezone(timezone.utc)


def ensure_emergency_schema(sqlite_path: Path) -> None:
    """Idempotently add Phase 3 emergency tables & nullable/default columns without altering existing rows."""
    with sqlite3.connect(sqlite_path) as conn:
        for stmt in EMERGENCY_DDL:
            conn.execute(stmt)
        existing_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(transfer_requests)").fetchall()}
        if existing_cols:
            for col_name, col_def in TRANSFER_EXTRA_COLUMNS:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE transfer_requests ADD COLUMN {col_name} {col_def}")
        conn.commit()


def format_route_eta(lead_time_days: int, travel_minutes: float | None) -> dict[str, Any]:
    """Return honest ETA wording: minutes ONLY when travel_minutes is filled; else whole-day lead time."""
    if travel_minutes is not None and float(travel_minutes) > 0:
        mins = int(round(float(travel_minutes)))
        return {
            "eta_label": f"~{mins} min",
            "eta_is_minutes": True,
            "travel_minutes": round(float(travel_minutes), 1),
            "eta_note": "Based on manager-entered travel_minutes.",
        }
    days = max(0, int(lead_time_days))
    if days == 0:
        label = "same day"
    elif days == 1:
        label = "next day"
    else:
        label = f"in {days} days"
    return {
        "eta_label": label,
        "eta_is_minutes": False,
        "travel_minutes": None,
        "eta_note": "travel_minutes not set — showing whole-day lead time from transfer_costs.csv (no hour ETA invented).",
    }


def list_travel_times(sqlite_path: Path, routes: dict[tuple[str, str], TransferRoute] | None = None) -> list[dict[str, Any]]:
    ensure_emergency_schema(sqlite_path)
    rmap = routes if routes is not None else load_transfer_routes()
    saved: dict[tuple[str, str], dict[str, Any]] = {}
    with sqlite3.connect(sqlite_path) as conn:
        conn.row_factory = sqlite3.Row
        for r in conn.execute("SELECT * FROM route_travel_times").fetchall():
            saved[(str(r["from_outlet_id"]), str(r["to_outlet_id"]))] = dict(r)
    out: list[dict[str, Any]] = []
    for (frm, to), route in sorted(rmap.items()):
        rec = saved.get((frm, to))
        tm = float(rec["travel_minutes"]) if rec and rec["travel_minutes"] is not None else None
        eta = format_route_eta(route.lead_time_days, tm)
        out.append({
            "from_outlet_id": frm,
            "to_outlet_id": to,
            "distance_km": route.distance_km,
            "lead_time_days": route.lead_time_days,
            "cold_chain_allowed": route.cold_chain_allowed,
            "fixed_cost_inr": route.fixed_cost,
            "cost_per_unit_inr": route.cost_per_unit,
            "travel_minutes": tm,
            "eta_label": eta["eta_label"],
            "eta_note": eta["eta_note"],
            "updated_by": str(rec["updated_by"]) if rec else "",
            "updated_at_utc": str(rec["updated_at_utc"]) if rec else "",
        })
    return out


def set_travel_time(
    sqlite_path: Path,
    *,
    from_outlet_id: str,
    to_outlet_id: str,
    travel_minutes: float | None,
    actor: str,
) -> dict[str, Any]:
    ensure_emergency_schema(sqlite_path)
    frm = str(from_outlet_id).strip().upper()
    to = str(to_outlet_id).strip().upper()
    if frm == to:
        raise TransferValidationError("from_outlet_id and to_outlet_id must differ.")
    routes = load_transfer_routes()
    route = routes.get((frm, to))
    if route is None:
        raise TransferValidationError(f"No route configured for {frm} → {to}.")
    if travel_minutes is not None and (float(travel_minutes) <= 0 or float(travel_minutes) > 1440):
        raise TransferValidationError("travel_minutes must be between 1 and 1440 (or null to clear).")
    ts = _now_utc_dt().isoformat()
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            """
            INSERT INTO route_travel_times (from_outlet_id, to_outlet_id, travel_minutes, updated_by, updated_at_utc)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(from_outlet_id, to_outlet_id) DO UPDATE SET
                travel_minutes = excluded.travel_minutes,
                updated_by = excluded.updated_by,
                updated_at_utc = excluded.updated_at_utc
            """,
            (frm, to, round(float(travel_minutes), 1) if travel_minutes is not None else None, actor, ts),
        )
        conn.commit()
    eta = format_route_eta(route.lead_time_days, travel_minutes)
    return {
        "from_outlet_id": frm,
        "to_outlet_id": to,
        "lead_time_days": route.lead_time_days,
        **eta,
        "updated_by": actor,
        "updated_at_utc": ts,
    }


def _load_travel_map(sqlite_path: Path) -> dict[tuple[str, str], float | None]:
    ensure_emergency_schema(sqlite_path)
    with sqlite3.connect(sqlite_path) as conn:
        rows = conn.execute("SELECT from_outlet_id, to_outlet_id, travel_minutes FROM route_travel_times").fetchall()
    return {(str(r[0]), str(r[1])): (float(r[2]) if r[2] is not None else None) for r in rows}


def compute_ingredient_unit_gross_margin(ingredient_id: str) -> float:
    """Weighted dish gross margin per unit of ingredient (synthetic assumption from recipes + ingredients CSVs)."""
    iid = str(ingredient_id).strip().upper()
    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    cost_map = {str(r.ingredient_id): float(r.default_unit_cost) for r in ing_df.itertuples(index=False)}
    # Latest regular dish price from raw sales or live forecast
    price_map: dict[str, float] = {}
    fc_path = EXTENDED_SYNTH_DIR / "live_forecast_today.csv"
    if fc_path.exists():
        fc = read_csv_safe(fc_path)
        for mid, grp in fc.groupby("menu_item_id"):
            price_map[str(mid)] = float(grp["regular_price"].iloc[0])

    # Compute per-dish gross margin = price - sum(qty * unit_cost)
    dish_cost: dict[str, float] = {}
    uses: list[tuple[str, float]] = []
    for r in recipes.itertuples(index=False):
        mid = str(r.menu_item_id)
        r_iid = str(r.ingredient_id)
        q = float(r.qty_per_serving)
        dish_cost[mid] = dish_cost.get(mid, 0.0) + q * cost_map.get(r_iid, 0.0)
        if r_iid == iid and q > 0:
            uses.append((mid, q))

    if not uses:
        return round(cost_map.get(iid, 0.0) * 0.5, 2)

    margins = []
    for mid, q in uses:
        price = price_map.get(mid, dish_cost.get(mid, 0.0) * 2.0)
        gm_per_plate = max(0.0, price - dish_cost.get(mid, 0.0))
        margins.append(gm_per_plate / q)
    # Conservative: use median across dishes using this ingredient
    margins.sort()
    mid_idx = len(margins) // 2
    val = margins[mid_idx] if len(margins) % 2 == 1 else 0.5 * (margins[mid_idx - 1] + margins[mid_idx])
    return round(val, 2)


def get_open_on_order_and_inbound(
    sqlite_path: Path,
    *,
    to_outlet_id: str,
    ingredient_id: str,
) -> tuple[float, float]:
    """Return ``(normal_po_on_order_qty, active_inbound_transfer_qty)`` for ``(to_outlet_id, ingredient_id)``."""
    oid = str(to_outlet_id).strip().upper()
    iid = str(ingredient_id).strip().upper()
    po_qty = 0.0
    tr_qty = 0.0
    with sqlite3.connect(sqlite_path) as conn:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "supplier_email_drafts" in tables:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(quantity), 0.0) FROM supplier_email_drafts
                WHERE outlet_id = ? AND ingredient_id = ? AND status IN ('draft', 'approved', 'sent')
                """,
                (oid, iid),
            ).fetchone()
            po_qty += float(row[0] or 0.0)
        if "po_pipeline" in tables:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(quantity), 0.0) FROM po_pipeline
                WHERE outlet_id = ? AND ingredient_id = ? AND status IN ('draft', 'approved', 'sent', 'in_transit', 'pending')
                """,
                (oid, iid),
            ).fetchone()
            po_qty = max(po_qty, float(row[0] or 0.0))
        if "transfer_requests" in tables:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(COALESCE(approved_qty, requested_qty)), 0.0) FROM transfer_requests
                WHERE to_outlet_id = ? AND ingredient_id = ? AND status IN ('requested', 'approved', 'in_transit')
                """,
                (oid, iid),
            ).fetchone()
            tr_qty = float(row[0] or 0.0)
    return round(po_qty, 4), round(tr_qty, 4)


def compute_emergency_worth_it(
    *,
    requested_qty: float,
    gross_shortage_qty: float,
    on_order_po_qty: float,
    inbound_transfer_qty: float,
    unit_gross_margin_inr: float,
    transport_cost_inr: float,
    unit: str = "unit",
) -> dict[str, Any]:
    """Compute worth-it gate strictly on receiver's REAL uncovered shortage (never requested qty above shortage)."""
    req_q = max(0.0, float(requested_qty))
    gross_q = max(0.0, float(gross_shortage_qty))
    po_q = max(0.0, float(on_order_po_qty))
    tr_q = max(0.0, float(inbound_transfer_qty))
    real_shortage = round(max(0.0, gross_q - po_q - tr_q), 4)
    covered_qty = round(min(req_q, real_shortage), 4)
    margin_saved = round(covered_qty * float(unit_gross_margin_inr), 2)
    t_cost = round(float(transport_cost_inr), 2)
    net_benefit = round(margin_saved - t_cost, 2)
    passed = (real_shortage > 0.0) and (net_benefit >= 0.0)

    arithmetic = (
        f"covered = min({req_q:.2f} requested, max(0, {gross_q:.2f} gross shortage − {po_q:.2f} PO on order "
        f"− {tr_q:.2f} inbound transfer) = {real_shortage:.2f} {unit}) = {covered_qty:.2f} {unit}; "
        f"margin saved = {covered_qty:.2f} × ₹{unit_gross_margin_inr:.2f} = ₹{margin_saved:.2f}; "
        f"net = ₹{margin_saved:.2f} − ₹{t_cost:.2f} transport = ₹{net_benefit:+.2f} (synthetic assumption)"
    )
    return {
        "requested_qty": req_q,
        "gross_shortage_qty": gross_q,
        "on_order_po_qty": po_q,
        "inbound_transfer_qty": tr_q,
        "real_shortage_qty": real_shortage,
        "covered_shortage_qty": covered_qty,
        "unit_gross_margin_inr": round(float(unit_gross_margin_inr), 2),
        "margin_saved_inr": margin_saved,
        "transport_cost_inr": t_cost,
        "net_benefit_inr": net_benefit,
        "worth_it_passed": passed,
        "is_synthetic_assumption": True,
        "arithmetic": arithmetic,
    }


def rank_emergency_donors(
    *,
    ledger: StockLedger,
    to_outlet_id: str,
    ingredient_id: str,
    requested_qty: float,
    gross_shortage_qty: float | None = None,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    forecast_df: pd.DataFrame | None = None,
    routes_override: dict[tuple[str, str], TransferRoute] | None = None,
    policy_override: TransferPolicy | None = None,
) -> dict[str, Any]:
    """Rank eligible donor outlets by travel_minutes (if set) -> lead_time_days -> cost -> available batch stock."""
    to = str(to_outlet_id).strip().upper()
    iid = str(ingredient_id).strip().upper()
    req_q = max(0.0, float(requested_qty))
    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    policy = policy_override if policy_override is not None else load_transfer_policy()
    routes = routes_override if routes_override is not None else load_transfer_routes()
    ing_meta = load_ingredient_meta()
    if iid not in ing_meta:
        raise TransferValidationError(f"Unknown ingredient '{iid}'.")
    meta = ing_meta[iid]
    travel_map = _load_travel_map(ledger.sqlite_path)

    if forecast_df is None:
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        fc_df = read_csv_safe(fc_path) if fc_path.exists() else pd.DataFrame()
    else:
        fc_df = forecast_df
    demand_map = compute_daily_p50_demand_by_outlet(fc_df)

    # Real shortage: if caller omits gross_shortage_qty, compute from receiver's next-day P50 need minus usable stock
    po_on_order, tr_inbound = get_open_on_order_and_inbound(ledger.sqlite_path, to_outlet_id=to, ingredient_id=iid)
    if gross_shortage_qty is None:
        rx_series = demand_map.get((to, iid), [])
        rx_daily = (sum(q for _, q in rx_series) / max(1, len(rx_series))) if rx_series else 0.0
        rx_usable = 0.0
        if ledger.has_stock_data(to):
            for b in ledger.get_estimated_balances(to, as_of_date=today_d.isoformat()):
                if str(b["ingredient_id"]) == iid:
                    rx_usable = max(0.0, float(b["estimated_stock_qty"]))
                    break
        gross_short = round(max(0.0, rx_daily - rx_usable), 4)
    else:
        gross_short = round(max(0.0, float(gross_shortage_qty)), 4)

    unit_gm = compute_ingredient_unit_gross_margin(iid)
    ranked: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for frm in ALL_OUTLETS:
        if frm == to:
            continue
        route = routes.get((frm, to))
        if route is None:
            rejected.append({"from_outlet_id": frm, "reason": "No transfer route configured."})
            continue
        if meta["requires_cold_chain"] and not route.cold_chain_allowed:
            rejected.append({"from_outlet_id": frm, "reason": "Cold-chain required, not allowed on this route."})
            continue
        if not ledger.has_stock_data(frm):
            rejected.append({"from_outlet_id": frm, "reason": "No stock ledger data loaded."})
            continue

        arrival_d = today_d + timedelta(days=route.lead_time_days)
        min_exp = (arrival_d + timedelta(days=policy.expiry_buffer_days)).isoformat()
        bdf = ledger.get_batches_df(frm)
        elig_batches = []
        total_elig = 0.0
        for b in bdf.itertuples(index=False):
            if str(b.ingredient_id) != iid:
                continue
            rem = float(b.available_qty)
            exp_s = str(b.expiry_date)[:10]
            if rem <= 0 or exp_s < min_exp:
                continue
            elig_batches.append({
                "source_batch_id": int(b.batch_id),
                "batch_code": str(b.batch_label),
                "expiry_date": exp_s,
                "remaining_qty": round(rem, 4),
            })
            total_elig += rem

        if total_elig <= 0:
            rejected.append({"from_outlet_id": frm, "reason": f"No usable stock expiring >= {min_exp}."})
            continue

        donor_series = demand_map.get((frm, iid), [])
        donor_daily = (sum(q for _, q in donor_series) / max(1, len(donor_series))) if donor_series else 0.0
        donor_keep = donor_daily * policy.min_donor_cover_days
        surplus = max(0.0, total_elig - donor_keep)
        max_give = round(surplus * policy.max_transfer_share_of_surplus, 4)
        if max_give <= 0:
            rejected.append({
                "from_outlet_id": frm,
                "reason": f"No surplus above donor cover ({donor_keep:.2f} {meta['unit']} for {policy.min_donor_cover_days}d).",
            })
            continue

        send_qty = round(min(req_q, max_give), 4)
        t_cost = route.transport_cost(send_qty)
        tm = travel_map.get((frm, to))
        eta = format_route_eta(route.lead_time_days, tm)
        worth_it = compute_emergency_worth_it(
            requested_qty=send_qty,
            gross_shortage_qty=gross_short,
            on_order_po_qty=po_on_order,
            inbound_transfer_qty=tr_inbound,
            unit_gross_margin_inr=unit_gm,
            transport_cost_inr=t_cost,
            unit=meta["unit"],
        )

        elig_batches.sort(key=lambda x: (x["expiry_date"], x["source_batch_id"]))
        ranked.append({
            "from_outlet_id": frm,
            "to_outlet_id": to,
            "ingredient_id": iid,
            "ingredient_name": meta["ingredient_name"],
            "unit": meta["unit"],
            "requires_cold_chain": meta["requires_cold_chain"],
            "available_qty": round(total_elig, 4),
            "donor_keep_qty": round(donor_keep, 4),
            "max_transferable_qty": max_give,
            "suggested_qty": send_qty,
            "lead_time_days": route.lead_time_days,
            "distance_km": route.distance_km,
            "transport_cost_inr": t_cost,
            **eta,
            "worth_it": worth_it,
            "batches": elig_batches,
            "sort_key": (0 if tm else 1, float(tm) if tm else float(route.lead_time_days * 1440), t_cost, -max_give),
        })

    ranked.sort(key=lambda r: r["sort_key"])
    for idx, r in enumerate(ranked, 1):
        r["rank"] = idx
        r.pop("sort_key", None)

    return {
        "to_outlet_id": to,
        "ingredient_id": iid,
        "ingredient_name": meta["ingredient_name"],
        "unit": meta["unit"],
        "requested_qty": req_q,
        "gross_shortage_qty": gross_short,
        "on_order_po_qty": po_on_order,
        "inbound_transfer_qty": tr_inbound,
        "real_shortage_qty": round(max(0.0, gross_short - po_on_order - tr_inbound), 4),
        "can_donate": len(ranked) > 0,
        "message": (
            f"Found {len(ranked)} eligible donor outlet(s)."
            if ranked
            else "No eligible donor outlet can supply this ingredient right now."
        ),
        "ranked_donors": ranked,
        "rejected_donors": rejected,
        "assumptions_note": (
            "Transport costs & lead_time_days are synthetic assumptions from transfer_costs.csv. "
            "Margin saved is a synthetic assumption using recipes.csv & ingredients.csv."
        ),
    }


def create_emergency_request(
    *,
    transfer_store: TransferStore,
    to_outlet_id: str,
    ingredient_id: str,
    requested_qty: float,
    actor: str,
    actor_role: str,
    actor_outlets: list[str],
    from_outlet_id: str | None = None,
    gross_shortage_qty: float | None = None,
    timeout_minutes: int = DEFAULT_URGENT_TIMEOUT_MINUTES,
    override_reason: str = "",
    reason: str = "",
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create an urgent transfer request with ranked donors, worth-it gate, and response countdown."""
    ensure_emergency_schema(transfer_store.sqlite_path)
    to = str(to_outlet_id).strip().upper()
    iid = str(ingredient_id).strip().upper()
    timeout_m = max(1, min(240, int(timeout_minutes)))
    from src.orders import sales_progress
    now_dt = _now_utc_dt(now_utc)
    today_d = today if today is not None else sales_progress.today_local_date()

    # Role + outlet check (NEVER hardcoded to OUT01!)
    if actor_role == "owner":
        pass
    elif actor_role == "manager" and to in [o.upper() for o in actor_outlets]:
        pass
    else:
        raise PermissionError("Only the owner or the receiving outlet's manager may submit an emergency request.")

    ranking = rank_emergency_donors(
        ledger=transfer_store.ledger,
        to_outlet_id=to,
        ingredient_id=iid,
        requested_qty=requested_qty,
        gross_shortage_qty=gross_shortage_qty,
        mode=mode,
        today=today_d,
        routes_override=transfer_store.routes_override,
        policy_override=transfer_store.policy_override,
    )
    if not ranking["can_donate"]:
        raise TransferConflictError(ranking["message"])

    if from_outlet_id:
        frm = str(from_outlet_id).strip().upper()
        chosen = next((r for r in ranking["ranked_donors"] if r["from_outlet_id"] == frm), None)
        if chosen is None:
            raise TransferValidationError(f"Outlet {frm} is not an eligible donor for {iid} to {to}.")
    else:
        chosen = ranking["ranked_donors"][0]
        frm = chosen["from_outlet_id"]

    send_qty = round(min(float(requested_qty), float(chosen["max_transferable_qty"])), 4)
    worth_it = compute_emergency_worth_it(
        requested_qty=send_qty,
        gross_shortage_qty=float(ranking["gross_shortage_qty"]),
        on_order_po_qty=float(ranking["on_order_po_qty"]),
        inbound_transfer_qty=float(ranking["inbound_transfer_qty"]),
        unit_gross_margin_inr=float(chosen["worth_it"]["unit_gross_margin_inr"]),
        transport_cost_inr=float(chosen["transport_cost_inr"]),
        unit=str(chosen["unit"]),
    )

    clean_ovr = str(override_reason or "").strip()[:300]
    if not worth_it["worth_it_passed"]:
        if not clean_ovr:
            raise TransferValidationError(
                f"Worth-it gate failed ({worth_it['arithmetic']}). "
                "Provide override_reason (owner or receiving outlet manager only) to proceed."
            )
        # Double-check override authority strictly by role + receiving outlet
        if not (actor_role == "owner" or (actor_role == "manager" and to in [o.upper() for o in actor_outlets])):
            raise PermissionError("Only the owner or the receiving outlet's manager may override the worth-it gate.")

    rec = transfer_store.create_request(
        from_outlet_id=frm,
        to_outlet_id=to,
        ingredient_id=iid,
        requested_qty=send_qty,
        actor=actor,
        actor_role=actor_role,
        source_type="manual",
        reason=(reason.strip() or f"EMERGENCY request ({chosen['eta_label']})")[:300],
        today=today_d,
    )
    tid = rec["transfer_id"]
    deadline_iso = (now_dt + timedelta(minutes=timeout_m)).isoformat()
    ranked_ids = [r["from_outlet_id"] for r in ranking["ranked_donors"]]

    with sqlite3.connect(transfer_store.sqlite_path) as conn:
        conn.execute(
            """
            UPDATE transfer_requests
            SET is_urgent = 1,
                urgency = 'emergency',
                response_timeout_minutes = ?,
                response_deadline_utc = ?,
                escalation_count = 0,
                ranked_donors_json = ?,
                worth_it_passed = ?,
                worth_it_override_reason = ?,
                worth_it_override_by = ?,
                real_shortage_qty = ?,
                margin_saved_inr = ?,
                net_benefit_inr = ?,
                eta_label = ?
            WHERE transfer_id = ?
            """,
            (
                timeout_m,
                deadline_iso,
                json.dumps(ranked_ids),
                1 if worth_it["worth_it_passed"] else 0,
                clean_ovr,
                actor if clean_ovr and not worth_it["worth_it_passed"] else None,
                worth_it["real_shortage_qty"],
                worth_it["margin_saved_inr"],
                worth_it["net_benefit_inr"],
                chosen["eta_label"],
                tid,
            ),
        )
        if not worth_it["worth_it_passed"] and clean_ovr:
            conn.execute(
                """
                INSERT INTO emergency_worth_it_overrides (
                    transfer_id, to_outlet_id, ingredient_id, shortage_qty,
                    margin_saved_inr, transport_cost_inr, net_benefit_inr,
                    override_reason, overridden_by, overridden_role, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid, to, iid, worth_it["real_shortage_qty"],
                    worth_it["margin_saved_inr"], worth_it["transport_cost_inr"], worth_it["net_benefit_inr"],
                    clean_ovr, actor, actor_role, now_dt.isoformat(),
                ),
            )
            conn.execute(
                """
                INSERT INTO transfer_audit_log (transfer_id, from_status, to_status, actor, actor_role, qty, note, timestamp_utc)
                VALUES (?, 'requested', 'requested', ?, ?, ?, ?, ?)
                """,
                (
                    tid, actor, actor_role, send_qty,
                    f"WORTH_IT_OVERRIDE: {clean_ovr} | net=₹{worth_it['net_benefit_inr']:+.2f}",
                    now_dt.isoformat(),
                ),
            )
        conn.commit()

    enriched = enrich_transfer_record(transfer_store.get_transfer(tid), transfer_store.sqlite_path, now_utc=now_dt)
    enriched["worth_it_detail"] = worth_it
    enriched["eta_note"] = chosen["eta_note"]
    return enriched


def check_and_escalate_overdue_urgent_requests(
    transfer_store: TransferStore,
    *,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Escalate overdue urgent 'requested' transfers to the next ranked donor and notify the owner."""
    ensure_emergency_schema(transfer_store.sqlite_path)
    now_dt = _now_utc_dt(now_utc)
    now_iso = now_dt.isoformat()
    escalations_created: list[dict[str, Any]] = []

    with sqlite3.connect(transfer_store.sqlite_path, timeout=10.0) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT * FROM transfer_requests
            WHERE is_urgent = 1 AND status = 'requested' AND response_deadline_utc IS NOT NULL
            """
        ).fetchall()
        for r in rows:
            try:
                dl = datetime.fromisoformat(str(r["response_deadline_utc"]).replace("Z", "+00:00"))
                if dl.tzinfo is None:
                    dl = dl.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if now_dt < dl:
                continue

            tid = str(r["transfer_id"])
            cur_donor = str(r["from_outlet_id"])
            timeout_m = int(r["response_timeout_minutes"] or DEFAULT_URGENT_TIMEOUT_MINUTES)
            esc_count = int(r["escalation_count"] or 0) + 1
            try:
                ranked = json.loads(str(r["ranked_donors_json"] or "[]"))
            except Exception:
                ranked = []

            past_donors = {cur_donor}
            for e in conn.execute("SELECT from_donor_id, next_donor_id FROM emergency_escalations WHERE transfer_id = ?", (tid,)).fetchall():
                past_donors.add(str(e["from_donor_id"]))
                if e["next_donor_id"]:
                    past_donors.add(str(e["next_donor_id"]))

            next_donor = next((d for d in ranked if d not in past_donors), None)
            reason = (
                f"No donor response from {cur_donor} within {timeout_m} min — escalated to next ranked donor {next_donor} and notified owner."
                if next_donor
                else f"No donor response from {cur_donor} within {timeout_m} min — no more ranked donors left; owner notified."
            )
            new_dl = (now_dt + timedelta(minutes=timeout_m)).isoformat()

            conn.execute(
                """
                INSERT INTO emergency_escalations (
                    transfer_id, step_num, from_donor_id, next_donor_id,
                    notified_owner, timeout_minutes, reason, created_at_utc
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (tid, esc_count, cur_donor, next_donor, timeout_m, reason, now_iso),
            )
            if next_donor:
                # Re-allocate tentative transfer_batches FEFO from next_donor so dispatch deducts the RIGHT donor's stock!
                routes = transfer_store._routes()
                policy = transfer_store._policy()
                route = routes.get((next_donor, str(r["to_outlet_id"])))
                lead_days = route.lead_time_days if route is not None else int(r["lead_time_days"] or 0)
                est_cost = route.transport_cost(float(r["requested_qty"])) if route is not None else float(r["est_transport_cost_inr"] or 0.0)
                from src.orders import sales_progress as _sp_esc
                esc_today = _sp_esc.today_local_date(now_utc=now_utc) if now_utc is not None else _sp_esc.today_local_date()
                arrival_d = esc_today + timedelta(days=lead_days)
                min_exp = (arrival_d + timedelta(days=policy.expiry_buffer_days)).isoformat()
                try:
                    new_allocs = transfer_store._allocate_donor_batches_conn(
                        conn,
                        from_outlet_id=next_donor,
                        ingredient_id=str(r["ingredient_id"]),
                        qty_needed=float(r["requested_qty"]),
                        min_expiry_date=min_exp,
                    )
                    conn.execute("DELETE FROM transfer_batches WHERE transfer_id = ?", (tid,))
                    for a in new_allocs:
                        conn.execute(
                            """
                            INSERT INTO transfer_batches (transfer_id, source_batch_id, batch_code, expiry_date, allocated_qty)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (tid, a["source_batch_id"], a["batch_code"], a["expiry_date"], a["allocated_qty"]),
                        )
                    tm_row = conn.execute(
                        "SELECT travel_minutes FROM route_travel_times WHERE from_outlet_id = ? AND to_outlet_id = ?",
                        (next_donor, str(r["to_outlet_id"])),
                    ).fetchone()
                    tm_val = float(tm_row[0]) if tm_row and tm_row[0] is not None else None
                    new_eta = format_route_eta(lead_days, tm_val)["eta_label"]
                    conn.execute(
                        """
                        UPDATE transfer_requests
                        SET from_outlet_id = ?, escalation_count = ?, response_deadline_utc = ?,
                            lead_time_days = ?, expected_arrival_date = ?, est_transport_cost_inr = ?,
                            eta_label = ?, updated_at_utc = ?
                        WHERE transfer_id = ?
                        """,
                        (next_donor, esc_count, new_dl, lead_days, arrival_d.isoformat(), est_cost, new_eta, now_iso, tid),
                    )
                except TransferConflictError:
                    # Next donor lacks eligible stock -> keep owner notified without leaving broken batch allocations
                    reason = (
                        f"No donor response from {cur_donor} within {timeout_m} min; "
                        f"next donor {next_donor} lacked eligible stock — owner notified."
                    )
                    conn.execute(
                        "UPDATE emergency_escalations SET next_donor_id = NULL, reason = ? WHERE transfer_id = ? AND step_num = ?",
                        (reason, tid, esc_count),
                    )
                    conn.execute(
                        "UPDATE transfer_requests SET escalation_count = ?, response_deadline_utc = ?, updated_at_utc = ? WHERE transfer_id = ?",
                        (esc_count, new_dl, now_iso, tid),
                    )
                    next_donor = None
            else:
                conn.execute(
                    "UPDATE transfer_requests SET escalation_count = ?, response_deadline_utc = ?, updated_at_utc = ? WHERE transfer_id = ?",
                    (esc_count, new_dl, now_iso, tid),
                )
            conn.execute(
                """
                INSERT INTO transfer_audit_log (transfer_id, from_status, to_status, actor, actor_role, qty, note, timestamp_utc)
                VALUES (?, 'requested', 'requested', 'system_escalation', 'system', ?, ?, ?)
                """,
                (tid, float(r["requested_qty"]), f"ESCALATED #{esc_count}: {reason}", now_iso),
            )
            escalations_created.append({
                "transfer_id": tid,
                "step_num": esc_count,
                "from_donor_id": cur_donor,
                "next_donor_id": next_donor,
                "notified_owner": True,
                "reason": reason,
                "new_deadline_utc": new_dl,
            })
        conn.commit()
    return escalations_created


def enrich_transfer_record(
    rec: dict[str, Any],
    sqlite_path: Path,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Read-only enrichment: countdown seconds, overdue flag, escalation history, and honest ETA note.

    NEVER writes to SQLite (no DDL, no inserts, no updates).
    """
    now_dt = _now_utc_dt(now_utc)
    out = dict(rec)
    is_urgent = bool(int(out.get("is_urgent") or 0))
    out["is_urgent"] = is_urgent
    if not out.get("eta_label"):
        eta = format_route_eta(int(out.get("lead_time_days") or 0), None)
        out["eta_label"] = eta["eta_label"]
        out["eta_note"] = eta["eta_note"]
    else:
        out["eta_note"] = (
            "Based on manager-entered travel_minutes."
            if "min" in str(out["eta_label"])
            else "travel_minutes not set — showing whole-day lead time from transfer_costs.csv (no hour ETA invented)."
        )

    dl_raw = out.get("response_deadline_utc")
    if is_urgent and dl_raw and out.get("status") == "requested":
        try:
            dl = datetime.fromisoformat(str(dl_raw).replace("Z", "+00:00"))
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=timezone.utc)
            rem = int((dl - now_dt).total_seconds())
            out["seconds_remaining"] = max(0, rem)
            out["is_overdue"] = rem <= 0
        except ValueError:
            out["seconds_remaining"] = None
            out["is_overdue"] = False
    else:
        out["seconds_remaining"] = None
        out["is_overdue"] = False

    with sqlite3.connect(f"file:{sqlite_path.as_posix()}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_escalations'"
        ).fetchone()
        esc = (
            conn.execute(
                "SELECT * FROM emergency_escalations WHERE transfer_id = ? ORDER BY step_num ASC",
                (str(out["transfer_id"]),),
            ).fetchall()
            if has_tbl
            else []
        )
    out["escalations"] = [dict(e) for e in esc]
    return out


def was_reassigned_away_from(sqlite_path: Path, transfer_id: str, outlets: list[str]) -> bool:
    """Return True if a transfer was previously assigned to any of ``outlets`` and escalated away."""
    up = {str(o).strip().upper() for o in outlets}
    if not up:
        return False
    with sqlite3.connect(f"file:{sqlite_path.as_posix()}?mode=ro", uri=True) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_escalations'"
        ).fetchone()
        if not has_tbl:
            return False
        rows = conn.execute(
            "SELECT from_donor_id FROM emergency_escalations WHERE transfer_id = ?",
            (str(transfer_id),),
        ).fetchall()
    return any(str(r[0]).strip().upper() in up for r in rows)


def count_emergency_worth_it_overrides(sqlite_path: Path) -> int:
    """Read-only count of worth-it gate overrides (never executes DDL or writes)."""
    if not sqlite_path.exists():
        return 0
    with sqlite3.connect(f"file:{sqlite_path.as_posix()}?mode=ro", uri=True) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_worth_it_overrides'"
        ).fetchone()
        if not has_tbl:
            return 0
        row = conn.execute("SELECT COUNT(*) FROM emergency_worth_it_overrides").fetchone()
    return int(row[0] or 0) if row else 0
