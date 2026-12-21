"""Unit, reproducibility, conservation, validation, and anti-leakage tests for Stage 3b (v2)."""

from __future__ import annotations

import hashlib

import pandas as pd

from src import config
from src.io_utils import read_csv_safe
from src.inventory.validate import validate_simulation_tables
from src.inventory.warmup import run_warmup_simulation

_V2_DYNAMIC_TABLES = (
    "inventory_batches",
    "pending_purchase_orders",
    "scheduled_deliveries",
    "scenario_labels",
    "warmup_conservation_v2",
)


def _hash_dynamic(tables: dict[str, pd.DataFrame]) -> dict[str, str]:
    return {
        k: hashlib.sha256(tables[k].to_csv(index=False).encode("utf-8")).hexdigest()
        for k in _V2_DYNAMIC_TABLES
    }


def test_warmup_v2_reproducibility_same_seed_identical() -> None:
    """Same seed produces byte-identical warm-up v2 tables."""
    t1, r1 = run_warmup_simulation(seed=42, write_outputs=False)
    t2, r2 = run_warmup_simulation(seed=42, write_outputs=False)
    assert r1["all_passed"] and r2["all_passed"]
    assert _hash_dynamic(t1) == _hash_dynamic(t2)


def test_warmup_v2_different_seed_differs() -> None:
    """Different seed changes warm-up v2 outputs."""
    t42, _ = run_warmup_simulation(seed=42, write_outputs=False)
    t99, _ = run_warmup_simulation(seed=99, write_outputs=False)
    assert _hash_dynamic(t42)["inventory_batches"] != _hash_dynamic(t99)["inventory_batches"]


def test_saved_v2_passes_all_28_validation_rules_and_conservation() -> None:
    """Saved v2 CSVs pass all 28 validation rules and exact warm-up conservation."""
    tables = {
        "outlets": read_csv_safe(config.SIMULATED_DATA_DIR / "outlets.csv"),
        "ingredients": read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv"),
        "storage_capacity": read_csv_safe(config.SIMULATED_DATA_DIR / "storage_capacity.csv"),
        "suppliers": read_csv_safe(config.SIMULATED_DATA_DIR / "suppliers.csv"),
        "supplier_items": read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv"),
        "transfer_costs": read_csv_safe(config.SIMULATED_DATA_DIR / "transfer_costs.csv"),
        "policy_parameters": read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv"),
        "inventory_batches": read_csv_safe(config.SIMULATED_DATA_DIR / "inventory_batches_v2.csv"),
        "pending_purchase_orders": read_csv_safe(config.SIMULATED_DATA_DIR / "pending_purchase_orders_v2.csv"),
        "scheduled_deliveries": read_csv_safe(config.SIMULATED_DATA_DIR / "scheduled_deliveries_v2.csv"),
        "scenario_labels": read_csv_safe(config.SIMULATED_DATA_DIR / "scenario_labels_v2.csv"),
    }
    report = validate_simulation_tables(tables)
    assert report["all_passed"], f"Failed: {[c for c in report['checks'] if not c['passed']]}"

    audit = read_csv_safe(config.SIMULATED_DATA_DIR / "warmup_conservation_v2.csv")
    assert len(audit) == 620
    assert audit["conservation_error"].max() < 1e-9
    assert (audit["end_physical"] >= 0.0).all()
    assert (audit["unmet_total"] >= 0.0).all()


def test_warmup_v2_anti_leakage_post_origin_perturbation(monkeypatch) -> None:
    """Perturbing raw_sales demand strictly AFTER origin must NOT change opening state."""
    import src.inventory.warmup as warmup_mod

    origin = "2025-11-30"
    base_tables, _ = run_warmup_simulation(seed=42, origins=(origin,), write_outputs=False)

    orig_read = warmup_mod.read_csv_safe

    def _perturbed_read(path, *args, **kwargs):
        df = orig_read(path, *args, **kwargs)
        if str(path).endswith("restaurant_sales.csv"):
            df = df.copy()
            mask = pd.to_datetime(df["date"]) > pd.Timestamp(origin)
            df.loc[mask, "demand_quantity"] = df.loc[mask, "demand_quantity"] * 100 + 999
        return df

    monkeypatch.setattr(warmup_mod, "read_csv_safe", _perturbed_read)
    pert_tables, _ = run_warmup_simulation(seed=42, origins=(origin,), write_outputs=False)

    assert _hash_dynamic(base_tables) == _hash_dynamic(pert_tables)
