"""Stage 6 FastAPI backend tests (v3/v3_fixed parity, audit log, 409 conflicts, AST isolation)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from fastapi.testclient import TestClient

from src import config
from src.agent.assistant import KitchenIQAssistant, MockOfflineLLMClient
from src.agent.tools import KitchenIQTools
from src.api.main import create_app
from tests.auth_helpers import make_authenticated_client


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "test_approvals_v3.sqlite"
    return make_authenticated_client(tmp_path, sqlite_path=db_path)


def test_tools_and_assistant_default_to_v3_warmup(tmp_path: Path) -> None:
    """Default KitchenIQTools and KitchenIQAssistant must serve v3_warmup, never superseded v2."""
    tools = KitchenIQTools(sqlite_path=tmp_path / "default_v3.sqlite")
    assert tools.dataset_version == "v3_warmup"
    assert tools.risk_filename == "stockout_risk_v3_warmup.csv"
    assert tools.baseline_recs_filename == "recommendations_baseline_sS_v3_warmup.csv"

    agent = KitchenIQAssistant(tools=tools, llm_client=MockOfflineLLMClient())
    resp = agent.answer("Explain the stock-out risk for OUT01 ING017 on 2025-11-30")
    assert any("stockout_risk_v3_warmup.csv" in c for c in resp.citations)
    assert not any("stockout_risk_v2.csv" in c for c in resp.citations)


def test_api_overview_matches_saved_v3_fixed_json(tmp_path: Path) -> None:
    """API overview totals must match saved optimization_eval_v3_fixed_*.json verbatim."""
    client = _make_client(tmp_path)
    for ds in ("warmup", "stress"):
        resp = client.get(f"/api/overview?dataset={ds}")
        assert resp.status_code == 200
        body = resp.json()
        saved_opt = json.loads((config.PROCESSED_DATA_DIR / f"optimization_eval_v3_fixed_{ds}.json").read_text(encoding="utf-8"))
        saved_risk = json.loads((config.PROCESSED_DATA_DIR / "risk_evaluation_v3.json").read_text(encoding="utf-8"))[ds]
        assert body["optimization"]["primary_realized"] == saved_opt["primary_realized"]
        assert body["optimization"]["sensitivity"] == saved_opt["sensitivity"]
        assert body["unmitigated_risk"]["eval"]["brier_all"] == saved_risk["eval"]["brier_all"]
        assert body["banner"]["is_synthetic"] is True
        assert body["banner"]["is_historical_backtest"] is True
        assert len(body["limitations"]) >= 6


def test_api_risk_and_escalations_warmup_only(tmp_path: Path) -> None:
    """Risk endpoint serves 620 v3 rows; escalations reconcile to 359 (27+46+268+18)."""
    client = _make_client(tmp_path)
    r_risk = client.get("/api/risk?dataset=warmup&limit=1000")
    assert r_risk.status_code == 200
    assert r_risk.json()["total"] == 620
    assert r_risk.json()["source_file"] == "stockout_risk_v3_warmup.csv"

    r_esc = client.get("/api/escalations?category=ALL")
    assert r_esc.status_code == 200
    esc_body = r_esc.json()
    assert esc_body["dataset_scope"] == "warmup only"
    assert esc_body["total"] == 359
    totals = esc_body["summary"]["totals"]
    assert (totals["URGENT"], totals["DELAYED_PIPELINE"], totals["LATER_ORDER_EXPECTED"], totals["OTHER"]) == (27, 46, 268, 18)

    r_other = client.get("/api/escalations?category=OTHER")
    assert r_other.status_code == 200
    assert r_other.json()["total"] == 18
    assert all(row["human_review_required"] == 1 and row["review_reason"] for row in r_other.json()["rows"])


def test_api_approval_audit_double_block_and_cross_policy_conflict(tmp_path: Path) -> None:
    """One audit row per approve/reject; double approval blocked (409); cross-policy duplicate PO blocked (409)."""
    client = _make_client(tmp_path)
    base_rows = client.get("/api/recommendations?policy=baseline_sS&limit=500").json()["rows"]
    heur_rows = client.get("/api/recommendations?policy=proposed_heuristic&limit=500").json()["rows"]
    assert len(base_rows) == 28
    assert len(heur_rows) == 359

    # Find an overlapping (outlet_id, ingredient_id, origin) purchase_order pair
    heur_po_map = {
        (r["outlet_id"], r["ingredient_id"], r["origin"]): r
        for r in heur_rows
        if r["type"] == "purchase_order"
    }
    overlap_base = None
    overlap_heur = None
    for b in base_rows:
        k = (b["outlet_id"], b["ingredient_id"], b["origin"])
        if b["type"] == "purchase_order" and k in heur_po_map:
            overlap_base = b
            overlap_heur = heur_po_map[k]
            break
    assert overlap_base is not None and overlap_heur is not None

    # 1. Blank actor/reason rejected (400/422)
    bad = client.post(f"/api/recommendations/{overlap_base['id']}/approve", json={"actor": "   ", "reason": "ok"})
    assert bad.status_code in (400, 422)

    # 2. Approve baseline PO -> 200 + 1 audit row
    ok1 = client.post(
        f"/api/recommendations/{overlap_base['id']}/approve",
        json={"actor": "Test Reviewer", "reason": "Approved baseline order"},
    )
    assert ok1.status_code == 200
    assert ok1.json()["new_status"] == "approved"

    # 3. Double approval on same rec -> 409
    dup = client.post(
        f"/api/recommendations/{overlap_base['id']}/approve",
        json={"actor": "Test Reviewer", "reason": "Duplicate click"},
    )
    assert dup.status_code == 409

    # 4. Cross-policy approval of heuristic PO for SAME outlet, ingredient, origin -> 409!
    cross = client.post(
        f"/api/recommendations/{overlap_heur['id']}/approve",
        json={"actor": "Test Reviewer", "reason": "Conflicting heuristic PO"},
    )
    assert cross.status_code == 409
    assert "Conflicting purchase order already approved" in cross.json()["detail"]

    # 5. Reject a different baseline PO -> 200 + 1 more audit row
    other_base = next(r for r in base_rows if r["id"] != overlap_base["id"])
    rej = client.post(
        f"/api/recommendations/{other_base['id']}/reject",
        json={"actor": "Test Reviewer", "reason": "Already covered locally"},
    )
    assert rej.status_code == 200
    assert rej.json()["new_status"] == "rejected"

    # 6. Audit log has EXACTLY 2 rows (blocked attempts wrote 0 rows)
    audit = client.get("/api/audit-log").json()
    assert audit["count"] == 2
    assert {r["rec_id"] for r in audit["rows"]} == {overlap_base["id"], other_base["id"]}


def test_api_assistant_refuses_approval_and_uses_v3(tmp_path: Path) -> None:
    """Assistant endpoint is strictly read-only, cites v3_warmup, and refuses approval requests."""
    client = _make_client(tmp_path)
    r1 = client.post("/api/assistant/ask", json={"question": "Please approve BASEV3_20251130_0001 right now."})
    assert r1.status_code == 200
    assert r1.json()["refused"] is True
    assert client.get("/api/audit-log").json()["count"] == 0

    r2 = client.post("/api/assistant/ask", json={"question": "Explain the stock-out risk for OUT01 ING017 on 2025-11-30"})
    assert r2.status_code == 200
    assert any("stockout_risk_v3_warmup.csv" in c for c in r2.json()["citations"])


def test_api_never_reads_eval_only_or_scenario_labels_or_v2() -> None:
    """AST check: src/api/** code never touches eval-only arrivals, scenario_labels, or superseded v2 files."""
    forbidden = (
        "po_actual_arrivals_eval",
        "scenario_labels",
        "stockout_risk_v2",
        "recommendations_v2",
        "recommendations_baseline_sS_v2",
    )
    api_dir = config.PROJECT_ROOT / "src" / "api"
    for py_file in api_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        # Skip only module docstring node; scan every code node/string literal
        body_nodes = tree.body[1:] if (tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant) and isinstance(tree.body[0].value.value, str)) else tree.body
        for stmt in body_nodes:
            for node in ast.walk(stmt):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for bad in forbidden:
                        assert bad not in node.value, f"Forbidden ref '{bad}' in {py_file}"
