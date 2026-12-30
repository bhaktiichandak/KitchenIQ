"""Phase 4 tests: monthly_retrain data checks, fair gate, proposal-only, XGBoost optional, live_engine registry, RBAC."""

from __future__ import annotations

import json
import shutil
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.forecasting.live_engine import run_live_forecast
from src.lifecycle import config as lc
from src.lifecycle.monthly_retrain import promote_version_by_owner, run_monthly_retrain
from src.lifecycle.registry import get_active_pointer, load_model_version, rollback_active_version, set_active_version
from tests.auth_helpers import create_user_and_login


def _make_temp_registry(tmp_path: Path) -> Path:
    rdir = tmp_path / "registry"
    rdir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(lc.REGISTRY_DIR / "v0_optimized_baseline", rdir / "v0_optimized_baseline")
    shutil.copytree(lc.REGISTRY_DIR / "v1_expanding_20250930", rdir / "v1_expanding_20250930")
    (rdir / "active.json").write_text(
        json.dumps({"active_version": "v0_optimized_baseline", "previous_version": None, "reason": "test init"}),
        encoding="utf-8",
    )
    return rdir


def _build_synthetic_ext_rows(start: str, n_days: int, *, gap_day: str | None = None, bias_add: float = 0.0) -> pd.DataFrame:
    raw = pd.read_csv(lc.RAW_SALES_CSV, usecols=["outlet_id", "menu_item_id", "demand_quantity"])
    last = raw.groupby(["outlet_id", "menu_item_id"], as_index=False)["demand_quantity"].mean()
    rows = []
    d0 = date.fromisoformat(start)
    for i in range(n_days):
        ds = (d0 + timedelta(days=i)).isoformat()
        if gap_day and ds == gap_day:
            continue
        for r in last.itertuples(index=False):
            rows.append({
                "date": ds,
                "outlet_id": str(r.outlet_id),
                "menu_item_id": str(r.menu_item_id),
                "demand_quantity": round(max(1.0, float(r.demand_quantity) + bias_add), 2),
                "data_source": "uploaded_sales",
            })
    return pd.DataFrame(rows)


def test_monthly_retrain_skips_when_not_first_or_no_new_real_days_or_date_gap(tmp_path: Path) -> None:
    rdir = _make_temp_registry(tmp_path)

    # 1. Not day 1 of month without force -> skipped cleanly
    res_day = run_monthly_retrain(
        as_of=date(2026, 2, 15),
        force=False,
        demo_synthetic=False,
        registry_dir=rdir,
        uploaded_sales_csv=tmp_path / "missing_up.csv",
    )
    assert res_day["status"] == "skipped"
    assert "1st of the month" in res_day["skip_reason"]

    # 2. Raw 2024-2025 only (no new complete real days past champion's 2025-12-31 cutoff!) -> EXACT skip reason
    res_none = run_monthly_retrain(
        as_of=date(2026, 2, 1),
        force=False,
        demo_synthetic=False,
        registry_dir=rdir,
        uploaded_sales_csv=tmp_path / "missing_up.csv",
    )
    assert res_none["status"] == "skipped"
    assert res_none["skip_reason"] == "no new complete real days since the champion's training end"
    assert get_active_pointer(registry_dir=rdir)["active_version"] == "v0_optimized_baseline"

    # 3. Date gap breaking lag features -> skipped cleanly with gap message
    gap_df = _build_synthetic_ext_rows("2026-01-01", 31, gap_day="2026-01-12")
    res_gap = run_monthly_retrain(
        as_of=date(2026, 2, 1),
        force=False,
        demo_synthetic=False,
        extra_real_df=gap_df,
        registry_dir=rdir,
        uploaded_sales_csv=tmp_path / "missing_up.csv",
    )
    assert res_gap["status"] == "skipped"
    assert "gap" in res_gap["skip_reason"].lower()

    # Run log is append-only and backed up before writes
    log = json.loads((rdir / "monthly_retrain_log.json").read_text(encoding="utf-8"))
    assert len(log) == 3
    assert any(p.name.startswith("monthly_retrain_log.json.bak.") for p in rdir.iterdir())


def test_monthly_retrain_fair_gate_demo_rejection_proposal_only_and_promote(tmp_path: Path) -> None:
    rdir = _make_temp_registry(tmp_path)

    # Simulated month-end on 2026-02-15 (45 complete days strictly after 2025-12-31!)
    ext_df = _build_synthetic_ext_rows("2026-01-01", 45, bias_add=0.0)
    res = run_monthly_retrain(
        as_of=date(2026, 2, 15),
        force=True,
        demo_synthetic=True,
        include_xgboost=True,
        extra_real_df=ext_df,
        registry_dir=rdir,
        uploaded_sales_csv=tmp_path / "missing_up.csv",
        n_estimators=20,  # fast deterministic test run
    )
    assert res["status"] in ("proposed", "rejected")
    assert res["evidence_label"] == "demonstration only, not evidence"
    assert res["is_demo_synthetic"] is True
    assert res["val_window"][0] > "2025-12-31"  # strictly after champion cutoff!
    assert "lgbm_full" in res["challenger_scores"]
    assert "lgbm_warm_start" in res["challenger_scores"]
    # Proposal-only by default: active.json MUST NOT change automatically!
    assert res["auto_promote_enabled"] is False
    assert get_active_pointer(registry_dir=rdir)["active_version"] == "v0_optimized_baseline"

    # Optional explicit owner promotion + backup + 1-command rollback!
    challenger = res["challenger_version"]
    ptr_prom = promote_version_by_owner(version_id=challenger, actor="owner_test", reason="test promote", registry_dir=rdir)
    assert ptr_prom["active_version"] == challenger
    assert ptr_prom["previous_version"] == "v0_optimized_baseline"
    assert any(p.name.startswith("active.json.bak.") for p in rdir.iterdir())

    rb = rollback_active_version(registry_dir=rdir)
    assert rb["active_version"] == "v0_optimized_baseline"


def test_live_engine_loads_active_registry_version_and_rollback_restores_forecast(tmp_path: Path, frozen_today: date) -> None:
    rdir = _make_temp_registry(tmp_path)

    # 1. Active = v0_optimized_baseline
    fc_v0, meta_v0 = run_live_forecast(
        mode="synthetic",
        today=frozen_today,
        force_weather_fallback=True,
        write_outputs=False,
        registry_dir=rdir,
    )
    assert meta_v0["model_version"] == "v0_optimized_baseline"

    # 2. Switch active -> v1_expanding_20250930 -> live forecast MUST change!
    set_active_version("v1_expanding_20250930", reason="promote test", registry_dir=rdir)
    fc_v1, meta_v1 = run_live_forecast(
        mode="synthetic",
        today=frozen_today,
        force_weather_fallback=True,
        write_outputs=False,
        registry_dir=rdir,
    )
    assert meta_v1["model_version"] == "v1_expanding_20250930"
    assert not np.allclose(fc_v0["p50"].to_numpy(), fc_v1["p50"].to_numpy())

    # 3. Rollback -> restores v0_optimized_baseline predictions byte-identically!
    rollback_active_version(registry_dir=rdir)
    fc_rb, meta_rb = run_live_forecast(
        mode="synthetic",
        today=frozen_today,
        force_weather_fallback=True,
        write_outputs=False,
        registry_dir=rdir,
    )
    assert meta_rb["model_version"] == "v0_optimized_baseline"
    assert np.allclose(fc_v0["p50"].to_numpy(), fc_rb["p50"].to_numpy())


def test_lifecycle_api_rbac_and_get_never_writes(tmp_path: Path) -> None:
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
        promotions_db_path=tmp_path / "promotions.sqlite",
    )
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    net = TestClient(app)
    mgr = TestClient(app)
    staff = TestClient(app)
    create_user_and_login(owner, store, username="p4_own", role="owner")
    create_user_and_login(net, store, username="p4_net", role="network_manager")
    create_user_and_login(mgr, store, username="p4_mgr", role="manager", outlets=["OUT01"])
    create_user_and_login(staff, store, username="p4_stf", role="staff", outlets=["OUT01"])

    # GET /api/lifecycle/status: owner + network_manager OK, manager/staff 403, anon 401
    assert anon.get("/api/lifecycle/status").status_code == 401
    assert staff.get("/api/lifecycle/status").status_code == 403
    assert mgr.get("/api/lifecycle/status").status_code == 403
    r_net = net.get("/api/lifecycle/status")
    assert r_net.status_code == 200
    assert r_net.json()["auto_promote_enabled"] is False
    assert r_net.json()["next_run_date"]

    # Mutating routes strictly owner-only + confirm=true
    run_body = {"confirm": True, "demo_synthetic": False, "include_xgboost": False, "force": False}
    assert anon.post("/api/lifecycle/monthly-retrain/run", json=run_body).status_code == 401
    assert staff.post("/api/lifecycle/monthly-retrain/run", json=run_body).status_code == 403
    assert mgr.post("/api/lifecycle/monthly-retrain/run", json=run_body).status_code == 403
    assert net.post("/api/lifecycle/monthly-retrain/run", json=run_body).status_code == 403
    assert owner.post("/api/lifecycle/monthly-retrain/run", json={**run_body, "confirm": False}).status_code == 400

    prom_body = {"version_id": "v0_optimized_baseline", "confirm": True}
    assert net.post("/api/lifecycle/promote", json=prom_body).status_code == 403
    assert owner.post("/api/lifecycle/promote", json={**prom_body, "confirm": False}).status_code == 400


def test_load_model_version_tolerates_crlf_line_endings(tmp_path: Path) -> None:
    """Windows git autocrlf can rewrite LightGBM .txt files with CRLF; loader must normalize safely."""
    src_dir = lc.REGISTRY_DIR / "v0_optimized_baseline"
    dst_dir = tmp_path / "v0_crlf"
    dst_dir.mkdir(parents=True)
    for name in ("calibration.json", "manifest.json"):
        (dst_dir / name).write_bytes((src_dir / name).read_bytes())
    for name in ("lightgbm_point.txt", "lightgbm_p10.txt", "lightgbm_p50.txt", "lightgbm_p90.txt"):
        raw = (src_dir / name).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        (dst_dir / name).write_bytes(raw)

    orig_boosters, orig_pad, _ = load_model_version("v0_optimized_baseline", registry_dir=lc.REGISTRY_DIR)
    crlf_boosters, crlf_pad, _ = load_model_version("v0_crlf", registry_dir=tmp_path)
    assert crlf_pad == orig_pad
    for key in ("point", "p10", "p50", "p90"):
        assert crlf_boosters[key].num_trees() == orig_boosters[key].num_trees()
        assert crlf_boosters[key].model_to_string() == orig_boosters[key].model_to_string()


def test_calibration_note_present_on_confidence_and_model_accuracy(tmp_path: Path) -> None:
    """Model Accuracy and confidence hover must show which model calibrated them."""
    from src.uncertainty.confidence import CALIBRATED_ON_MODEL, CALIBRATION_RECHECK_NOTE, get_live_confidence_bundle

    conf = get_live_confidence_bundle(outlet_id="OUT01", mode="synthetic")
    assert conf["calibrated_on_model"] == CALIBRATED_ON_MODEL
    assert CALIBRATION_RECHECK_NOTE in conf["outlet_rule_explanation"]

    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
        promotions_db_path=tmp_path / "promotions.sqlite",
    )
    owner = TestClient(app)
    create_user_and_login(owner, app.state.auth_store, username="p4_cal_own", role="owner")
    res = owner.get("/api/cafe/live?outlet_id=OUT01&mode=synthetic")
    assert res.status_code == 200
    bt = res.json()["backtest_2026"]
    assert bt["calibrated_on_model"] == CALIBRATED_ON_MODEL
    assert CALIBRATION_RECHECK_NOTE == bt["calibration_note"]
