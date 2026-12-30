"""Phase 6.1 cache-safety, copy-isolation, model-reload, gzip & WAL tests."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from src import config
from src.api.main import create_app
from src.forecasting.explain_today import _EXPLAIN_MODEL_CACHE, _get_cached_explain_p50_model
from src.forecasting.live_engine import load_combined_sales_history
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.lifecycle import config as lc
from src.perf_cache import clear_perf_caches, read_csv_cached
from src.uncertainty.confidence import get_live_confidence_bundle
from tests.auth_helpers import create_user_and_login


def test_caches_return_copies_not_shared_mutable_objects() -> None:
    clear_perf_caches()
    # 1. read_csv_cached
    df1 = read_csv_cached(config.RECIPES_CSV)
    orig_val = df1.iloc[0]["qty_per_serving"]
    df1.iloc[0, df1.columns.get_loc("qty_per_serving")] = -999999.0
    df2 = read_csv_cached(config.RECIPES_CSV)
    assert df2.iloc[0]["qty_per_serving"] == orig_val

    # 2. load_combined_sales_history
    c1, p1, s1 = load_combined_sales_history(mode="synthetic")
    orig_dem = float(c1.iloc[0]["demand_quantity"])
    orig_oid = str(p1.iloc[0]["outlet_id"])
    orig_src = s1["data_source"]
    c1.iloc[0, c1.columns.get_loc("demand_quantity")] = -777.0
    p1.iloc[0, p1.columns.get_loc("outlet_id")] = "MUTATED"
    s1["data_source"] = "MUTATED"
    c2, p2, s2 = load_combined_sales_history(mode="synthetic")
    assert float(c2.iloc[0]["demand_quantity"]) == orig_dem
    assert str(p2.iloc[0]["outlet_id"]) == orig_oid
    assert s2["data_source"] == orig_src

    # 3. get_live_confidence_bundle
    b1 = get_live_confidence_bundle(outlet_id="OUT01", mode="synthetic")
    orig_lbl = b1["outlet_label"]
    b1["outlet_label"] = "MUTATED"
    b2 = get_live_confidence_bundle(outlet_id="OUT01", mode="synthetic")
    assert b2["outlet_label"] == orig_lbl


def test_write_then_read_fresh_values_and_gzip_compression(tmp_path: Path, frozen_today: date) -> None:
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
        promotions_db_path=tmp_path / "promotions.sqlite",
    )
    seed_demo_opening_count(app.state.ledger, outlet_id="OUT01", today=frozen_today)
    owner = TestClient(app)
    create_user_and_login(owner, app.state.auth_store, username="p61_own", role="owner")

    # Stock delivery immediately visible in ledger read
    before_l = owner.get("/api/ledger?outlet_id=OUT01").json()
    before_ing = next(r for r in before_l["balances"] if r["ingredient_id"] == "ING001")["estimated_stock_qty"]
    ev = owner.post(
        "/api/ledger/event",
        json={
            "event_type": "delivery",
            "event_date": frozen_today.isoformat(),
            "outlet_id": "OUT01",
            "ingredient_id": "ING001",
            "qty": 5.0,
            "expiry_date": (frozen_today.replace(year=frozen_today.year + 1)).isoformat(),
            "note": "cache safety test",
        },
    )
    assert ev.status_code == 200, ev.text
    after_l = owner.get("/api/ledger?outlet_id=OUT01").json()
    after_ing = next(r for r in after_l["balances"] if r["ingredient_id"] == "ING001")["estimated_stock_qty"]
    assert abs(after_ing - (before_ing + 5.0)) < 1e-3

    # Offer approval immediately visible
    offs = owner.get("/api/cafe/expiry-offers?outlet_id=OUT01&mode=synthetic").json()["offers"]
    oid_offer = offs[0]["offer_id"]
    assert owner.post(f"/api/cafe/expiry-offers/{oid_offer}/approve", json={"reason": "fresh"}).status_code == 200
    offs2 = owner.get("/api/cafe/expiry-offers?outlet_id=OUT01&mode=synthetic").json()["offers"]
    assert next(o for o in offs2 if o["offer_id"] == oid_offer)["status"] == "approved"

    # GZip compression active for large JSON payload (/api/intraday/noon-eval)
    rg = owner.get("/api/intraday/noon-eval", headers={"Accept-Encoding": "gzip"})
    assert rg.status_code == 200
    assert rg.headers.get("content-encoding") == "gzip"
    assert isinstance(rg.json(), dict)


def test_explain_model_cache_reloads_when_active_json_changes(tmp_path: Path, monkeypatch) -> None:
    rdir = tmp_path / "registry"
    rdir.mkdir()
    shutil.copytree(lc.REGISTRY_DIR / "v0_optimized_baseline", rdir / "v0_optimized_baseline")
    shutil.copytree(lc.REGISTRY_DIR / "v1_expanding_20250930", rdir / "v1_expanding_20250930")
    ptr_path = rdir / "active.json"
    ptr_path.write_text(json.dumps({"active_version": "v0_optimized_baseline"}), encoding="utf-8")

    monkeypatch.setattr(lc, "REGISTRY_DIR", rdir)
    monkeypatch.setattr(lc, "ACTIVE_POINTER_JSON", ptr_path)
    _EXPLAIN_MODEL_CACHE.clear()

    _m1, v1 = _get_cached_explain_p50_model()
    assert v1 == "v0_optimized_baseline"

    # Switch active.json -> cache MUST reload the new version immediately!
    ptr_path.write_text(json.dumps({"active_version": "v1_expanding_20250930", "bump": True}), encoding="utf-8")
    _m2, v2 = _get_cached_explain_p50_model()
    assert v2 == "v1_expanding_20250930"
    _EXPLAIN_MODEL_CACHE.clear()


def test_gitignore_covers_wal_and_shm_and_backup_works(tmp_path: Path) -> None:
    gi = (config.PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "*.sqlite-wal" in gi
    assert "*.sqlite-shm" in gi

    # Verify SQLite WAL + online backup preserves every row safely
    db = tmp_path / "sample.sqlite"
    bak = tmp_path / "sample_bak.sqlite"
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
        c.execute("INSERT INTO items (val) VALUES ('alpha'), ('beta')")
        c.commit()
        with sqlite3.connect(bak) as b:
            c.backup(b)
    with sqlite3.connect(bak) as b:
        rows = b.execute("SELECT val FROM items ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["alpha", "beta"]
