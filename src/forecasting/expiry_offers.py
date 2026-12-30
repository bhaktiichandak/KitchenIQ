"""Expiry Offers engine for Cafe Home (FEFO allocation, 15% policy discount, exact net benefit).

STRICT ECONOMIC & GOVERNANCE RULES:
- Reads ONLY uploaded current stock (``data/extended/uploaded/uploaded_stock.csv``),
  active live forecast (``today + 7 days``), ``recipes.csv``, ``ingredients.csv``,
  and ``policy_parameters.csv``. NEVER uses Dec 2025 stock or eval-only tables.
- Expired batches (``expiry_date < today``) are NEVER offered or used as partner stock.
- Demand is allocated **first-expiry-first (FEFO)** across unexpired batches so demand
  is never counted twice.
- Discount is fixed at **15.0%** (``PROMO_DEFAULT_DISCOUNT_PCT``, <= ``max_promo_discount_pct = 25%``),
  matching the **+30% assumed uplift** (``PROMO_SIMULATED_UPLIFT_FRACTION``).
- ``extra_plates = min(leftover_qty / qty_per_serving, 0.30 * normal_demand_before_expiry)``.
- Partner ingredients must cover **normal forecast demand + extra plates**.
- ``net_benefit_inr = extra_plates * (discounted_price - other_ing_cost) - normal_plates * discount_amt - setup_cost``.
  (Does NOT double-count the sunk expiring ingredient's cost as saved!)
- Shows ``action_type = 'offer'`` ONLY when ``net_benefit_inr > 0`` and all constraints pass;
  otherwise ``'use_first'`` or ``'review'``.
- Simulated manager approval/rejection writes to SQLite audit log; nothing is published automatically.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR, UPLOADED_STOCK_CSV
from src.io_utils import read_csv_safe
from src.optimization import opt_config as oc

EXPIRY_WINDOW_DAYS = 3
FIXED_OFFER_DISCOUNT_PCT = float(oc.PROMO_DEFAULT_DISCOUNT_PCT)  # 15.0%
ASSUMED_UPLIFT_FRACTION = float(oc.PROMO_SIMULATED_UPLIFT_FRACTION)  # 0.30
SETUP_COST_INR = float(oc.PROMO_MARKETING_COST_PER_EVENT_INR)  # 250.0
ALLOWED_CUSTOMER_LABELS: tuple[str, ...] = (
    "Today's Special",
    "Limited Time",
    "Reduce Food Waste",
)
DEFAULT_CUSTOMER_LABEL = "Today's Special"

EXPIRY_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS expiry_offer_decisions (
        offer_id TEXT PRIMARY KEY,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('approved', 'rejected')),
        actor TEXT NOT NULL,
        reason TEXT NOT NULL,
        timestamp_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS expiry_offer_labels (
        offer_id TEXT PRIMARY KEY,
        label TEXT NOT NULL CHECK (label IN ("Today's Special", "Limited Time", "Reduce Food Waste")),
        updated_by TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    );
    """,
)


class OfferDecisionConflictError(ValueError):
    """Raised on double approve/reject of an expiry offer."""


def _init_offer_db(sqlite_path: Path) -> None:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(sqlite_path) as conn:
        for stmt in EXPIRY_DDL:
            conn.execute(stmt)
        conn.commit()


def _get_offer_decisions(sqlite_path: Path) -> dict[str, dict[str, Any]]:
    _init_offer_db(sqlite_path)
    with sqlite3.connect(sqlite_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM expiry_offer_decisions").fetchall()
    return {str(r["offer_id"]): dict(r) for r in rows}


def _get_offer_labels(sqlite_path: Path) -> dict[str, str]:
    _init_offer_db(sqlite_path)
    with sqlite3.connect(sqlite_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT offer_id, label FROM expiry_offer_labels").fetchall()
    return {str(r["offer_id"]): str(r["label"]) for r in rows}


def set_offer_customer_label(
    *,
    offer_id: str,
    label: str,
    actor: str,
    sqlite_path: Path,
) -> dict[str, Any]:
    if label not in ALLOWED_CUSTOMER_LABELS:
        raise ValueError(
            f"Invalid customer label '{label}'. Allowed: {', '.join(ALLOWED_CUSTOMER_LABELS)}."
        )
    clean_actor = (actor or "").strip() or "manager"
    _init_offer_db(sqlite_path)
    ts = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            """
            INSERT INTO expiry_offer_labels (offer_id, label, updated_by, updated_at_utc)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(offer_id) DO UPDATE SET
                label = excluded.label,
                updated_by = excluded.updated_by,
                updated_at_utc = excluded.updated_at_utc
            """,
            (offer_id, label, clean_actor, ts),
        )
        conn.commit()
    return {
        "offer_id": offer_id,
        "customer_label": label,
        "updated_by": clean_actor,
        "updated_at_utc": ts,
    }


def record_offer_decision(
    *,
    offer_id: str,
    outlet_id: str,
    ingredient_id: str,
    decision: Literal["approved", "rejected"],
    actor: str,
    reason: str,
    sqlite_path: Path,
) -> dict[str, Any]:
    if not actor or not actor.strip():
        raise ValueError("actor (manager name) is required.")
    if not reason or not reason.strip():
        raise ValueError("reason is required.")
    _init_offer_db(sqlite_path)
    existing = _get_offer_decisions(sqlite_path).get(offer_id)
    if existing is not None:
        raise OfferDecisionConflictError(
            f"Offer {offer_id} was already '{existing['status']}' by {existing['actor']}."
        )
    ts = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            """
            INSERT INTO expiry_offer_decisions (offer_id, outlet_id, ingredient_id, status, actor, reason, timestamp_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (offer_id, outlet_id, ingredient_id, decision, actor.strip(), reason.strip(), ts),
        )
        conn.commit()
    return {
        "offer_id": offer_id,
        "outlet_id": outlet_id,
        "ingredient_id": ingredient_id,
        "status": decision,
        "actor": actor.strip(),
        "reason": reason.strip(),
        "timestamp_utc": ts,
        "note": "SIMULATED ONLY — nothing was published automatically.",
    }


def _fefo_allocate_ingredient_leftovers_rows(
    batch_rows: list[dict[str, Any]],
    daily_need_map: dict[str, float],
    today_d: date,
) -> list[dict[str, Any]]:
    """Fast plain-Python FEFO demand allocation across unexpired batch dicts."""
    valid = [r for r in batch_rows if r["days_left"] >= 0]
    if not valid:
        return []
    valid.sort(key=lambda r: r["expiry_date_obj"])

    rem_qtys = [float(r["available_qty"]) for r in valid]
    exp_objs = [r["expiry_date_obj"] for r in valid]

    # Walk forward day by day up to max expiry inside the 3-day window (0..3)
    for d_off in range(EXPIRY_WINDOW_DAYS + 1):
        d_cur_obj = today_d + timedelta(days=d_off)
        d_str = d_cur_obj.isoformat()
        dem_left = float(daily_need_map.get(d_str, 0.0))
        if dem_left <= 0.0:
            continue
        for idx in range(len(rem_qtys)):
            if dem_left <= 0.0:
                break
            if exp_objs[idx] < d_cur_obj or rem_qtys[idx] <= 0.0:
                continue
            take = min(rem_qtys[idx], dem_left)
            rem_qtys[idx] -= take
            dem_left -= take

    out: list[dict[str, Any]] = []
    for idx, row in enumerate(valid):
        days_left = int(row["days_left"])
        if 0 <= days_left <= EXPIRY_WINDOW_DAYS and rem_qtys[idx] > 1e-6:
            bid_val = row.get("batch_id")
            blabel_val = row.get("batch_label")
            bid_str = str(bid_val).strip() if bid_val is not None else ""
            batch_id_clean = int(bid_val) if bid_str.isdigit() else None
            batch_label_clean = (
                str(blabel_val).strip()
                if blabel_val is not None and str(blabel_val).strip() not in ("", "nan", "None")
                else (bid_str if bid_str and bid_str not in ("nan", "None") else f"EXP-{row['expiry_date']}")
            )
            out.append({
                "batch_id": batch_id_clean,
                "batch_label": batch_label_clean,
                "expiry_date": str(row["expiry_date"]),
                "days_left": days_left,
                "opening_batch_qty": round(float(row["available_qty"]), 3),
                "leftover_qty": round(float(rem_qtys[idx]), 3),
            })
    return out


def _fefo_allocate_ingredient_leftovers(
    batches_oi: pd.DataFrame,
    daily_need_map: dict[str, float],
    today_d: date,
) -> list[dict[str, Any]]:
    """Allocate daily p50 demand FEFO across unexpired batches so demand is never double-counted."""
    if batches_oi.empty:
        return []
    rows = batches_oi.to_dict("records")
    return _fefo_allocate_ingredient_leftovers_rows(rows, daily_need_map, today_d)


def compute_expiry_offers(
    *,
    outlet_id: str,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    stock_path: Path | None = None,
    stock_df: pd.DataFrame | None = None,
    forecast_df: pd.DataFrame | None = None,
    sqlite_path: Path | None = None,
) -> dict[str, Any]:
    """Compute FEFO-allocated Expiry Offers for one outlet from uploaded current stock or in-memory DataFrame."""
    from src.orders import sales_progress
    from src.perf_cache import read_csv_cached
    today_d = today if today is not None else sales_progress.today_local_date()
    today_iso = today_d.isoformat()
    s_path = Path(stock_path) if stock_path is not None else UPLOADED_STOCK_CSV
    db_path = Path(sqlite_path) if sqlite_path is not None else (config.SIMULATED_DATA_DIR / "approvals_v3.sqlite")

    if stock_df is None and not s_path.exists():
        return {
            "stock_available": False,
            "message": "No current stock uploaded — upload a current stock CSV to see Expiry Offers.",
            "expired_excluded_count": 0,
            "expired_excluded": [],
            "offers": [],
            "discount_policy_pct": FIXED_OFFER_DISCOUNT_PCT,
            "uplift_assumption_pct": round(ASSUMED_UPLIFT_FRACTION * 100.0, 1),
            "setup_cost_inr": SETUP_COST_INR,
        }

    # Check policy cap explicitly (cached CSV copy)
    pol_df = read_csv_cached(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    pol_map = {str(r.param_name): str(r.param_value) for r in pol_df.itertuples(index=False)}
    max_cap_pct = float(pol_map.get("max_promo_discount_pct", 25.0))
    if FIXED_OFFER_DISCOUNT_PCT > max_cap_pct:
        raise ValueError(f"Configured discount {FIXED_OFFER_DISCOUNT_PCT}% exceeds policy cap {max_cap_pct}%.")

    if forecast_df is None:
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        if not fc_path.exists():
            raise FileNotFoundError(f"Missing live forecast CSV for mode='{mode}': {fc_path}")
        forecast_df = read_csv_cached(fc_path)

    raw_stock_df = stock_df if stock_df is not None else read_csv_safe(s_path)
    # Extract this outlet's rows directly into plain Python dicts (avoids repeated pandas indexing!)
    stock_records = raw_stock_df.to_dict("records") if not raw_stock_df.empty else []
    st_rows: list[dict[str, Any]] = []
    for r in stock_records:
        if str(r.get("outlet_id", "")) != outlet_id:
            continue
        exp_raw = str(r.get("expiry_date", ""))[:10]
        exp_obj = date.fromisoformat(exp_raw)
        st_rows.append({
            "ingredient_id": str(r.get("ingredient_id", "")),
            "available_qty": float(r.get("available_qty", 0.0)),
            "expiry_date": exp_raw,
            "expiry_date_obj": exp_obj,
            "days_left": (exp_obj - today_d).days,
            "batch_id": r.get("batch_id"),
            "batch_label": r.get("batch_label"),
        })
    if not st_rows:
        return {
            "stock_available": True,
            "message": f"No stock rows found for outlet {outlet_id}.",
            "expired_excluded_count": 0,
            "expired_excluded": [],
            "offers": [],
            "discount_policy_pct": FIXED_OFFER_DISCOUNT_PCT,
            "uplift_assumption_pct": round(ASSUMED_UPLIFT_FRACTION * 100.0, 1),
            "setup_cost_inr": SETUP_COST_INR,
        }

    ing_meta = read_csv_cached(config.SIMULATED_DATA_DIR / "ingredients.csv")
    ing_info = {str(r["ingredient_id"]): r for r in ing_meta.to_dict("records")}

    # Separate expired stock (STRICTLY EXCLUDED from offers & partner availability!)
    expired_excluded: list[dict[str, Any]] = []
    unexp_by_ing: dict[str, list[dict[str, Any]]] = {}
    unexp_stock_map: dict[str, float] = {}
    for r in st_rows:
        iid = r["ingredient_id"]
        if r["days_left"] < 0:
            im = ing_info.get(iid, {})
            expired_excluded.append({
                "ingredient_id": iid,
                "ingredient_name": str(im.get("ingredient_name", iid)),
                "available_qty": round(r["available_qty"], 3),
                "unit": str(im.get("unit", "")),
                "expiry_date": r["expiry_date"],
                "days_overdue": abs(int(r["days_left"])),
            })
        else:
            unexp_by_ing.setdefault(iid, []).append(r)
            unexp_stock_map[iid] = unexp_stock_map.get(iid, 0.0) + r["available_qty"]

    recipes = read_csv_cached(config.RECIPES_CSV)
    rec_by_menu_list: dict[str, list[tuple[str, float]]] = {}
    rec_by_ing_list: dict[str, list[tuple[str, float]]] = {}
    for r in recipes.itertuples(index=False):
        mid = str(r.menu_item_id)
        iid = str(r.ingredient_id)
        qp = float(r.qty_per_serving)
        rec_by_menu_list.setdefault(mid, []).append((iid, qp))
        rec_by_ing_list.setdefault(iid, []).append((mid, qp))

    # Pre-index forecast rows for this outlet once into plain Python tuples!
    # fc_by_dish[mid] = sorted list of (date_str, p50, menu_item_name, regular_price)
    fc_by_dish: dict[str, list[tuple[str, float, str, float]]] = {}
    ing_daily_nested: dict[str, dict[str, float]] = {}
    fc_o = forecast_df.loc[forecast_df["outlet_id"] == outlet_id]
    for r in fc_o.itertuples(index=False):
        mid = str(r.menu_item_id)
        ds = str(r.date)
        p50 = float(r.p50)
        m_name = str(r.menu_item_name)
        reg_price = float(r.regular_price)
        fc_by_dish.setdefault(mid, []).append((ds, p50, m_name, reg_price))
        for iid_r, qp_r in rec_by_menu_list.get(mid, ()):
            dmap = ing_daily_nested.setdefault(iid_r, {})
            dmap[ds] = dmap.get(ds, 0.0) + p50 * qp_r
    for rows_m in fc_by_dish.values():
        rows_m.sort(key=lambda x: x[0])

    decisions = _get_offer_decisions(db_path)
    labels = _get_offer_labels(db_path)
    disc_frac = FIXED_OFFER_DISCOUNT_PCT / 100.0
    offers: list[dict[str, Any]] = []

    for iid in sorted(unexp_by_ing.keys()):
        leftover_batches = _fefo_allocate_ingredient_leftovers_rows(
            unexp_by_ing[iid], ing_daily_nested.get(iid, {}), today_d
        )
        if not leftover_batches:
            continue

        im = ing_info.get(iid, {})
        iname = str(im.get("ingredient_name", iid))
        unit = str(im.get("unit", ""))

        # Group leftover rows by expiry_date (earliest expiring first), keeping batch id(s) & total batch qty
        by_exp: dict[str, dict[str, Any]] = {}
        for lb in leftover_batches:
            ed = lb["expiry_date"]
            if ed not in by_exp:
                entry = dict(lb)
                entry["batch_labels"] = [lb["batch_label"]]
                by_exp[ed] = entry
            else:
                by_exp[ed]["opening_batch_qty"] = round(by_exp[ed]["opening_batch_qty"] + lb["opening_batch_qty"], 3)
                by_exp[ed]["leftover_qty"] = round(by_exp[ed]["leftover_qty"] + lb["leftover_qty"], 3)
                if lb["batch_label"] not in by_exp[ed]["batch_labels"]:
                    by_exp[ed]["batch_labels"].append(lb["batch_label"])

        cand_recs = rec_by_ing_list.get(iid, ())
        for exp_date_str, lb in sorted(by_exp.items()):
            days_left = int(lb["days_left"])
            leftover_qty = float(lb["leftover_qty"])
            if leftover_qty <= 1e-6:
                continue

            best_eval: dict[str, Any] | None = None
            all_reasons: list[str] = []

            for mid, q_per in cand_recs:
                if q_per <= 0.0:
                    continue
                dish_rows = fc_by_dish.get(mid)
                if not dish_rows:
                    continue
                win_rows = [row for row in dish_rows if today_iso <= row[0] <= exp_date_str]
                if not win_rows:
                    continue
                m_name = win_rows[0][2]
                reg_price = win_rows[0][3]
                normal_plates = sum(row[1] for row in win_rows)
                win_dates = {row[0] for row in win_rows}
                plates_to_clear = leftover_qty / q_per
                uplift_cap = normal_plates * ASSUMED_UPLIFT_FRACTION
                extra_plates = min(plates_to_clear, uplift_cap)
                cleared_qty = extra_plates * q_per
                rem_leftover = max(0.0, leftover_qty - cleared_qty)

                # Partner ingredients must cover normal forecast demand + extra plates (unexpired stock only!)
                other_ing_cost = 0.0
                partner_short: list[str] = []
                for jid, jq in rec_by_menu_list.get(mid, ()):
                    if jid == iid:
                        continue
                    jm = ing_info.get(jid, {})
                    j_cost = float(jm.get("default_unit_cost", 0.0))
                    other_ing_cost += jq * j_cost
                    j_daily = ing_daily_nested.get(jid, {})
                    j_norm_need = sum(j_daily.get(d_s, 0.0) for d_s in win_dates)
                    j_total_need = j_norm_need + extra_plates * jq
                    j_stock = float(unexp_stock_map.get(jid, 0.0))
                    if j_stock + 1e-6 < j_total_need:
                        j_name = str(jm.get("ingredient_name", jid))
                        partner_short.append(f"{j_name} (need {j_total_need:.2f}, stock {j_stock:.2f})")

                discount_amt = reg_price * disc_frac
                discounted_price = reg_price - discount_amt
                # Exact formula: extra_plates * (discounted_price - other_ing_cost) - normal_plates * discount_amt - setup_cost
                unit_margin_after_disc = discounted_price - other_ing_cost
                net_benefit = extra_plates * unit_margin_after_disc - normal_plates * discount_amt - SETUP_COST_INR
                if unit_margin_after_disc > 0.0 and normal_plates > 0.0:
                    be_extra = (normal_plates * discount_amt + SETUP_COST_INR) / unit_margin_after_disc
                    be_uplift_pct: float | None = round(100.0 * be_extra / normal_plates, 1)
                else:
                    be_uplift_pct = None
                cleared_pct = round(100.0 * cleared_qty / leftover_qty, 1) if leftover_qty > 0.0 else 0.0
                feasible = (len(partner_short) == 0) and (extra_plates > 0.0) and (unit_margin_after_disc > 0.0)
                ev = {
                    "menu_item_id": mid,
                    "menu_item_name": m_name,
                    "normal_plates": round(normal_plates, 2),
                    "extra_plates_needed": round(extra_plates, 2),
                    "plates_to_clear_all": round(plates_to_clear, 2),
                    "uplift_cap_plates": round(uplift_cap, 2),
                    "cleared_qty": round(cleared_qty, 3),
                    "remaining_leftover_qty": round(rem_leftover, 3),
                    "leftover_cleared_pct": cleared_pct,
                    "breakeven_uplift_pct": be_uplift_pct,
                    "low_clearance_warning": cleared_pct < 50.0,
                    "regular_price_inr": round(reg_price, 2),
                    "discounted_price_inr": round(discounted_price, 2),
                    "discount_amt_per_plate_inr": round(discount_amt, 2),
                    "other_ing_cost_per_plate_inr": round(other_ing_cost, 2),
                    "estimated_rupees_saved_inr": round(net_benefit, 2),
                    "feasible": feasible,
                    "partner_short": partner_short,
                }
                if feasible and (best_eval is None or not best_eval["feasible"] or net_benefit > best_eval["estimated_rupees_saved_inr"]):
                    best_eval = ev
                elif not feasible:
                    all_reasons.append(f"{m_name}: partner short {', '.join(partner_short)}" if partner_short else f"{m_name}: margin/uplift non-positive")
                    if best_eval is None:
                        best_eval = ev

            offer_id = f"EXPOFF_{today_d.strftime('%Y%m%d')}_{outlet_id}_{iid}_{exp_date_str.replace('-', '')}"
            dec = decisions.get(offer_id)

            if best_eval is not None and best_eval["feasible"] and best_eval["estimated_rupees_saved_inr"] > 0.0:
                action_type = "offer"
                reason = (
                    f"15% off {best_eval['menu_item_name']} clears {best_eval['cleared_qty']:.2f} {unit} "
                    f"(remaining leftover {best_eval['remaining_leftover_qty']:.2f} {unit}); positive net benefit."
                )
            else:
                action_type = "use_first" if days_left <= 1 else "review"
                if best_eval is None:
                    reason = "No active recipe dish found using this ingredient."
                elif not best_eval["feasible"]:
                    reason = f"Not eligible for promo ({'; '.join(all_reasons[:2])})."
                else:
                    reason = (
                        f"Promo net benefit is {best_eval['estimated_rupees_saved_inr']:.2f} INR "
                        f"(<= 0 after discounting {best_eval['normal_plates']:.1f} normal plates & ₹{SETUP_COST_INR:.0f} setup)."
                    )

            if best_eval is not None:
                arith = (
                    f"{best_eval['extra_plates_needed']:.2f} × (₹{best_eval['discounted_price_inr']:.2f} − ₹{best_eval['other_ing_cost_per_plate_inr']:.2f}) "
                    f"− {best_eval['normal_plates']:.2f} × ₹{best_eval['discount_amt_per_plate_inr']:.2f} − ₹{SETUP_COST_INR:.0f} "
                    f"= ₹{best_eval['estimated_rupees_saved_inr']:.2f}"
                )
            else:
                arith = "No eligible recipe dish found for this ingredient."

            offers.append({
                "offer_id": offer_id,
                "outlet_id": outlet_id,
                "ingredient_id": iid,
                "ingredient_name": iname,
                "unit": unit,
                "expiry_date": exp_date_str,
                "days_left": days_left,
                "batch_id": lb.get("batch_id"),
                "batch_label": ", ".join(lb.get("batch_labels") or [str(lb.get("batch_label", ""))]),
                "batch_qty": round(float(lb.get("opening_batch_qty", leftover_qty)), 3),
                "leftover_qty": round(leftover_qty, 3),
                "action_type": action_type,
                "dish_id": best_eval["menu_item_id"] if best_eval else "",
                "dish_name": best_eval["menu_item_name"] if best_eval else "—",
                "discount_pct": FIXED_OFFER_DISCOUNT_PCT if action_type == "offer" else 0.0,
                "normal_plates_before_expiry": best_eval["normal_plates"] if best_eval else 0.0,
                "extra_plates_needed": best_eval["extra_plates_needed"] if best_eval else 0.0,
                "remaining_leftover_qty": best_eval["remaining_leftover_qty"] if best_eval else round(leftover_qty, 3),
                "leftover_cleared_pct": best_eval["leftover_cleared_pct"] if best_eval else 0.0,
                "breakeven_uplift_pct": best_eval["breakeven_uplift_pct"] if best_eval else None,
                "low_clearance_warning": bool(best_eval["low_clearance_warning"]) if best_eval else True,
                "estimated_rupees_saved_inr": best_eval["estimated_rupees_saved_inr"] if best_eval else 0.0,
                "other_ing_cost_per_plate_inr": best_eval["other_ing_cost_per_plate_inr"] if best_eval else 0.0,
                "discounted_price_inr": best_eval["discounted_price_inr"] if best_eval else 0.0,
                "arithmetic_breakdown": arith,
                "uplift_assumption_note": f"Assumed +{int(ASSUMED_UPLIFT_FRACTION*100)}% sales uplift at {int(FIXED_OFFER_DISCOUNT_PCT)}% discount (synthetic assumption, not validated elasticity).",
                "reason": reason,
                "customer_label": labels.get(offer_id, DEFAULT_CUSTOMER_LABEL),
                "status": dec["status"] if dec else "proposed",
                "decided_by": dec["actor"] if dec else None,
                "decided_reason": dec["reason"] if dec else None,
                "decided_at_utc": dec["timestamp_utc"] if dec else None,
            })

    # Sort: profitable offers first (highest net benefit), then use_first, then review
    rank_map = {"offer": 0, "use_first": 1, "review": 2}
    offers.sort(key=lambda x: (rank_map[x["action_type"]], -x["estimated_rupees_saved_inr"], x["days_left"]))

    return {
        "stock_available": True,
        "today": today_d.isoformat(),
        "outlet_id": outlet_id,
        "expiry_window_days": EXPIRY_WINDOW_DAYS,
        "discount_policy_pct": FIXED_OFFER_DISCOUNT_PCT,
        "max_policy_discount_pct": max_cap_pct,
        "uplift_assumption_pct": round(ASSUMED_UPLIFT_FRACTION * 100.0, 1),
        "setup_cost_inr": SETUP_COST_INR,
        "expired_excluded_count": len(expired_excluded),
        "expired_excluded": expired_excluded,
        "offer_count": sum(1 for x in offers if x["action_type"] == "offer"),
        "offers": offers,
        "auth_warning": "Approvals are recorded under your logged-in account. Nothing is published automatically.",
    }
