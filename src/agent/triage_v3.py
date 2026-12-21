"""Stage 5 (v3): Leakage-free triage of unrecommended critical/high unmitigated-risk items.

Mutually exclusive classification (counted ONCE in priority order a, b, c, then OTHER):
  a) ``URGENT``: ``earliest_likely_stockout_date < origin + min_supplier_lead_days``
     (where ``min_supplier_lead_days = min(max(1, ceil(lead_time_days_mean)))`` across all
     suppliers serving ``(outlet_id, ingredient_id)``).
  b) ``DELAYED_PIPELINE``: has an open PO with ``is_overdue == 1`` in
     ``pending_purchase_orders_v3_warmup.csv`` ONLY (never reads actual arrival data!).
  c) ``LATER_ORDER_EXPECTED``: replaying the existing ``baseline_sS`` rolling 7-day logic
     on forecast ``p50`` demand and decision-time POs triggers a new order that arrives
     on or before ``earliest_likely_stockout_date``.
  d) ``OTHER``: none of the above.

Escalates ONLY ``URGENT`` (a) and ``DELAYED_PIPELINE`` (b), ranked by
``expected_shortage_before_arrival`` (sum of ``expected_shortage_day`` strictly before
``origin + min_supplier_lead_days``). Never invents order quantities.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json
from src.inventory import warmup_config as wc
from src.inventory.risk import _parse_bool

logger = get_logger("kitcheniq.triage_v3")

CATEGORY_PRIORITY = ("URGENT", "DELAYED_PIPELINE", "LATER_ORDER_EXPECTED", "OTHER")


def _round_up_pack(qty: float, pack: float) -> float:
    return round(math.ceil(max(0.0, qty) / pack - 1e-12) * pack, 6)


def _round_down_pack(qty: float, pack: float) -> float:
    return round(math.floor(max(0.0, qty) / pack + 1e-12) * pack, 6)


def _replay_baseline_ss_deterministic(
    *,
    origin_ts: pd.Timestamp,
    dates: list[pd.Timestamp],
    daily_p50: np.ndarray,
    init_qtys: np.ndarray,
    init_exp_offs: np.ndarray,
    decision_po_arr_offs: list[tuple[int, float]],
    shelf_life: int,
    primary_si: pd.Series,
    ss_days: float,
    target_cycle_days: float,
) -> dict[str, Any]:
    """Replay frozen ``baseline_sS`` rolling logic on p50 forecast + decision-time POs ONLY.

    Mirrors ``src/optimization/evaluate.py:217-276`` deterministically (no realized demand,
    no future actual arrival dates, no delay jitter).
    """
    h_days = len(dates)
    start_ts = dates[0]
    lt_mean = float(primary_si["lead_time_days_mean"])
    base_lt = max(1, int(math.ceil(lt_mean)))
    pack = float(primary_si["pack_size"])
    moq = float(primary_si["min_order_qty"])
    max_cap = float(primary_si["max_supply_capacity"])

    avg_daily_fc = float(np.mean(daily_p50))
    rop_val = avg_daily_fc * (ss_days + lt_mean)
    s_max_val = rop_val + avg_daily_fc * target_cycle_days

    n_init = len(init_qtys)
    n_slots = n_init + h_days
    stock = np.zeros(n_slots, dtype=np.float64)
    exp_offs = np.empty(n_slots, dtype=int)
    if n_init > 0:
        stock[:n_init] = init_qtys
        exp_offs[:n_init] = init_exp_offs
    for h in range(h_days):
        exp_offs[n_init + h] = h + shelf_life

    fefo_order = np.argsort(exp_offs, kind="stable")
    exp_sorted = exp_offs[fefo_order]
    stock_sorted = stock[fefo_order]
    arr_slots = [int(np.nonzero(fefo_order == (n_init + h))[0][0]) for h in range(h_days)]

    in_transit_arr = np.zeros(h_days + base_lt + 14, dtype=np.float64)
    for arr_off, qty in decision_po_arr_offs:
        if 0 <= arr_off < len(in_transit_arr):
            in_transit_arr[arr_off] += qty

    first_trigger_h: int | None = None
    first_arrival_h: int | None = None
    first_order_qty: float = 0.0

    for h in range(h_days):
        # 1. Arrivals (decision-time POs + prior simulated baseline orders)
        if in_transit_arr[h] > 0.0:
            stock_sorted[arr_slots[h]] += in_transit_arr[h]
        # 2. Remove expired stock
        exp_mask = exp_sorted < h
        if np.any(exp_mask):
            stock_sorted[exp_mask] = 0.0
        # 3. Serve forecast p50 demand FEFO
        rem_dem = float(daily_p50[h])
        for col in range(n_slots):
            if rem_dem <= 0.0:
                break
            take = min(stock_sorted[col], rem_dem)
            stock_sorted[col] -= take
            rem_dem -= take
        day_end = float(stock_sorted.sum())

        # 4. Baseline (s, S) reorder check (identical condition to evaluate.py:251-276)
        if avg_daily_fc > 0.0:
            on_order_now = float(in_transit_arr[h + 1 :].sum())
            inv_pos = day_end + on_order_now
            if inv_pos <= rop_val:
                raw_ord = max(moq, s_max_val - inv_pos)
                ord_q = min(_round_down_pack(max_cap, pack), _round_up_pack(raw_ord, pack))
                if ord_q < moq:
                    ord_q = _round_up_pack(moq, pack)
                arr_idx = max(h + 1, h + base_lt)
                if arr_idx < len(in_transit_arr):
                    in_transit_arr[arr_idx] += ord_q
                if first_trigger_h is None:
                    first_trigger_h = h
                    first_arrival_h = arr_idx
                    first_order_qty = ord_q

    return {
        "triggered": first_trigger_h is not None,
        "trigger_day_date": dates[first_trigger_h].strftime("%Y-%m-%d") if first_trigger_h is not None else "",
        "arrival_date": (start_ts + pd.Timedelta(days=first_arrival_h)).strftime("%Y-%m-%d")
        if first_arrival_h is not None
        else "",
        "arrival_horizon_idx": first_arrival_h,
        "primary_base_lt_days": base_lt,
        "simulated_trigger_qty_info_only": round(first_order_qty, 4) if first_trigger_h is not None else 0.0,
    }


def run_triage_v3(
    *,
    dataset: str = "warmup",
    risk_df: pd.DataFrame | None = None,
    risk_daily_df: pd.DataFrame | None = None,
    baseline_recs_df: pd.DataFrame | None = None,
    decision_pos_df: pd.DataFrame | None = None,
    batches_df: pd.DataFrame | None = None,
    write_outputs: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Run leakage-free Stage 5 triage on unrecommended critical/high v3 items."""
    if risk_df is None:
        risk_df = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv")
    if risk_daily_df is None:
        risk_daily_df = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_daily_v3_{dataset}.csv")
    if baseline_recs_df is None:
        baseline_recs_df = read_csv_safe(config.PROCESSED_DATA_DIR / f"recommendations_baseline_sS_v3_{dataset}.csv")
    if decision_pos_df is None:
        decision_pos_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{dataset}.csv")
    if batches_df is None:
        batches_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches_v3_{dataset}.csv")

    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    recipes = read_csv_safe(config.RECIPES_CSV)
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"]).drop(
        columns=["demand_quantity"], errors="ignore"
    )
    bt["is_active"] = _parse_bool(bt["is_active"])

    # Guardrail: decision_pos_df must never carry forbidden actual-arrival columns.
    forbidden = {"scheduled_date", "delay_days", "actual_arrival_date", "actual_delay_days", "status", "delivery_status"}
    bad_cols = forbidden & set(decision_pos_df.columns)
    if bad_cols:
        raise AssertionError(f"Triage received forbidden PO columns: {bad_cols}")

    policy_map = {
        str(r["param_name"]): float(r["param_value"])
        for _, r in policy_df.iterrows()
        if str(r["param_type"]) in ("float", "int")
    }
    ing_info = ing_meta.set_index("ingredient_id").to_dict("index")

    primary_si: dict[tuple[str, str], pd.Series] = {}
    min_sup_lt: dict[tuple[str, str], int] = {}
    for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"]):
        key = (str(oid), str(iid))
        primary_si[key] = grp.sort_values(["unit_price", "supplier_id"]).iloc[0]
        min_sup_lt[key] = int(min(max(1, int(math.ceil(float(x)))) for x in grp["lead_time_days_mean"]))

    # Items covered by a day-0 baseline_sS recommendation
    covered_keys: set[tuple[str, str, str]] = set()
    if not baseline_recs_df.empty:
        for r in baseline_recs_df.itertuples(index=False):
            covered_keys.add((str(r.origin), str(r.outlet_id), str(r.ingredient_id)))

    # Pre-compute daily p50 forecast ingredient demand per (origin, date, outlet, ingredient)
    fc_det = bt.merge(
        recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]],
        on="menu_item_id",
        how="inner",
        validate="many_to_many",
    )
    fc_det["p50_qty"] = fc_det["p50"].astype(float) * fc_det["qty_per_serving"].astype(float)
    daily_p50_df = (
        fc_det.groupby(["origin", "date", "outlet_id", "ingredient_id"], as_index=False)["p50_qty"].sum()
    )
    daily_p50_idx = {
        (pd.Timestamp(r.origin).strftime("%Y-%m-%d"), str(r.outlet_id), str(r.ingredient_id)): grp.sort_values("date")
        for (r_o, r_oid, r_iid), grp in daily_p50_df.groupby(["origin", "outlet_id", "ingredient_id"])
        for r in [grp.iloc[0]]
    }

    # Pre-index overdue flag ONLY (NEVER actual arrival dates!)
    overdue_map: dict[tuple[str, str, str], int] = {}
    po_eta_map: dict[tuple[str, str, str], list[tuple[str, int, float]]] = {}
    for r in decision_pos_df.itertuples(index=False):
        k = (str(r.snapshot_origin), str(r.outlet_id), str(r.ingredient_id))
        if int(r.is_overdue) == 1:
            overdue_map[k] = overdue_map.get(k, 0) + 1
        po_eta_map.setdefault(k, []).append((str(r.expected_delivery_date), int(r.is_overdue), float(r.remaining_qty)))

    # Pre-index batches
    b_copy = batches_df.copy()
    b_copy["exp_ts"] = pd.to_datetime(b_copy["expiry_date"])
    batches_grp = {
        (str(o), str(oid), str(iid)): grp.sort_values("exp_ts")
        for (o, oid, iid), grp in b_copy.groupby(["snapshot_origin", "outlet_id", "ingredient_id"])
    }

    # Pre-index daily expected shortage from risk_daily_df
    rd_grp = {
        (str(o), str(oid), str(iid)): grp.sort_values("date")
        for (o, oid, iid), grp in risk_daily_df.groupby(["origin", "outlet_id", "ingredient_id"])
    }

    crit_high = risk_df.loc[risk_df["risk_class"].isin(["critical", "high"])].copy()
    total_crit_high = int(len(crit_high))

    rows: list[dict[str, Any]] = []
    for r in crit_high.itertuples(index=False):
        origin = str(r.origin)
        oid = str(r.outlet_id)
        iid = str(r.ingredient_id)
        key3 = (origin, oid, iid)
        if key3 in covered_keys:
            continue

        origin_ts = pd.Timestamp(origin)
        start_ts = origin_ts + pd.Timedelta(days=1)
        dates = [start_ts + pd.Timedelta(days=h) for h in range(7)]

        lt_min = min_sup_lt[(oid, iid)]
        earliest_possible_arr_ts = origin_ts + pd.Timedelta(days=lt_min)
        earliest_so_str = str(r.earliest_likely_stockout_date) if pd.notna(r.earliest_likely_stockout_date) else ""
        has_so_date = earliest_so_str != ""
        earliest_so_ts = pd.Timestamp(earliest_so_str) if has_so_date else None

        # Expected shortage strictly before earliest supplier arrival (for ranking a & b)
        rd_sub = rd_grp.get(key3)
        short_before_arr = 0.0
        if rd_sub is not None and not rd_sub.empty:
            mask_before = pd.to_datetime(rd_sub["date"]) < earliest_possible_arr_ts
            short_before_arr = float(rd_sub.loc[mask_before, "expected_shortage_day"].astype(float).sum())

        # Flag a: URGENT
        flag_urgent = bool(has_so_date and earliest_so_ts < earliest_possible_arr_ts)

        # Flag b: DELAYED_PIPELINE (ONLY is_overdue from decision-time POs!)
        overdue_po_cnt = int(overdue_map.get(key3, 0))
        flag_delayed_pipeline = overdue_po_cnt > 0

        # Flag c: LATER_ORDER_EXPECTED (deterministic replay of baseline_sS rolling logic)
        im = ing_info[iid]
        perish = str(im["perishability_class"])
        sl = int(im["shelf_life_days"])
        ss_days = float(policy_map[f"safety_stock_days_{perish}_perish"])
        cyc_days = min(
            float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]),
            max(1.0, sl * wc.MAX_CYCLE_SHELF_LIFE_FRAC),
        )
        p50_sub = daily_p50_idx.get(key3)
        if p50_sub is not None and len(p50_sub) == 7:
            daily_p50 = p50_sub["p50_qty"].to_numpy(dtype=np.float64)
        else:
            daily_p50 = np.zeros(7, dtype=np.float64)
            if p50_sub is not None:
                d_map = dict(zip(pd.to_datetime(p50_sub["date"]), p50_sub["p50_qty"].astype(float)))
                for h, dt in enumerate(dates):
                    daily_p50[h] = d_map.get(dt, 0.0)

        b_sub = batches_grp.get(key3)
        if b_sub is not None and not b_sub.empty:
            init_qtys = b_sub["available_to_use_qty"].to_numpy(dtype=np.float64)
            init_exp_offs = (b_sub["exp_ts"] - start_ts).dt.days.to_numpy(dtype=int)
        else:
            init_qtys = np.zeros(0, dtype=np.float64)
            init_exp_offs = np.zeros(0, dtype=int)

        po_offs: list[tuple[int, float]] = []
        for exp_str, is_od, rem_q in po_eta_map.get(key3, []):
            eta_ts = start_ts if is_od == 1 else max(start_ts, pd.Timestamp(exp_str))
            po_offs.append((int((eta_ts - start_ts).days), rem_q))

        replay = _replay_baseline_ss_deterministic(
            origin_ts=origin_ts,
            dates=dates,
            daily_p50=daily_p50,
            init_qtys=init_qtys,
            init_exp_offs=init_exp_offs,
            decision_po_arr_offs=po_offs,
            shelf_life=sl,
            primary_si=primary_si[(oid, iid)],
            ss_days=ss_days,
            target_cycle_days=cyc_days,
        )
        if replay["triggered"] and replay["arrival_date"] != "":
            later_arr_ts = pd.Timestamp(replay["arrival_date"])
            flag_later_order = (earliest_so_ts is None) or (later_arr_ts <= earliest_so_ts)
        else:
            flag_later_order = False

        # Assign mutually exclusive category in strict priority order: a, b, c, OTHER
        if flag_urgent:
            cat = "URGENT"
        elif flag_delayed_pipeline:
            cat = "DELAYED_PIPELINE"
        elif flag_later_order:
            cat = "LATER_ORDER_EXPECTED"
        else:
            cat = "OTHER"

        escalate = cat in ("URGENT", "DELAYED_PIPELINE")
        rows.append(
            {
                "origin": origin,
                "outlet_id": oid,
                "ingredient_id": iid,
                "ingredient_name": str(r.ingredient_name),
                "unit": str(r.unit),
                "risk_class": str(r.risk_class),
                "stockout_prob_horizon": round(float(r.stockout_prob_horizon), 4),
                "expected_shortage_qty": round(float(r.expected_shortage_qty), 4),
                "expected_shortage_before_arrival": round(short_before_arr, 4),
                "earliest_likely_stockout_date": earliest_so_str,
                "min_supplier_lead_days": lt_min,
                "earliest_possible_order_arrival": earliest_possible_arr_ts.strftime("%Y-%m-%d"),
                "overdue_po_count": overdue_po_cnt,
                "flag_urgent": int(flag_urgent),
                "flag_delayed_pipeline": int(flag_delayed_pipeline),
                "flag_later_order_in_time": int(flag_later_order),
                "later_order_triggered": int(replay["triggered"]),
                "later_order_trigger_date": replay["trigger_day_date"],
                "later_order_arrival_date": replay["arrival_date"],
                "triage_category": cat,
                "escalate": int(escalate),
                "recommended_qty_invented": "NONE",
            }
        )

    triage_df = pd.DataFrame(rows)
    if not triage_df.empty:
        triage_df = triage_df.sort_values(
            ["escalate", "expected_shortage_before_arrival", "expected_shortage_qty", "stockout_prob_horizon"],
            ascending=[False, False, False, False],
        ).reset_index(drop=True)

    escalation_df = (
        triage_df.loc[triage_df["escalate"] == 1]
        .sort_values(
            ["expected_shortage_before_arrival", "expected_shortage_qty", "stockout_prob_horizon"],
            ascending=[False, False, False],
        )
        .reset_index(drop=True)
        if not triage_df.empty
        else pd.DataFrame(columns=triage_df.columns)
    )
    if not escalation_df.empty:
        escalation_df.insert(0, "escalation_rank", np.arange(1, len(escalation_df) + 1))

    # Counts per origin date and overall
    by_origin: dict[str, dict[str, int]] = {}
    for orig in config.FORECAST_ORIGINS:
        sub = triage_df.loc[triage_df["origin"] == orig] if not triage_df.empty else pd.DataFrame()
        vc = sub["triage_category"].value_counts().to_dict() if not sub.empty else {}
        by_origin[orig] = {c: int(vc.get(c, 0)) for c in CATEGORY_PRIORITY}
        by_origin[orig]["total_unrecommended"] = int(len(sub))
        by_origin[orig]["escalated_a_plus_b"] = by_origin[orig]["URGENT"] + by_origin[orig]["DELAYED_PIPELINE"]

    totals_vc = triage_df["triage_category"].value_counts().to_dict() if not triage_df.empty else {}
    totals = {c: int(totals_vc.get(c, 0)) for c in CATEGORY_PRIORITY}
    totals["total_unrecommended"] = int(len(triage_df))
    totals["escalated_a_plus_b"] = totals["URGENT"] + totals["DELAYED_PIPELINE"]

    # Overlap diagnostics (raw flags before priority dedup)
    overlaps = {}
    if not triage_df.empty:
        overlaps = {
            "raw_urgent_true": int(triage_df["flag_urgent"].sum()),
            "raw_delayed_pipeline_true": int(triage_df["flag_delayed_pipeline"].sum()),
            "raw_later_order_true": int(triage_df["flag_later_order_in_time"].sum()),
            "both_urgent_and_delayed": int(((triage_df["flag_urgent"] == 1) & (triage_df["flag_delayed_pipeline"] == 1)).sum()),
            "both_urgent_and_later": int(((triage_df["flag_urgent"] == 1) & (triage_df["flag_later_order_in_time"] == 1)).sum()),
            "both_delayed_and_later": int(((triage_df["flag_delayed_pipeline"] == 1) & (triage_df["flag_later_order_in_time"] == 1)).sum()),
        }

    summary = {
        "dataset": dataset,
        "total_critical_high_items": total_crit_high,
        "covered_by_baseline_day0": total_crit_high - int(len(triage_df)),
        "unrecommended_critical_high": int(len(triage_df)),
        "totals": totals,
        "by_origin": by_origin,
        "raw_flag_overlaps": overlaps,
        "priority_order": list(CATEGORY_PRIORITY),
        "notes": [
            "DELAYED_PIPELINE uses ONLY is_overdue from pending_purchase_orders_v3_warmup.csv (zero actual arrival data).",
            "LATER_ORDER_EXPECTED replays frozen baseline_sS rolling logic on forecast p50 demand only.",
            "Escalation list contains ONLY URGENT (a) and DELAYED_PIPELINE (b), ranked by expected_shortage_before_arrival.",
            "No order quantities are invented.",
            "Unmitigated risk on synthetic historical backtest (uses realized weather, so results are optimistic).",
        ],
    }

    if write_outputs:
        triage_df.to_csv(config.PROCESSED_DATA_DIR / f"triage_v3_{dataset}.csv", index=False)
        escalation_df.to_csv(config.PROCESSED_DATA_DIR / f"triage_escalation_v3_{dataset}.csv", index=False)
        write_json(summary, config.PROCESSED_DATA_DIR / f"triage_summary_v3_{dataset}.json")
        logger.info(
            "Triage v3 (%s): %d crit/high (%d covered day-0, %d unrec) -> %s",
            dataset, total_crit_high, summary["covered_by_baseline_day0"], len(triage_df), totals,
        )

    return triage_df, escalation_df, summary


if __name__ == "__main__":
    _, esc, summ = run_triage_v3(dataset="warmup", write_outputs=True)
    print(f"=== TRIAGE V3 (WARMUP) ===")
    print(f"Total critical/high: {summ['total_critical_high_items']} | day-0 covered: {summ['covered_by_baseline_day0']} | unrecommended: {summ['unrecommended_critical_high']}")
    print("Totals:", summ["totals"])
    print("Overlaps (raw flags):", summ["raw_flag_overlaps"])
    print("\nBy origin:")
    print(pd.DataFrame(summ["by_origin"]).T.to_string())
    print("\nTop 10 escalated (a + b):")
    if not esc.empty:
        cols = ["escalation_rank", "origin", "outlet_id", "ingredient_id", "triage_category", "expected_shortage_before_arrival", "expected_shortage_qty", "earliest_likely_stockout_date", "min_supplier_lead_days", "overdue_po_count"]
        print(esc[cols].head(10).to_string(index=False))
