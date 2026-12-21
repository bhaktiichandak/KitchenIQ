"""Stage 3c (Option B): Leakage-free v3 snapshots separating decision-time vs eval-only PO data.

NEVER overwrites v1 (``stress_test_v1``) or v2 (``warmup_v2``) tables.

Creates for both datasets (``warmup`` from v2, ``stress`` from v1):
  - Decision/risk-visible tables (NO ``scheduled_date``, NO ``delay_days``, NO future ``status='delayed'``):
      * ``pending_purchase_orders_v3_{dataset}.csv``
      * ``inventory_batches_v3_{dataset}.csv`` (exact copy for provenance)
  - Evaluation-only tables (NEVER read by risk, optimization, or agent code):
      * ``po_actual_arrivals_eval_v3_{dataset}.csv``
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json

logger = get_logger("kitcheniq.snapshot_v3")

DECISION_PO_COLUMNS: list[str] = [
    "po_id",
    "snapshot_origin",
    "supplier_id",
    "outlet_id",
    "ingredient_id",
    "order_date",
    "expected_delivery_date",
    "ordered_qty",
    "delivered_qty",
    "remaining_qty",
    "unit",
    "unit_price",
    "total_cost",
    "pack_size",
    "min_order_qty",
    "is_overdue",
    "is_partially_delivered",
    "is_synthetic",
]

FORBIDDEN_DECISION_COLUMNS: frozenset[str] = frozenset(
    {"scheduled_date", "delay_days", "actual_arrival_date", "actual_delay_days", "status", "delivery_status"}
)


def build_v3_snapshot(dataset: str, *, write_outputs: bool = True) -> dict[str, Any]:
    """Create strictly separated decision-time and eval-only v3 tables for one dataset."""
    if dataset == "warmup":
        suffix_in = "_v2"
    elif dataset == "stress":
        suffix_in = ""
    else:
        raise ValueError(f"Unknown dataset '{dataset}'. Expected 'warmup' or 'stress'.")

    out_dir = config.SIMULATED_DATA_DIR
    batches = read_csv_safe(out_dir / f"inventory_batches{suffix_in}.csv")
    pos = read_csv_safe(out_dir / f"pending_purchase_orders{suffix_in}.csv")
    deliv = read_csv_safe(out_dir / f"scheduled_deliveries{suffix_in}.csv")

    # Audit opening batches for future procurement_date
    future_proc = int((pd.to_datetime(batches["procurement_date"]) > pd.to_datetime(batches["snapshot_origin"])).sum())
    if future_proc > 0:
        raise AssertionError(f"AUDIT FAIL ({dataset}): {future_proc} batches have procurement_date > snapshot_origin")

    # Audit PO order_date
    future_ord = int((pd.to_datetime(pos["order_date"]) > pd.to_datetime(pos["snapshot_origin"])).sum())
    if future_ord > 0:
        raise AssertionError(f"AUDIT FAIL ({dataset}): {future_ord} POs have order_date > snapshot_origin")

    # Build eval-only actual arrival table by joining stored realized scheduled_date/expected_qty
    merged = pos.merge(
        deliv[["po_id", "scheduled_date", "expected_qty", "delay_days", "delivery_status"]],
        on="po_id",
        how="inner",
        validate="one_to_one",
    )
    if len(merged) != len(pos):
        raise AssertionError(f"AUDIT FAIL ({dataset}): PO/delivery 1:1 join mismatch ({len(merged)} vs {len(pos)})")

    origin_ts = pd.to_datetime(merged["snapshot_origin"])
    actual_arr_ts = pd.to_datetime(merged["scheduled_date"])
    exp_ts = pd.to_datetime(merged["expected_delivery_date"])

    # STRICT ASSERT: report violations instead of silently clipping!
    bad_arrival_mask = actual_arr_ts <= origin_ts
    n_bad_arr = int(bad_arrival_mask.sum())
    if n_bad_arr > 0:
        examples = merged.loc[bad_arrival_mask, ["po_id", "snapshot_origin", "scheduled_date"]].head(5).to_dict("records")
        raise AssertionError(
            f"AUDIT FAIL ({dataset}): {n_bad_arr} POs have actual_arrival_date <= snapshot_origin! Examples: {examples}"
        )

    eval_arrivals = pd.DataFrame({
        "po_id": merged["po_id"],
        "snapshot_origin": merged["snapshot_origin"],
        "supplier_id": merged["supplier_id"],
        "outlet_id": merged["outlet_id"],
        "ingredient_id": merged["ingredient_id"],
        "expected_delivery_date": merged["expected_delivery_date"],
        "actual_arrival_date": merged["scheduled_date"],
        "actual_delay_days": (actual_arr_ts - exp_ts).dt.days.astype(int),
        "actual_remaining_delivered_qty": merged["expected_qty"].astype(float),
        "actual_total_delivered_qty": (merged["delivered_qty"].astype(float) + merged["expected_qty"].astype(float)),
        "source_status_legacy": merged["status"],
        "is_eval_only": 1,
    })

    # Build decision/risk-visible PO table (STRICTLY knowable at snapshot_origin)
    decision_pos = pd.DataFrame({
        "po_id": pos["po_id"],
        "snapshot_origin": pos["snapshot_origin"],
        "supplier_id": pos["supplier_id"],
        "outlet_id": pos["outlet_id"],
        "ingredient_id": pos["ingredient_id"],
        "order_date": pos["order_date"],
        "expected_delivery_date": pos["expected_delivery_date"],
        "ordered_qty": pos["ordered_qty"].astype(float),
        "delivered_qty": pos["delivered_qty"].astype(float),
        "remaining_qty": pos["remaining_qty"].astype(float),
        "unit": pos["unit"],
        "unit_price": pos["unit_price"].astype(float),
        "total_cost": pos["total_cost"].astype(float),
        "pack_size": pos["pack_size"].astype(float),
        "min_order_qty": pos["min_order_qty"].astype(float),
        "is_overdue": (
            (pd.to_datetime(pos["expected_delivery_date"]) <= pd.to_datetime(pos["snapshot_origin"]))
            & (pos["remaining_qty"].astype(float) > 0.0)
        ).astype(int),
        "is_partially_delivered": (pos["delivered_qty"].astype(float) > 0.0).astype(int),
        "is_synthetic": 1,
    })[DECISION_PO_COLUMNS]

    forbidden_present = FORBIDDEN_DECISION_COLUMNS & set(decision_pos.columns)
    if forbidden_present:
        raise AssertionError(f"Forbidden future columns present in decision_pos: {forbidden_present}")

    audit_info = {
        "dataset": dataset,
        "source_suffix": suffix_in or "v1",
        "batches_rows": int(len(batches)),
        "po_rows": int(len(decision_pos)),
        "future_procurement_date_violations": future_proc,
        "future_order_date_violations": future_ord,
        "actual_arrival_le_origin_violations": n_bad_arr,
        "overdue_count_knowable_at_origin": int(decision_pos["is_overdue"].sum()),
        "not_yet_due_count": int((decision_pos["is_overdue"] == 0).sum()),
        "partially_delivered_count": int(decision_pos["is_partially_delivered"].sum()),
        "legacy_delayed_with_expected_after_origin": int(
            ((merged["status"] == "delayed") & (exp_ts > origin_ts)).sum()
        ),
        "legacy_mislabelled_on_time_but_overdue": int(
            ((merged["status"] == "on_time") & (exp_ts <= origin_ts)).sum()
        ),
        "decision_columns": list(decision_pos.columns),
        "eval_only_columns": list(eval_arrivals.columns),
    }

    if write_outputs:
        b_name = f"inventory_batches_v3_{dataset}"
        p_name = f"pending_purchase_orders_v3_{dataset}"
        e_name = f"po_actual_arrivals_eval_v3_{dataset}"

        batches.to_csv(out_dir / f"{b_name}.csv", index=False)
        decision_pos.to_csv(out_dir / f"{p_name}.csv", index=False)
        eval_arrivals.to_csv(out_dir / f"{e_name}.csv", index=False)

        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            batches.to_sql(b_name, conn, if_exists="replace", index=False)
            decision_pos.to_sql(p_name, conn, if_exists="replace", index=False)
            eval_arrivals.to_sql(e_name, conn, if_exists="replace", index=False)
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{p_name}_oi ON {p_name} (snapshot_origin, outlet_id, ingredient_id);")
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{e_name}_po ON {e_name} (po_id);")
            conn.commit()

        audit_info["sha256"] = {
            b_name: hashlib.sha256((out_dir / f"{b_name}.csv").read_bytes()).hexdigest(),
            p_name: hashlib.sha256((out_dir / f"{p_name}.csv").read_bytes()).hexdigest(),
            e_name: hashlib.sha256((out_dir / f"{e_name}.csv").read_bytes()).hexdigest(),
        }
        logger.info(
            "Built v3 snapshot (%s): %d POs (%d overdue, %d not-yet-due), 0 audit violations",
            dataset, len(decision_pos), audit_info["overdue_count_knowable_at_origin"], audit_info["not_yet_due_count"],
        )

    return audit_info


def run_all_v3_snapshots() -> dict[str, Any]:
    """Build v3 snapshots for both warmup and stress datasets and save audit JSON."""
    res = {
        "warmup": build_v3_snapshot("warmup", write_outputs=True),
        "stress": build_v3_snapshot("stress", write_outputs=True),
    }
    write_json(res, config.SIMULATED_DATA_DIR / "snapshot_v3_audit.json")
    return res


if __name__ == "__main__":
    out = run_all_v3_snapshots()
    for k, v in out.items():
        print(f"=== {k.upper()} ===")
        for field_k, field_v in v.items():
            if field_k not in ("sha256", "decision_columns", "eval_only_columns"):
                print(f"  {field_k}: {field_v}")
