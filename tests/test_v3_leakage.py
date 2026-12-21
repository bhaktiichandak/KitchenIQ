"""Option B (v3) anti-leakage, single-delay-draw, eval-only assertion, and triage tests."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src import config
from src.agent.triage_v3 import CATEGORY_PRIORITY, run_triage_v3
from src.inventory.risk_v3 import OVERDUE_DELAY_ASSUMPTIONS, run_risk_v3, sample_decision_time_arrivals_v3
from src.inventory.snapshot_v3 import FORBIDDEN_DECISION_COLUMNS, build_v3_snapshot
from src.io_utils import read_csv_safe
from src.optimization.run_v3 import build_v3_baseline_day0_recs, generate_v3_heuristic_recs

SRC_ROOT = config.PROJECT_ROOT / "src"


def test_v3_snapshot_decision_schema_and_eval_assertions() -> None:
    """Decision-time v3 POs exclude future columns; eval-only arrivals are strictly > origin."""
    for ds in ("warmup", "stress"):
        audit = build_v3_snapshot(ds, write_outputs=False)
        assert audit["future_procurement_date_violations"] == 0
        assert audit["future_order_date_violations"] == 0
        assert audit["actual_arrival_le_origin_violations"] == 0
        dec_cols = set(audit["decision_columns"])
        assert not (FORBIDDEN_DECISION_COLUMNS & dec_cols)
        assert {"is_overdue", "is_partially_delivered", "remaining_qty", "expected_delivery_date"} <= dec_cols
        eval_cols = set(audit["eval_only_columns"])
        assert {"actual_arrival_date", "actual_remaining_delivered_qty", "actual_total_delivered_qty", "is_eval_only"} <= eval_cols


def test_v3_snapshot_csv_eval_only_strictly_after_origin() -> None:
    """If v3 CSVs are generated, every eval-only actual_arrival_date > snapshot_origin."""
    for ds in ("warmup", "stress"):
        ep = config.SIMULATED_DATA_DIR / f"po_actual_arrivals_eval_v3_{ds}.csv"
        pp = config.SIMULATED_DATA_DIR / f"pending_purchase_orders_v3_{ds}.csv"
        if not ep.exists() or not pp.exists():
            pytest.skip("v3 snapshot CSVs not yet generated")
        eval_df = read_csv_safe(ep)
        dec_df = read_csv_safe(pp)
        assert not (FORBIDDEN_DECISION_COLUMNS & set(dec_df.columns))
        assert (pd.to_datetime(eval_df["actual_arrival_date"]) > pd.to_datetime(eval_df["snapshot_origin"])).all()
        assert (eval_df["actual_remaining_delivered_qty"].astype(float) >= 0.0).all()
        assert (eval_df["actual_total_delivered_qty"].astype(float) >= eval_df["actual_remaining_delivered_qty"].astype(float)).all()


def test_sample_decision_time_arrivals_single_delay_draw_future_only() -> None:
    """Overdue POs sample ONE delay draw from configured range, strictly >= origin+1d, and partial fill separately."""
    origin = "2025-11-30"
    dates = list(pd.date_range("2025-12-01", periods=7, freq="D"))
    decision_pos = pd.DataFrame([
        {
            "po_id": "TEST_OD",
            "snapshot_origin": origin,
            "supplier_id": "SUP01",
            "outlet_id": "OUT01",
            "ingredient_id": "ING001",
            "expected_delivery_date": "2025-11-29",
            "remaining_qty": 100.0,
            "is_overdue": 1,
        }
    ])
    supplier_items = pd.DataFrame([
        {
            "supplier_id": "SUP01",
            "outlet_id": "OUT01",
            "ingredient_id": "ING001",
            "lead_time_days_sd": 2.0,
            "reliability": 0.0,  # forces partial-fill path check without adding second delay!
        }
    ])
    # With reliability=0.0, an old double-draw bug would push arrivals past [0, 3]!
    low_d, high_d = OVERDUE_DELAY_ASSUMPTIONS["baseline"]
    arr = sample_decision_time_arrivals_v3(
        decision_pos,
        supplier_items,
        origin=origin,
        dates=dates,
        outlet_ids=["OUT01"],
        ingredient_ids=["ING001"],
        n_sims=500,
        rng=np.random.default_rng(42),
        overdue_delay_range=(low_d, high_d),
    )
    assert arr.shape == (500, 7, 1, 1)
    # Every sim MUST arrive strictly within [low_d, high_d] — NO extra reliability delay added!
    assert np.all(arr[:, high_d + 1 :, 0, 0] == 0.0)
    # Every sim receives exactly one positive arrival in [low_d, high_d]
    assert np.all((arr[:, low_d : high_d + 1, 0, 0] > 0.0).sum(axis=1) == 1)
    # Partial fill quantity draw is independent (some < 100.0 and some == 100.0)
    totals = arr.sum(axis=(1, 2, 3))
    assert np.any(totals < 100.0)
    assert np.any(totals == 100.0)


def test_perturbation_actual_dates_and_quantities_do_not_change_v3_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutating BOTH actual_arrival_date AND actual_remaining_delivered_qty leaves v3 risk & recs byte-identical."""
    for ds in ("warmup",):
        ep = config.SIMULATED_DATA_DIR / f"po_actual_arrivals_eval_v3_{ds}.csv"
        if not ep.exists():
            pytest.skip("v3 snapshot CSVs not yet generated")

        # Baseline run
        r1, _, _ = run_risk_v3(dataset=ds, overdue_assumption="baseline", n_sims=50, seed=7, write_outputs=False)
        h1, _, _ = generate_v3_heuristic_recs(dataset=ds, risk_df=r1, write_outputs=False)
        b1 = build_v3_baseline_day0_recs(dataset=ds, risk_df=r1, write_outputs=False)

        # Mutate BOTH dates (+10d) AND quantities (0.01x) in a temp eval-only file and redirect read_csv_safe
        orig_bytes = ep.read_bytes()
        mut_df = read_csv_safe(ep)
        mut_df["actual_arrival_date"] = (pd.to_datetime(mut_df["actual_arrival_date"]) + pd.Timedelta(days=10)).dt.strftime("%Y-%m-%d")
        mut_df["actual_remaining_delivered_qty"] = mut_df["actual_remaining_delivered_qty"].astype(float) * 0.01
        mut_df["actual_total_delivered_qty"] = mut_df["actual_total_delivered_qty"].astype(float) * 0.01
        mut_path = tmp_path / ep.name
        mut_df.to_csv(mut_path, index=False)

        real_read = read_csv_safe

        def _intercept(path: str | Path, *args, **kwargs):
            p = Path(path)
            if "po_actual_arrivals_eval_v3_" in p.name:
                return real_read(mut_path, *args, **kwargs)
            return real_read(path, *args, **kwargs)

        monkeypatch.setattr("src.io_utils.read_csv_safe", _intercept)
        monkeypatch.setattr("src.inventory.risk_v3.read_csv_safe", _intercept)
        monkeypatch.setattr("src.optimization.engine.read_csv_safe", _intercept)
        monkeypatch.setattr("src.optimization.run_v3.read_csv_safe", _intercept)

        r2, _, _ = run_risk_v3(dataset=ds, overdue_assumption="baseline", n_sims=50, seed=7, write_outputs=False)
        h2, _, _ = generate_v3_heuristic_recs(dataset=ds, risk_df=r2, write_outputs=False)
        b2 = build_v3_baseline_day0_recs(dataset=ds, risk_df=r2, write_outputs=False)

        assert ep.read_bytes() == orig_bytes  # source file untouched
        pd.testing.assert_frame_equal(r1, r2)
        assert [x.model_dump() for x in h1] == [x.model_dump() for x in h2]
        assert [x.model_dump() for x in b1] == [x.model_dump() for x in b2]


def test_triage_v3_isolation_and_mutually_exclusive_priority() -> None:
    """triage_v3 counts overlaps once in order a, b, c, OTHER and escalates only a and b."""
    src_text = (SRC_ROOT / "agent" / "triage_v3.py").read_text(encoding="utf-8")
    # Static check: triage_v3 never touches eval-only arrivals or scenario_labels
    tree = ast.parse(src_text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.lower()
            assert "po_actual_arrivals_eval" not in val
            assert "scenario_labels" not in val
            assert "scheduled_deliveries" not in val

    rp = config.PROCESSED_DATA_DIR / "stockout_risk_v3_warmup.csv"
    if not rp.exists():
        pytest.skip("v3 risk CSV not yet generated")
    triage_df, esc_df, summ = run_triage_v3(dataset="warmup", write_outputs=False)
    assert summ["total_critical_high_items"] == summ["covered_by_baseline_day0"] + len(triage_df)
    assert set(triage_df["triage_category"].unique()).issubset(set(CATEGORY_PRIORITY))
    assert sum(summ["totals"][c] for c in CATEGORY_PRIORITY) == len(triage_df)
    # Escalation ONLY contains a (URGENT) and b (DELAYED_PIPELINE)
    assert set(esc_df["triage_category"].unique()).issubset({"URGENT", "DELAYED_PIPELINE"})
    assert len(esc_df) == summ["totals"]["URGENT"] + summ["totals"]["DELAYED_PIPELINE"]
    assert (esc_df["recommended_qty_invented"] == "NONE").all()
    # Priority rule: any row with flag_urgent==1 must be URGENT; any row with flag_urgent==0 & flag_delayed_pipeline==1 must be DELAYED_PIPELINE
    assert (triage_df.loc[triage_df["flag_urgent"] == 1, "triage_category"] == "URGENT").all()
    assert (triage_df.loc[(triage_df["flag_urgent"] == 0) & (triage_df["flag_delayed_pipeline"] == 1), "triage_category"] == "DELAYED_PIPELINE").all()


def test_only_eval_and_snapshot_reference_eval_only_arrivals() -> None:
    """No risk decision, optimization decision, or agent code reads po_actual_arrivals_eval_v3_*."""
    allowed_files = {
        SRC_ROOT / "inventory" / "snapshot_v3.py",
        SRC_ROOT / "inventory" / "risk_v3.py",       # strictly inside evaluate_risk_v3_against_eval_only
        SRC_ROOT / "optimization" / "run_v3.py",     # strictly inside evaluate_v3_policies
        SRC_ROOT / "optimization" / "evaluate_v3.py",  # strictly inside evaluate_v3_fixed (eval-only realized replay)
    }
    for py_file in SRC_ROOT.rglob("*.py"):
        if py_file in allowed_files:
            continue
        text = py_file.read_text(encoding="utf-8")
        assert "po_actual_arrivals_eval" not in text, f"Forbidden eval-only ref in {py_file}"

    # Verify inside risk_v3.py, run_v3.py, and evaluate_v3.py it ONLY appears inside eval functions
    for p, allowed_fns in [
        (SRC_ROOT / "inventory" / "risk_v3.py", {"evaluate_risk_v3_against_eval_only"}),
        (SRC_ROOT / "optimization" / "run_v3.py", {"evaluate_v3_policies"}),
        (SRC_ROOT / "optimization" / "evaluate_v3.py", {"evaluate_v3_fixed", "_eval_arrivals_to_po_records"}),
    ]:
        full_src = p.read_text(encoding="utf-8")
        tree = ast.parse(full_src)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name not in allowed_fns:
                src_seg = ast.get_source_segment(full_src, node) or ""
                assert "po_actual_arrivals_eval" not in src_seg, f"Eval-only table leaked into {p.name}:{node.name}"
