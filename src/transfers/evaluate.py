"""Deterministic 7-day transfer benefit simulation across 3 distinct synthetic demo layouts.

FAIRNESS INVARIANTS (Addition #1 & #2):
- Run A (NO transfers) and Run B (WITH policy-compliant transfers) use the **exact same
  opening batches** and the **exact same P50 daily demand stream** (independent of transfers).
- Evaluates **3 layouts** so we can verify whether benefit depends on one hand-made layout:
    1. ``primary_demo``           — same profiles as ``seed_town_demo.py``
    2. ``alt_demo``               — differently seeded layout (swapped shortage/surplus outlets)
    3. ``balanced_no_imbalance``  — uniform healthy stock across all 5 outlets (no imbalance)
- Reports results **per outlet AND in total**, and states clearly if transport cost outweighs savings.
- Explicitly labelled **synthetic proof-of-concept data; hand-made demo imbalances**.
"""

from __future__ import annotations

import copy
from datetime import date, timedelta
from typing import Any

import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.io_utils import read_csv_safe
from src.transfers.policy import (
    compute_daily_p50_demand_by_outlet,
    load_ingredient_meta,
    load_transfer_policy,
    load_transfer_routes,
)

ALL_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")

_BENEFIT_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _benefit_file_sig() -> tuple[tuple[str, int, int], ...]:
    paths = (
        EXTENDED_SYNTH_DIR / "live_forecast_today.csv",
        config.RECIPES_CSV,
        config.SIMULATED_DATA_DIR / "policy_parameters.csv",
        config.SIMULATED_DATA_DIR / "transfer_costs.csv",
        config.SIMULATED_DATA_DIR / "ingredients.csv",
    )
    sig: list[tuple[str, int, int]] = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), -1, -1))
    return tuple(sig)


def _build_layout_batches(
    layout_name: str,
    today_d: date,
    ing_meta: dict[str, dict[str, Any]],
    demand_map: dict[tuple[str, str], list[tuple[str, float]]],
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Create opening FEFO batches for one of the 3 named synthetic demo layouts."""
    batches: dict[tuple[str, str], list[dict[str, Any]]] = {}

    def _avg(oid: str, iid: str) -> float:
        s = demand_map.get((oid, iid), [])
        return (sum(q for _, q in s) / len(s)) if s else 0.0

    for oid in ALL_OUTLETS:
        for iid in sorted(ing_meta.keys()):
            d_avg = _avg(oid, iid)
            # Baseline healthy 4.5-day cover expiring in 9 days
            qty = max(10.0, d_avg * 4.5)
            d_off = 9

            if layout_name == "primary_demo":
                if oid == "OUT01" and iid in ("ING006", "ING017"):
                    qty, d_off = d_avg * 0.7, 5
                elif oid == "OUT01" and iid == "ING009":
                    qty, d_off = d_avg * 10.0, 2
                elif oid == "OUT02" and iid in ("ING017", "ING012", "ING006"):
                    qty, d_off = d_avg * 11.0, 9
                elif oid == "OUT03" and iid in ("ING006", "ING017", "ING012", "ING003"):
                    qty, d_off = d_avg * 0.6, 5
                elif oid == "OUT04" and iid in ("ING009", "ING026", "ING024"):
                    qty, d_off = d_avg * 9.0, 2
                elif oid == "OUT04" and iid == "ING004":
                    qty, d_off = d_avg * 0.8, 5
                elif oid == "OUT05" and iid in ("ING006", "ING004"):
                    qty, d_off = d_avg * 10.0, 9
            elif layout_name == "alt_demo":
                if oid == "OUT01" and iid in ("ING003", "ING012", "ING017"):
                    qty, d_off = d_avg * 10.0, 9
                elif oid == "OUT02" and iid in ("ING026", "ING024"):
                    qty, d_off = d_avg * 9.0, 2
                elif oid == "OUT03" and iid in ("ING006", "ING017", "ING004"):
                    qty, d_off = d_avg * 11.0, 9
                elif oid == "OUT04" and iid in ("ING006", "ING017", "ING012"):
                    qty, d_off = d_avg * 0.6, 5
                elif oid == "OUT05" and iid in ("ING009", "ING004"):
                    qty, d_off = d_avg * 0.7, 5
            else:
                # balanced_no_imbalance: every outlet has uniform healthy 6-day cover, 10d expiry
                qty, d_off = max(10.0, d_avg * 6.0), 10

            batches[(oid, iid)] = [{
                "expiry_date": (today_d + timedelta(days=d_off)).isoformat(),
                "qty": round(qty, 3),
            }]
    return batches


def _simulate_7d_run(
    *,
    opening_batches: dict[tuple[str, str], list[dict[str, Any]]],
    scheduled_arrivals: list[dict[str, Any]],
    demand_map: dict[tuple[str, str], list[tuple[str, float]]],
    ing_meta: dict[str, dict[str, Any]],
    today_d: date,
    horizon_days: int = 7,
) -> dict[str, Any]:
    state = copy.deepcopy(opening_batches)
    per_outlet = {
        oid: {"outlet_id": oid, "waste_qty": 0.0, "waste_inr": 0.0, "stockout_qty": 0.0, "stockout_inr": 0.0, "stockout_events": 0}
        for oid in ALL_OUTLETS
    }
    arrivals_by_day: dict[str, list[dict[str, Any]]] = {}
    for arr in scheduled_arrivals:
        arrivals_by_day.setdefault(arr["arrival_date"], []).append(arr)

    dates = [(today_d + timedelta(days=i)).isoformat() for i in range(horizon_days)]
    for d_s in dates:
        # 1. Receive scheduled transfers at start of day
        for arr in arrivals_by_day.get(d_s, []):
            key = (arr["to_outlet_id"], arr["ingredient_id"])
            state.setdefault(key, []).append({"expiry_date": arr["expiry_date"], "qty": arr["qty"]})
            state[key].sort(key=lambda b: b["expiry_date"])

        # 2. Remove expired batches (expiry_date < d_s) -> waste
        for (oid, iid), b_list in state.items():
            ucost = ing_meta[iid]["unit_cost_inr"]
            kept = []
            for b in b_list:
                if b["qty"] <= 1e-6:
                    continue
                if b["expiry_date"] < d_s:
                    per_outlet[oid]["waste_qty"] += b["qty"]
                    per_outlet[oid]["waste_inr"] += b["qty"] * ucost
                else:
                    kept.append(b)
            state[(oid, iid)] = kept

        # 3. Serve identical P50 demand FEFO
        for (oid, iid), b_list in state.items():
            series = dict(demand_map.get((oid, iid), []))
            avg_d = (sum(q for _, q in demand_map.get((oid, iid), [])) / max(1, len(demand_map.get((oid, iid), []))))
            need = float(series.get(d_s, avg_d))
            ucost = ing_meta[iid]["unit_cost_inr"]
            for b in sorted(b_list, key=lambda x: x["expiry_date"]):
                if need <= 1e-6:
                    break
                take = min(b["qty"], need)
                b["qty"] = round(b["qty"] - take, 4)
                need = round(need - take, 4)
            if need > 0.05:
                per_outlet[oid]["stockout_qty"] += need
                per_outlet[oid]["stockout_inr"] += need * ucost
                per_outlet[oid]["stockout_events"] += 1

    for oid in ALL_OUTLETS:
        for k in ("waste_qty", "waste_inr", "stockout_qty", "stockout_inr"):
            per_outlet[oid][k] = round(per_outlet[oid][k], 2)

    tot_waste_inr = round(sum(v["waste_inr"] for v in per_outlet.values()), 2)
    tot_waste_qty = round(sum(v["waste_qty"] for v in per_outlet.values()), 2)
    tot_so_inr = round(sum(v["stockout_inr"] for v in per_outlet.values()), 2)
    tot_so_qty = round(sum(v["stockout_qty"] for v in per_outlet.values()), 2)
    tot_so_events = sum(v["stockout_events"] for v in per_outlet.values())

    return {
        "per_outlet": per_outlet,
        "totals": {
            "waste_qty": tot_waste_qty,
            "waste_inr": tot_waste_inr,
            "stockout_qty": tot_so_qty,
            "stockout_inr": tot_so_inr,
            "stockout_events": tot_so_events,
        },
    }


def _plan_policy_transfers(
    opening_batches: dict[tuple[str, str], list[dict[str, Any]]],
    demand_map: dict[tuple[str, str], list[tuple[str, float]]],
    ing_meta: dict[str, dict[str, Any]],
    today_d: date,
) -> tuple[dict[tuple[str, str], list[dict[str, Any]]], list[dict[str, Any]], float, int]:
    """Plan day-0 policy-compliant transfers for simulation Run B."""
    policy = load_transfer_policy()
    routes = load_transfer_routes()
    b_copy = copy.deepcopy(opening_batches)
    arrivals: list[dict[str, Any]] = []
    tot_cost = 0.0
    count = 0

    def _avg(oid: str, iid: str) -> float:
        s = demand_map.get((oid, iid), [])
        return (sum(q for _, q in s) / len(s)) if s else 0.0

    for iid in sorted(ing_meta.keys()):
        meta = ing_meta[iid]
        # Receivers with < 2.0 days cover (shortage risk)
        receivers = []
        for oid in ALL_OUTLETS:
            d = _avg(oid, iid)
            if d <= 0:
                continue
            usable = sum(b["qty"] for b in b_copy.get((oid, iid), []))
            if usable / d < 2.0:
                receivers.append((oid, max(0.0, d * 3.0 - usable)))

        for to_oid, need_q in receivers:
            if need_q <= 0.1:
                continue
            best_donor = None
            for from_oid in ALL_OUTLETS:
                if from_oid == to_oid:
                    continue
                rt = routes.get((from_oid, to_oid))
                if rt is None or (meta["requires_cold_chain"] and not rt.cold_chain_allowed):
                    continue
                d_daily = _avg(from_oid, iid)
                d_usable = sum(b["qty"] for b in b_copy.get((from_oid, iid), []))
                min_keep = d_daily * policy.min_donor_cover_days
                max_give = max(0.0, d_usable - min_keep) * policy.max_transfer_share_of_surplus
                if max_give <= 0.5:
                    continue
                arr_d = today_d + timedelta(days=rt.lead_time_days)
                min_exp = (arr_d + timedelta(days=policy.expiry_buffer_days)).isoformat()
                eligible = sum(b["qty"] for b in b_copy.get((from_oid, iid), []) if b["expiry_date"] >= min_exp)
                take = round(min(need_q, max_give, eligible), 2)
                if take > 0.5:
                    best_donor = (from_oid, rt, arr_d, min_exp, take)
                    break
            if best_donor is None:
                continue
            from_oid, rt, arr_d, min_exp, take = best_donor
            rem = take
            for b in sorted(b_copy.get((from_oid, iid), []), key=lambda x: x["expiry_date"]):
                if rem <= 1e-6:
                    break
                if b["expiry_date"] < min_exp or b["qty"] <= 1e-6:
                    continue
                mv = round(min(b["qty"], rem), 4)
                b["qty"] = round(b["qty"] - mv, 4)
                arrivals.append({
                    "from_outlet_id": from_oid,
                    "to_outlet_id": to_oid,
                    "ingredient_id": iid,
                    "expiry_date": b["expiry_date"],
                    "arrival_date": arr_d.isoformat(),
                    "qty": mv,
                })
                rem = round(rem - mv, 4)
            tot_cost = round(tot_cost + rt.transport_cost(take), 2)
            count += 1

    return b_copy, arrivals, tot_cost, count


def run_benefit_simulations(
    *,
    today: date | None = None,
    forecast_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Run Run A (no transfers) vs Run B (with transfers) across all 3 synthetic layouts."""
    today_d = today if today is not None else date.today()
    cache_key: tuple[Any, ...] | None = None
    if forecast_df is None:
        cache_key = (today_d.isoformat(), _benefit_file_sig())
        cached = _BENEFIT_CACHE.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
    if forecast_df is None:
        fc_path = EXTENDED_SYNTH_DIR / "live_forecast_today.csv"
        fc_df = read_csv_safe(fc_path) if fc_path.exists() else pd.DataFrame()
    else:
        fc_df = forecast_df

    ing_meta = load_ingredient_meta()
    demand_map = compute_daily_p50_demand_by_outlet(fc_df)

    layouts_spec = [
        ("primary_demo", "Primary Demo Layout (matches seed_town_demo.py)"),
        ("alt_demo", "Alternate Demo Layout (swapped shortage/surplus outlets)"),
        ("balanced_no_imbalance", "Balanced Layout (no hand-made imbalance)"),
    ]

    results = []
    for key, label in layouts_spec:
        opening = _build_layout_batches(key, today_d, ing_meta, demand_map)
        run_a = _simulate_7d_run(
            opening_batches=opening,
            scheduled_arrivals=[],
            demand_map=demand_map,
            ing_meta=ing_meta,
            today_d=today_d,
        )
        post_donor, arrivals, t_cost, n_tr = _plan_policy_transfers(opening, demand_map, ing_meta, today_d)
        run_b = _simulate_7d_run(
            opening_batches=post_donor,
            scheduled_arrivals=arrivals,
            demand_map=demand_map,
            ing_meta=ing_meta,
            today_d=today_d,
        )

        waste_saved_inr = round(run_a["totals"]["waste_inr"] - run_b["totals"]["waste_inr"], 2)
        stockout_saved_inr = round(run_a["totals"]["stockout_inr"] - run_b["totals"]["stockout_inr"], 2)
        gross_saved_inr = round(waste_saved_inr + stockout_saved_inr, 2)
        net_benefit_inr = round(gross_saved_inr - t_cost, 2)
        outweighs = t_cost > gross_saved_inr

        per_outlet_rows = []
        for oid in ALL_OUTLETS:
            ao = run_a["per_outlet"][oid]
            bo = run_b["per_outlet"][oid]
            per_outlet_rows.append({
                "outlet_id": oid,
                "no_transfer_waste_inr": ao["waste_inr"],
                "with_transfer_waste_inr": bo["waste_inr"],
                "no_transfer_stockout_inr": ao["stockout_inr"],
                "with_transfer_stockout_inr": bo["stockout_inr"],
                "no_transfer_stockout_events": ao["stockout_events"],
                "with_transfer_stockout_events": bo["stockout_events"],
            })

        if n_tr == 0:
            verdict = "No policy-compliant transfers were needed in this layout (₹0 transport cost, ₹0 difference)."
        elif outweighs:
            verdict = (
                f"Transport cost (₹{t_cost:,.2f}) OUTWEIGHS simulated gross savings (₹{gross_saved_inr:,.2f}); "
                f"net result is −₹{abs(net_benefit_inr):,.2f}."
            )
        else:
            verdict = (
                f"Simulated gross savings (₹{gross_saved_inr:,.2f}) exceed transport cost (₹{t_cost:,.2f}); "
                f"net simulated benefit is ₹{net_benefit_inr:,.2f}."
            )

        results.append({
            "layout_key": key,
            "layout_label": label,
            "transfers_planned": n_tr,
            "transport_cost_inr": t_cost,
            "without_transfers": run_a["totals"],
            "with_transfers": run_b["totals"],
            "waste_saved_inr": waste_saved_inr,
            "stockout_saved_inr": stockout_saved_inr,
            "gross_savings_inr": gross_saved_inr,
            "net_benefit_inr": net_benefit_inr,
            "transport_cost_outweighs_savings": outweighs,
            "verdict": verdict,
            "per_outlet": per_outlet_rows,
        })

    result = {
        "as_of_date": today_d.isoformat(),
        "horizon_days": 7,
        "is_synthetic": True,
        "disclaimer": (
            "All demand, opening balances, transport costs (₹250 fixed + per-unit), and lead times are SYNTHETIC. "
            "Demo stock imbalances in primary_demo and alt_demo are hand-made — this is NOT real-world validated ROI."
        ),
        "layouts": results,
    }
    if cache_key is not None:
        _BENEFIT_CACHE[cache_key] = copy.deepcopy(result)
    return result
