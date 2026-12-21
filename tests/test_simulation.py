"""Unit, reproducibility, validation, and anti-leakage tests for Stage 2 simulation."""

from __future__ import annotations

import hashlib
import sqlite3

import pandas as pd

from src import config
from src.io_utils import read_csv_safe
from src.inventory import sim_config as sc
from src.inventory.schema import SCHEMA_TABLES_ORDER
from src.inventory.simulate import compute_pre_origin_consumption, run_simulation
from src.inventory.validate import validate_simulation_tables


def _hash_tables(tables: dict[str, pd.DataFrame]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for name in SCHEMA_TABLES_ORDER:
        payload = tables[name].to_csv(index=False).encode("utf-8")
        hashes[name] = hashlib.sha256(payload).hexdigest()
    return hashes


def test_reproducibility_same_seed_identical_hashes() -> None:
    """Running simulation twice with the same seed yields byte-identical tables."""
    tables_a, report_a = run_simulation(seed=42, write_outputs=False)
    tables_b, report_b = run_simulation(seed=42, write_outputs=False)
    assert report_a["all_passed"] and report_b["all_passed"]
    assert _hash_tables(tables_a) == _hash_tables(tables_b)


def test_different_seed_produces_different_tables() -> None:
    """Changing the random seed changes simulated stochastic tables."""
    tables_42, report_42 = run_simulation(seed=42, write_outputs=False)
    tables_99, report_99 = run_simulation(seed=99, write_outputs=False)
    assert report_42["all_passed"] and report_99["all_passed"]
    h42 = _hash_tables(tables_42)
    h99 = _hash_tables(tables_99)
    assert h42["inventory_batches"] != h99["inventory_batches"]
    assert h42["scenario_labels"] != h99["scenario_labels"]
    assert h42["pending_purchase_orders"] != h99["pending_purchase_orders"]


def test_saved_outputs_pass_all_validation_rules_and_sqlite_fks() -> None:
    """Persisted CSVs and SQLite database satisfy every validation and FK rule."""
    tables = {
        name: read_csv_safe(config.SIMULATED_DATA_DIR / f"{name}.csv")
        for name in SCHEMA_TABLES_ORDER
    }
    report = validate_simulation_tables(tables)
    assert report["all_passed"], f"Validation failures: {[c for c in report['checks'] if not c['passed']]}"

    # Verify scenario mix within configured tolerance
    total = len(tables["scenario_labels"])
    assert total == 4 * config.EXPECTED_OUTLET_COUNT * config.EXPECTED_INGREDIENT_COUNT
    for stype, target_p in sc.SCENARIO_PROBABILITIES.items():
        actual_p = (tables["scenario_labels"]["scenario_type"] == stype).mean()
        assert abs(actual_p - target_p) <= sc.SCENARIO_MIX_TOLERANCE, f"{stype}: {actual_p} vs {target_p}"

    # Verify SQLite foreign keys and row counts
    with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        for name in SCHEMA_TABLES_ORDER:
            cnt = int(pd.read_sql(f'SELECT COUNT(*) AS n FROM "{name}"', conn)["n"].iloc[0])
            assert cnt == len(tables[name]), f"Row count mismatch for {name}"


def test_pre_origin_consumption_has_no_future_leakage() -> None:
    """Modifying post-origin demand must NOT affect pre-origin consumption sizing."""
    raw = read_csv_safe(
        config.RAW_SALES_CSV,
        usecols=["date", "outlet_id", "menu_item_id", "demand_quantity"],
        parse_dates=["date"],
    )
    recipes = read_csv_safe(config.RECIPES_CSV)
    origin = "2025-11-30"

    baseline = compute_pre_origin_consumption(raw, recipes, origin, lookback_days=28)

    perturbed = raw.copy()
    future_mask = perturbed["date"] > pd.Timestamp(origin)
    perturbed.loc[future_mask, "demand_quantity"] = perturbed.loc[future_mask, "demand_quantity"] * 100 + 999
    after_perturb = compute_pre_origin_consumption(perturbed, recipes, origin, lookback_days=28)

    pd.testing.assert_frame_equal(baseline, after_perturb)
