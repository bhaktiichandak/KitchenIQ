"""Causality and consistent in-transit accounting tests for ``evaluate_v3.py``."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.optimization.evaluate_v3 import simulate_policy_paths_causal_v3


def _make_fixture(po_arr_off: int, po_actual_qty: float, po_dec_rem_qty: float = 40.0):
    origin = "2025-11-30"
    dates = list(pd.date_range("2025-12-01", periods=7, freq="D"))
    outlet_ids = ["OUT01"]
    ingredient_ids = ["ING001"]
    ing_meta = pd.DataFrame([{
        "ingredient_id": "ING001",
        "ingredient_name": "Test Item",
        "unit": "kg",
        "shelf_life_days": 14,
        "default_unit_cost": 100.0,
        "perishability_class": "low",
    }])
    batches = pd.DataFrame([{
        "snapshot_origin": origin,
        "outlet_id": "OUT01",
        "ingredient_id": "ING001",
        "batch_id": "B1",
        "available_to_use_qty": 15.0,
        "expiry_date": "2025-12-15",
    }])
    supplier_items = pd.DataFrame([{
        "supplier_id": "SUP01",
        "outlet_id": "OUT01",
        "ingredient_id": "ING001",
        "unit_price": 100.0,
        "lead_time_days_mean": 2.0,
        "lead_time_days_sd": 0.0,
        "reliability": 1.0,
        "pack_size": 5.0,
        "min_order_qty": 5.0,
        "max_supply_capacity": 500.0,
    }])
    policy_map = {"safety_stock_days_low_perish": 2.0}
    demand = np.full((1, 7, 1, 1), 10.0, dtype=np.float64)
    p50_daily = np.full((7, 1, 1), 10.0, dtype=np.float64)
    pre_pos = [{
        "po_id": "PO_TEST_1",
        "outlet_id": "OUT01",
        "ingredient_id": "ING001",
        "decision_remaining_qty": po_dec_rem_qty,
        "arr_offs": np.array([po_arr_off], dtype=int),
        "delivered_qtys": np.array([po_actual_qty], dtype=np.float64),
    }]
    crn_j = {("OUT01", "ING001"): np.zeros(1, dtype=int)}
    crn_u = {("OUT01", "ING001"): np.zeros(1, dtype=bool)}
    crn_e = {("OUT01", "ING001"): np.zeros(1, dtype=int)}
    return dict(
        origin=origin,
        dates=dates,
        outlet_ids=outlet_ids,
        ingredient_ids=ingredient_ids,
        ing_meta=ing_meta,
        opening_batches=batches,
        demand_paths=demand,
        pre_origin_po_records=pre_pos,
        supplier_items=supplier_items,
        policy_map=policy_map,
        recs_origin=[],
        penalties={"ING001": 200.0},
        base_p50_ing_daily=p50_daily,
        crn_po_jitters=crn_j,
        crn_po_unrel=crn_u,
        crn_po_extra_delay=crn_e,
        record_orders=True,
    )


@pytest.mark.parametrize("cutoff_day_d", [0, 1, 2, 3, 4, 5, 6])
def test_changing_arrival_after_day_d_does_not_change_orders_on_or_before_d(cutoff_day_d: int) -> None:
    """Changing an arrival date AND quantity strictly after day d leaves all orders on days <= d identical."""
    # Base: PO arrives on day d + 1 with 40.0 kg
    f_base = _make_fixture(po_arr_off=cutoff_day_d + 1, po_actual_qty=40.0, po_dec_rem_qty=40.0)
    # Perturbed: PO pushed to day d + 6 (often past horizon!) with partial qty 3.0 kg
    f_pert = _make_fixture(po_arr_off=cutoff_day_d + 6, po_actual_qty=3.0, po_dec_rem_qty=40.0)

    r_base = simulate_policy_paths_causal_v3(policy="baseline_sS", **f_base)
    r_pert = simulate_policy_paths_causal_v3(policy="baseline_sS", **f_pert)

    orders_base = {o["day_h"]: o["sim0_qty"] for o in r_base["placed_orders"] if o["day_h"] <= cutoff_day_d}
    orders_pert = {o["day_h"]: o["sim0_qty"] for o in r_pert["placed_orders"] if o["day_h"] <= cutoff_day_d}
    assert orders_base == orders_pert


def test_post_day7_pre_origin_po_included_consistently_in_intransit_and_on_order() -> None:
    """Pre-origin PO arriving at day 9 (past day 7) is credited equally to all 3 policies and seen in baseline on_order."""
    # With 15 kg opening stock, 10 kg/day demand, s = 10*(2+2) = 40 kg:
    # A 40 kg pre-origin PO arriving on day 9 keeps day-0 IP = (15-10) + 40 = 45 > 40 -> NO spurious day-0 order!
    f_late = _make_fixture(po_arr_off=9, po_actual_qty=30.0, po_dec_rem_qty=40.0)
    res_dn = simulate_policy_paths_causal_v3(policy="do_nothing", **f_late)
    res_bs = simulate_policy_paths_causal_v3(policy="baseline_sS", **f_late)
    res_ph = simulate_policy_paths_causal_v3(policy="proposed_heuristic", **f_late)

    # Day-0 order must NOT trigger because decision-time remaining_qty (40 kg) is in on_order_now!
    day0_orders = [o for o in res_bs["placed_orders"] if o["day_h"] == 0]
    assert day0_orders == []

    # All 3 policies credit the exact same pre-origin post-day-7 actual qty (30.0 * 100 = 3000 INR)
    assert res_dn["in_transit_credit_inr"] == pytest.approx(3000.0)
    assert res_ph["in_transit_credit_inr"] == pytest.approx(3000.0)
    assert res_bs["in_transit_credit_inr"] >= 3000.0  # includes 3000 INR pre-origin + any dynamic in-transit
