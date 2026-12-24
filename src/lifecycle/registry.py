r"""Versioned model registry under models/registry/ with conformal calibration & 1-command rollback.

Never overwrites ``models/optimized/``.

Usage:
    .\venv\Scripts\python.exe -m src.lifecycle.registry list
    .\venv\Scripts\python.exe -m src.lifecycle.registry rollback
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import lightgbm as lgb

from src.lifecycle import config as lc


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_model_version(
    *,
    version_id: str,
    models: dict[str, lgb.LGBMRegressor],
    padding_units: float,
    manifest: dict[str, Any],
    registry_dir: Path = lc.REGISTRY_DIR,
) -> Path:
    vdir = Path(registry_dir) / version_id
    vdir.mkdir(parents=True, exist_ok=True)
    for label in ("p10", "p50", "p90"):
        models[label].booster_.save_model(str(vdir / f"lightgbm_{label}.txt"))
    cal = {
        "padding_units": float(padding_units),
        "target_coverage": lc.TARGET_COVERAGE,
        "method": "sort quantiles then widen bounds and clip lower at zero",
        "fitted_at_utc": _now_utc(),
    }
    (vdir / "calibration.json").write_text(json.dumps(cal, indent=2), encoding="utf-8")
    full_manifest = {
        "version_id": version_id,
        "saved_at_utc": _now_utc(),
        **manifest,
    }
    (vdir / "manifest.json").write_text(json.dumps(full_manifest, indent=2), encoding="utf-8")
    return vdir


def load_model_version(version_id: str, *, registry_dir: Path = lc.REGISTRY_DIR) -> tuple[dict[str, lgb.Booster], float, dict[str, Any]]:
    vdir = Path(registry_dir) / version_id
    if not vdir.exists():
        raise FileNotFoundError(f"Model version '{version_id}' not found under {registry_dir}.")
    boosters = {label: lgb.Booster(model_file=str(vdir / f"lightgbm_{label}.txt")) for label in ("p10", "p50", "p90")}
    cal = json.loads((vdir / "calibration.json").read_text(encoding="utf-8"))
    manifest = json.loads((vdir / "manifest.json").read_text(encoding="utf-8"))
    return boosters, float(cal["padding_units"]), manifest


def get_active_pointer(*, registry_dir: Path = lc.REGISTRY_DIR) -> dict[str, Any]:
    ptr = Path(registry_dir) / "active.json"
    if not ptr.exists():
        return {"active_version": None, "previous_version": None, "updated_at_utc": None}
    return json.loads(ptr.read_text(encoding="utf-8"))


def set_active_version(version_id: str, *, reason: str = "", registry_dir: Path = lc.REGISTRY_DIR) -> dict[str, Any]:
    rdir = Path(registry_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    if not (rdir / version_id / "manifest.json").exists():
        raise FileNotFoundError(f"Cannot activate unknown version '{version_id}'.")
    cur = get_active_pointer(registry_dir=rdir)
    new_ptr = {
        "active_version": version_id,
        "previous_version": cur.get("active_version"),
        "reason": reason,
        "updated_at_utc": _now_utc(),
    }
    (rdir / "active.json").write_text(json.dumps(new_ptr, indent=2), encoding="utf-8")
    return new_ptr


def rollback_active_version(*, registry_dir: Path = lc.REGISTRY_DIR) -> dict[str, Any]:
    """Restore ``previous_version`` as active champion (never deletes either version)."""
    rdir = Path(registry_dir)
    cur = get_active_pointer(registry_dir=rdir)
    prev = cur.get("previous_version")
    if not prev:
        raise ValueError("No previous_version recorded to roll back to.")
    if not (rdir / prev / "manifest.json").exists():
        raise FileNotFoundError(f"Previous version '{prev}' is missing from {rdir}.")
    restored = {
        "active_version": prev,
        "previous_version": cur.get("active_version"),
        "reason": f"rollback from {cur.get('active_version')} to {prev}",
        "updated_at_utc": _now_utc(),
    }
    (rdir / "active.json").write_text(json.dumps(restored, indent=2), encoding="utf-8")
    return restored


def list_versions(*, registry_dir: Path = lc.REGISTRY_DIR) -> list[dict[str, Any]]:
    rdir = Path(registry_dir)
    if not rdir.exists():
        return []
    out = []
    for p in sorted(rdir.iterdir()):
        mf = p / "manifest.json"
        if p.is_dir() and mf.exists():
            out.append(json.loads(mf.read_text(encoding="utf-8")))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KitchenIQ model registry CLI")
    parser.add_argument("--registry-dir", type=Path, default=lc.REGISTRY_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("rollback")
    args = parser.parse_args(argv)
    if args.cmd == "list":
        ptr = get_active_pointer(registry_dir=args.registry_dir)
        print("Active:", ptr)
        for m in list_versions(registry_dir=args.registry_dir):
            print(f"  {m['version_id']} | {m.get('window_type')} | {m.get('train_start')}..{m.get('train_end')} | hash={str(m.get('data_sha256'))[:12]}")
        return 0
    if args.cmd == "rollback":
        print(json.dumps(rollback_active_version(registry_dir=args.registry_dir), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
