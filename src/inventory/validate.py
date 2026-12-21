"""Validation suite for Stage 2 synthetic inventory and supplier simulation tables.

Every rule reports exact violation counts rather than silently masking or dropping bad rows.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.inventory import sim_config as sc


def _is_multiple(values: pd.Series, step: pd.Series, tol: float = 1e-6) -> pd.Series:
    ratio = values / step
    return (ratio - ratio.round()).abs() <= tol


def validate_simulation_tables(
    tables: dict[str, pd.DataFrame],
    *,
    expected_probs: dict[str, float] = sc.SCENARIO_PROBABILITIES,
    mix_tolerance: float = sc.SCENARIO_MIX_TOLERANCE,
) -> dict[str, object]:
    """Run all Stage 2 structural, business, capacity, and scenario-mix validation rules.

    Returns a dictionary summarizing every rule, violation count, and overall pass flag.
    """
    violations: list[dict[str, object]] = []

    def check(name: str, count: int, detail: str = "") -> None:
        violations.append({"rule": name, "violations": int(count), "passed": count == 0, "detail": detail})

    outlets = tables["outlets"]
    ingredients = tables["ingredients"]
    storage_cap = tables["storage_capacity"]
    suppliers = tables["suppliers"]
    supplier_items = tables["supplier_items"]
    transfer_costs = tables["transfer_costs"]
    policy_params = tables["policy_parameters"]
    batches = tables["inventory_batches"]
    pos = tables["pending_purchase_orders"]
    deliveries = tables["scheduled_deliveries"]
    labels = tables["scenario_labels"]

    # 1. Non-negative quantities & cost checks
    check(
        "batches_non_negative_qty",
        int(
            (
                batches[["available_qty", "reserved_qty", "available_to_use_qty", "reorder_point", "safety_stock", "wastage_qty"]]
                < 0
            )
            .any(axis=1)
            .sum()
        ),
    )
    check(
        "batches_available_to_use_identity",
        int(
            (
                (batches["available_qty"] - batches["reserved_qty"] - batches["available_to_use_qty"]).abs()
                > 1e-6
            ).sum()
        ),
    )
    check(
        "batches_reserved_le_available",
        int((batches["reserved_qty"] > batches["available_qty"] + 1e-6).sum()),
    )

    # 2. Expiry strictly after procurement
    proc_dt = pd.to_datetime(batches["procurement_date"])
    exp_dt = pd.to_datetime(batches["expiry_date"])
    check("batches_expiry_after_procurement", int((exp_dt <= proc_dt).sum()))

    # 3. Duplicate primary keys
    check("pk_ingredients", int(ingredients.duplicated(["ingredient_id"]).sum()))
    check("pk_outlets", int(outlets.duplicated(["outlet_id"]).sum()))
    check(
        "pk_inventory_batches",
        int(batches.duplicated(["snapshot_origin", "outlet_id", "ingredient_id", "batch_id"]).sum()),
    )
    check(
        "pk_supplier_items",
        int(supplier_items.duplicated(["supplier_id", "outlet_id", "ingredient_id"]).sum()),
    )
    check("pk_pending_pos", int(pos.duplicated(["po_id"]).sum()))
    check("pk_scheduled_deliveries", int(deliveries.duplicated(["delivery_id"]).sum()))
    check("pk_transfer_costs", int(transfer_costs.duplicated(["from_outlet_id", "to_outlet_id"]).sum()))
    check("pk_policy_parameters", int(policy_params.duplicated(["param_name"]).sum()))
    check(
        "pk_scenario_labels",
        int(labels.duplicated(["snapshot_origin", "outlet_id", "ingredient_id"]).sum()),
    )

    # 4. Every (outlet, ingredient) has >= 1 supplier; single-source vs multi-source mix exists
    expected_oi = {
        (o, i)
        for o in outlets["outlet_id"].tolist()
        for i in ingredients["ingredient_id"].tolist()
    }
    covered_oi = set(zip(supplier_items["outlet_id"], supplier_items["ingredient_id"]))
    missing_oi = expected_oi - covered_oi
    check(
        "every_outlet_ingredient_has_supplier",
        len(missing_oi),
        f"missing={sorted(missing_oi)[:5]}" if missing_oi else "155/155 covered",
    )

    sup_count_by_ing = supplier_items.groupby("ingredient_id")["supplier_id"].nunique()
    n_multi = int((sup_count_by_ing >= 2).sum())
    n_single = int((sup_count_by_ing == 1).sum())
    check(
        "supplier_diversity_multi_and_single",
        0 if (n_multi > n_single and n_single >= 1) else 1,
        f"multi_source={n_multi}, single_source={n_single}",
    )

    # 5. Purchase order pack-size, MOQ, remaining qty, and non-negativity
    if not pos.empty:
        check(
            "po_non_negative_qty",
            int((pos[["ordered_qty", "delivered_qty", "remaining_qty", "total_cost"]] < 0).any(axis=1).sum()),
        )
        check(
            "po_remaining_identity",
            int(((pos["ordered_qty"] - pos["delivered_qty"] - pos["remaining_qty"]).abs() > 1e-6).sum()),
        )
        check(
            "po_ordered_ge_moq",
            int((pos["ordered_qty"] + 1e-6 < pos["min_order_qty"]).sum()),
        )
        check(
            "po_ordered_pack_multiple",
            int((~_is_multiple(pos["ordered_qty"], pos["pack_size"])).sum()),
        )
        partial = pos.loc[pos["status"] == "partially_delivered"]
        bad_partial = int(((partial["delivered_qty"] <= 0) | (partial["delivered_qty"] >= partial["ordered_qty"])).sum())
        check("po_partial_delivery_bounds", bad_partial, f"partial_pos={len(partial)}")
        check(
            "po_status_mix_present",
            0 if {"on_time", "delayed", "partially_delivered"}.issubset(set(pos["status"])) else 1,
            str(pos["status"].value_counts().to_dict()),
        )
    else:
        check("po_non_empty", 1, "pending_purchase_orders is empty")

    # 6. Scheduled deliveries reference valid POs and positive quantities
    if not deliveries.empty:
        orphan_deliv = int((~deliveries["po_id"].isin(set(pos["po_id"]))).sum())
        check("deliveries_valid_po_fk", orphan_deliv)
        check("deliveries_positive_qty", int((deliveries["expected_qty"] <= 0).sum()))

    # 7. Storage capacity check per (snapshot_origin, outlet_id, storage_category)
    stock_by_cat = (
        batches.groupby(["snapshot_origin", "outlet_id", "storage_category"], as_index=False)["available_qty"]
        .sum()
        .rename(columns={"available_qty": "total_available_qty"})
    )
    cap_cmp = stock_by_cat.merge(
        storage_cap[["outlet_id", "storage_category", "max_capacity_qty"]],
        on=["outlet_id", "storage_category"],
        how="left",
        validate="many_to_one",
    )
    cap_viol = cap_cmp.loc[
        cap_cmp["max_capacity_qty"].isna() | (cap_cmp["total_available_qty"] > cap_cmp["max_capacity_qty"] + 1e-6)
    ]
    cap_detail = (
        f"max_utilization={float((cap_cmp['total_available_qty'] / cap_cmp['max_capacity_qty']).max()):.3f}"
        if not cap_cmp.empty and cap_cmp["max_capacity_qty"].notna().all()
        else "missing capacity"
    )
    check("storage_category_capacity", len(cap_viol), cap_detail)

    # 8. Transfer cost completeness (all directed pairs, no self-loops)
    expected_pairs = len(outlets) * (len(outlets) - 1)
    check(
        "transfer_pairs_complete",
        abs(len(transfer_costs) - expected_pairs),
        f"expected={expected_pairs}, actual={len(transfer_costs)}",
    )
    check(
        "transfer_no_self_loops",
        int((transfer_costs["from_outlet_id"] == transfer_costs["to_outlet_id"]).sum()),
    )

    # 9. Scenario mix within configured tolerance (overall)
    mix = labels["scenario_type"].value_counts(normalize=True).to_dict()
    mix_viol = 0
    mix_notes = []
    for s_type, target_p in expected_probs.items():
        actual_p = float(mix.get(s_type, 0.0))
        diff = abs(actual_p - target_p)
        mix_notes.append(f"{s_type}={actual_p:.3f}(target={target_p:.2f})")
        if diff > mix_tolerance:
            mix_viol += 1
    check("scenario_mix_within_tolerance", mix_viol, ", ".join(mix_notes))

    # 10. Verify supplier reliability bounds
    check(
        "supplier_reliability_bounds",
        int(((suppliers["reliability"] <= 0) | (suppliers["reliability"] > 1)).sum()),
    )

    all_passed = all(v["passed"] for v in violations)
    total_violations = sum(int(v["violations"]) for v in violations)
    return {
        "all_passed": all_passed,
        "total_rules": len(violations),
        "failed_rules": sum(0 if v["passed"] else 1 for v in violations),
        "total_violations": total_violations,
        "checks": violations,
        "scenario_counts_overall": {k: int(v) for k, v in labels["scenario_type"].value_counts().to_dict().items()},
        "scenario_shares_overall": {k: round(float(v), 4) for k, v in mix.items()},
        "max_capacity_utilization": (
            float((cap_cmp["total_available_qty"] / cap_cmp["max_capacity_qty"]).max())
            if not cap_cmp.empty and cap_cmp["max_capacity_qty"].notna().all()
            else float("nan")
        ),
    }
