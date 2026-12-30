"""Batch-level inter-outlet transfer suggestions obeying existing policy & expiry checks.

RULES:
- Donor protection: keeps ``min_donor_cover_days_after_transfer`` (2.5d) and transfers
  at most ``max_transfer_share_of_surplus`` (60%) of surplus.
- Batch-level expiry: original ``expiry_date`` travels with the batch. Rejects any batch
  with remaining shelf life < ``expiry_buffer_days`` (2d) after arrival, AND rejects any
  quantity exceeding the receiver's P50 forecast demand between ``arrival_date`` and ``expiry_date``.
- Cold-chain rule: ``chilled`` / ``frozen`` items require ``cold_chain_allowed == 1``.
- Duplicate prevention: NEVER suggests a transfer for ``(to_outlet_id, ingredient_id)``
  that already has an open (``requested``/``approved``/``in_transit``) transfer.
- Transport cost & lead time are explicitly labelled as **synthetic assumptions**.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal

import pandas as pd

from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.io_utils import read_csv_safe
from src.ledger.shortage_risk import compute_shortage_risk_and_actions
from src.ledger.stock_ledger import StockLedger
from src.transfers.policy import (
    TransferPolicy,
    TransferRoute,
    compute_daily_p50_demand_by_outlet,
    load_ingredient_meta,
    load_transfer_policy,
    load_transfer_routes,
)

ALL_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")


def _receiver_demand_window(
    demand_map: dict[tuple[str, str], list[tuple[str, float]]],
    outlet_id: str,
    ingredient_id: str,
    arrival_d: date,
    expiry_d: date,
) -> float:
    """Sum receiver's P50 daily need across [arrival_d .. expiry_d] inclusive."""
    if expiry_d < arrival_d:
        return 0.0
    series = demand_map.get((outlet_id, ingredient_id), [])
    if not series:
        return 0.0
    avg_daily = sum(q for _, q in series) / max(1, len(series))
    by_date = dict(series)
    total = 0.0
    d = arrival_d
    while d <= expiry_d:
        total += by_date.get(d.isoformat(), avg_daily)
        d += timedelta(days=1)
    return round(total, 4)


def _avg_daily(
    demand_map: dict[tuple[str, str], list[tuple[str, float]]],
    outlet_id: str,
    ingredient_id: str,
) -> float:
    series = demand_map.get((outlet_id, ingredient_id), [])
    if not series:
        return 0.0
    return sum(q for _, q in series) / max(1, len(series))


def generate_transfer_suggestions(
    *,
    ledger: StockLedger,
    approvals_db_path=None,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    forecast_df: pd.DataFrame | None = None,
    active_transfer_pairs: set[tuple[str, str]] | None = None,
    routes_override: dict[tuple[str, str], TransferRoute] | None = None,
    policy_override: TransferPolicy | None = None,
    filter_outlet_id: str | None = None,
) -> dict[str, Any]:
    """Compute batch-level transfer suggestions, rejected candidates, and skipped duplicates."""
    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    today_s = today_d.isoformat()

    if forecast_df is None:
        from src.perf_cache import read_csv_cached
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        fc_df = read_csv_cached(fc_path) if fc_path.exists() else pd.DataFrame()
    else:
        fc_df = forecast_df

    policy = policy_override if policy_override is not None else load_transfer_policy()
    routes = routes_override if routes_override is not None else load_transfer_routes()
    ing_meta = load_ingredient_meta()
    demand_map = compute_daily_p50_demand_by_outlet(fc_df)
    open_pairs = set(active_transfer_pairs or set())

    # Cache has_stock_data once per outlet instead of hitting SQLite inside nested loops (483x -> 5x).
    has_stock_map: dict[str, bool] = {oid: ledger.has_stock_data(oid) for oid in ALL_OUTLETS}

    # Gather usable stock & shortages per outlet
    usable_by_oi: dict[tuple[str, str], float] = {}
    batches_by_oi: dict[tuple[str, str], list[dict[str, Any]]] = {}
    shortages: list[dict[str, Any]] = []
    near_expiry_donors: list[tuple[str, str, dict[str, Any]]] = []

    for oid in ALL_OUTLETS:
        if not has_stock_map.get(oid, False):
            continue
        bdf = ledger.get_batches_df(oid)
        for b in bdf.itertuples(index=False):
            rem = float(b.available_qty)
            if rem <= 0:
                continue
            exp_s = str(b.expiry_date)[:10]
            try:
                d_left = (date.fromisoformat(exp_s) - today_d).days
            except ValueError:
                continue
            if d_left < 0:
                continue
            iid = str(b.ingredient_id)
            rec = {
                "source_batch_id": int(b.batch_id),
                "batch_code": str(b.batch_label),
                "expiry_date": exp_s,
                "days_left": d_left,
                "remaining_qty": round(rem, 4),
            }
            batches_by_oi.setdefault((oid, iid), []).append(rec)
            usable_by_oi[(oid, iid)] = round(usable_by_oi.get((oid, iid), 0.0) + rem, 4)
            if 0 <= d_left <= 3:
                near_expiry_donors.append((oid, iid, rec))

        act = compute_shortage_risk_and_actions(
            outlet_id=oid,
            ledger=ledger,
            mode=mode,
            today=today_d,
            forecast_df=fc_df if not fc_df.empty else None,
            approvals_db_path=approvals_db_path,
        )
        for r in act.get("actions_to_order", []):
            iid = str(r["ingredient_id"])
            need_q = round(max(0.0, float(r["reorder_point_s"]) - float(r["inventory_position_qty"])), 2)
            if need_q > 0:
                shortages.append({
                    "outlet_id": oid,
                    "ingredient_id": iid,
                    "need_qty": need_q,
                    "risk_class": str(r.get("risk_class", "high")),
                    "days_of_cover": float(r.get("days_of_cover", 0.0)),
                })

    suggestions: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    skipped_open: list[dict[str, Any]] = []
    suggested_pairs: set[tuple[str, str]] = set()

    def _try_pair(
        *,
        from_oid: str,
        to_oid: str,
        iid: str,
        target_qty: float,
        trigger_type: str,
    ) -> dict[str, Any] | None:
        meta = ing_meta[iid]
        route = routes.get((from_oid, to_oid))
        if route is None:
            return None
        if meta["requires_cold_chain"] and not route.cold_chain_allowed:
            rejected.append({
                "from_outlet_id": from_oid,
                "to_outlet_id": to_oid,
                "ingredient_id": iid,
                "ingredient_name": meta["ingredient_name"],
                "trigger_type": trigger_type,
                "reason": f"Cold-chain blocked: {meta['ingredient_name']} ({meta['storage_category']}) requires cold chain on {from_oid} → {to_oid}.",
            })
            return None

        d_daily = _avg_daily(demand_map, from_oid, iid)
        d_usable = usable_by_oi.get((from_oid, iid), 0.0)
        d_min_keep = round(d_daily * policy.min_donor_cover_days, 3)
        d_surplus = round(max(0.0, d_usable - d_min_keep), 3)
        d_max_give = round(d_surplus * policy.max_transfer_share_of_surplus, 3)
        if d_max_give <= 0.1:
            return None

        arrival_d = today_d + timedelta(days=route.lead_time_days)
        min_exp_d = arrival_d + timedelta(days=policy.expiry_buffer_days)
        cap_qty = round(min(target_qty, d_max_give), 2)

        chosen_batches: list[dict[str, Any]] = []
        rem_need = cap_qty
        # Receiver's forecast demand used as hard ceiling before batch expiry
        for b in sorted(batches_by_oi.get((from_oid, iid), []), key=lambda x: (x["expiry_date"], x["source_batch_id"])):
            if rem_need <= 0.05:
                break
            exp_d = date.fromisoformat(b["expiry_date"])
            if exp_d < min_exp_d:
                rejected.append({
                    "from_outlet_id": from_oid,
                    "to_outlet_id": to_oid,
                    "ingredient_id": iid,
                    "ingredient_name": meta["ingredient_name"],
                    "batch_code": b["batch_code"],
                    "expiry_date": b["expiry_date"],
                    "trigger_type": trigger_type,
                    "reason": f"Batch expires {b['expiry_date']}, below {policy.expiry_buffer_days}d buffer after arrival ({arrival_d.isoformat()}).",
                })
                continue
            recv_can_use = _receiver_demand_window(demand_map, to_oid, iid, arrival_d, exp_d)
            already_alloc = sum(x["qty"] for x in chosen_batches)
            usable_room = round(max(0.0, recv_can_use - already_alloc), 2)
            if usable_room <= 0.05:
                rejected.append({
                    "from_outlet_id": from_oid,
                    "to_outlet_id": to_oid,
                    "ingredient_id": iid,
                    "ingredient_name": meta["ingredient_name"],
                    "batch_code": b["batch_code"],
                    "expiry_date": b["expiry_date"],
                    "trigger_type": trigger_type,
                    "reason": f"Would expire before receiver {to_oid} can use it (P50 need {arrival_d.isoformat()}..{b['expiry_date']} = {recv_can_use:.2f} {meta['unit']}).",
                })
                continue
            take = round(min(b["remaining_qty"], rem_need, usable_room), 2)
            if take > 0:
                chosen_batches.append({
                    "source_batch_id": b["source_batch_id"],
                    "batch_code": b["batch_code"],
                    "expiry_date": b["expiry_date"],
                    "days_left": b["days_left"],
                    "qty": take,
                    "receiver_need_before_expiry": recv_can_use,
                })
                rem_need = round(rem_need - take, 2)

        total_qty = round(sum(x["qty"] for x in chosen_batches), 2)
        if total_qty <= 0.1:
            return None

        t_cost = route.transport_cost(total_qty)
        stock_val = round(total_qty * meta["unit_cost_inr"], 2)
        arithmetic = (
            f"Donor {from_oid}: {d_usable:.2f} {meta['unit']} usable − ({d_daily:.2f}/d × {policy.min_donor_cover_days}d = {d_min_keep:.2f}) "
            f"= {d_surplus:.2f} surplus × {int(policy.max_transfer_share_of_surplus * 100)}% = {d_max_give:.2f} max transferable. "
            f"Suggested {total_qty:.2f} {meta['unit']} (value ₹{stock_val:,.2f}). "
            f"Synthetic transport cost: ₹{route.fixed_cost:.0f} fixed + ({total_qty:.2f} × ₹{route.cost_per_unit:.2f}) = ₹{t_cost:,.2f}; "
            f"lead time {route.lead_time_days}d (ETA {arrival_d.isoformat()})."
        )
        return {
            "suggestion_id": f"SUG-{trigger_type[:3].upper()}-{from_oid}-{to_oid}-{iid}",
            "trigger_type": trigger_type,
            "from_outlet_id": from_oid,
            "to_outlet_id": to_oid,
            "ingredient_id": iid,
            "ingredient_name": meta["ingredient_name"],
            "unit": meta["unit"],
            "storage_category": meta["storage_category"],
            "requires_cold_chain": meta["requires_cold_chain"],
            "suggested_qty": total_qty,
            "batches": chosen_batches,
            "donor_usable_qty": d_usable,
            "donor_daily_need": round(d_daily, 3),
            "donor_min_keep_qty": d_min_keep,
            "donor_surplus_qty": d_surplus,
            "donor_max_transferable_qty": d_max_give,
            "est_stock_value_inr": stock_val,
            "est_transport_cost_inr": t_cost,
            "transport_fixed_cost_inr": route.fixed_cost,
            "transport_cost_per_unit_inr": route.cost_per_unit,
            "distance_km": route.distance_km,
            "lead_time_days": route.lead_time_days,
            "expected_arrival_date": arrival_d.isoformat(),
            "arithmetic": arithmetic,
            "is_synthetic_assumption": True,
        }

    # 1. Shortage-driven suggestions (highest need first)
    for sh in sorted(shortages, key=lambda x: (-x["need_qty"], x["outlet_id"])):
        to_oid = sh["outlet_id"]
        iid = sh["ingredient_id"]
        if (to_oid, iid) in open_pairs:
            skipped_open.append({
                "to_outlet_id": to_oid,
                "ingredient_id": iid,
                "ingredient_name": ing_meta[iid]["ingredient_name"],
                "reason": "Skipped: an open or in-transit transfer already exists for this outlet and ingredient.",
            })
            continue
        if (to_oid, iid) in suggested_pairs:
            continue
        candidates = []
        for from_oid in ALL_OUTLETS:
            if from_oid == to_oid or not has_stock_map.get(from_oid, False):
                continue
            cand = _try_pair(from_oid=from_oid, to_oid=to_oid, iid=iid, target_qty=sh["need_qty"], trigger_type="shortage")
            if cand is not None:
                candidates.append(cand)
        if candidates:
            # Prefer highest qty transferred, then lowest transport cost
            candidates.sort(key=lambda c: (-c["suggested_qty"], c["est_transport_cost_inr"]))
            best = candidates[0]
            suggestions.append(best)
            suggested_pairs.add((to_oid, iid))

    # 2. Near-expiry donor rescue suggestions
    for from_oid, iid, b in sorted(near_expiry_donors, key=lambda x: (x[2]["days_left"], -x[2]["remaining_qty"])):
        meta = ing_meta[iid]
        for to_oid in ALL_OUTLETS:
            if to_oid == from_oid or not has_stock_map.get(to_oid, False):
                continue
            if (to_oid, iid) in open_pairs or (to_oid, iid) in suggested_pairs:
                continue
            # Only offer to receivers with lower cover than donor (< 7d)
            r_daily = _avg_daily(demand_map, to_oid, iid)
            r_cover = (usable_by_oi.get((to_oid, iid), 0.0) / r_daily) if r_daily > 0 else 999.0
            if r_cover >= 7.0:
                continue
            cand = _try_pair(from_oid=from_oid, to_oid=to_oid, iid=iid, target_qty=b["remaining_qty"], trigger_type="near_expiry")
            if cand is not None:
                suggestions.append(cand)
                suggested_pairs.add((to_oid, iid))
                break

    if filter_outlet_id:
        fo = filter_outlet_id.strip().upper()
        suggestions = [s for s in suggestions if s["from_outlet_id"] == fo or s["to_outlet_id"] == fo]
        rejected = [r for r in rejected if r["from_outlet_id"] == fo or r["to_outlet_id"] == fo]
        skipped_open = [s for s in skipped_open if s["to_outlet_id"] == fo]

    return {
        "as_of_date": today_s,
        "policy": {
            "min_donor_cover_days_after_transfer": policy.min_donor_cover_days,
            "max_transfer_share_of_surplus": policy.max_transfer_share_of_surplus,
            "expiry_buffer_days": policy.expiry_buffer_days,
            "transfer_approval_threshold_inr": policy.transfer_approval_threshold_inr,
        },
        "assumptions_note": "Transport cost (₹250 fixed + per-unit) and lead time (0–1 days) are SYNTHETIC ASSUMPTIONS from transfer_costs.csv.",
        "suggestions": suggestions,
        "rejected_candidates": rejected[:25],
        "skipped_open_transfers": skipped_open,
    }
