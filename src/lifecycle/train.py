r"""CLI retraining command supporting expanding and rolling windows + conformal recalibration.

Usage:
    .\venv\Scripts\python.exe -m src.lifecycle.train --window-type expanding --train-end 2025-09-30 --val-end 2025-11-30
    .\venv\Scripts\python.exe -m src.lifecycle.train --window-type rolling --rolling-days 365 --train-end 2025-09-30 --val-end 2025-11-30
"""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from src.lifecycle import config as lc
from src.lifecycle.features import (
    apply_conformal_padding,
    compute_metrics,
    fit_conformal_padding,
    fit_quantile_bundle,
    load_base_features,
    predict_raw_quantiles,
    sha256_file,
)
from src.lifecycle.gate import apply_gate_decision
from src.lifecycle.registry import get_active_pointer, load_model_version, save_model_version, set_active_version


def train_and_register_version(
    *,
    window_type: str = "expanding",
    train_end: str = "2025-09-30",
    val_end: str = "2025-11-30",
    rolling_days: int = 365,
    include_time_index: bool = True,
    version_id: str | None = None,
    registry_dir: Path = lc.REGISTRY_DIR,
    apply_gate: bool = True,
) -> dict[str, Any]:
    df, cat_cols, num_cols, _ = load_base_features()
    data_hash = sha256_file(lc.FORECAST_FEATURES_CSV)
    feature_cols = cat_cols + [c for c in num_cols if include_time_index or c != "time_index"]

    if window_type == "rolling":
        t_start = (date.fromisoformat(train_end) - timedelta(days=int(rolling_days) - 1)).isoformat()
    else:
        t_start = str(df["date"].min())

    train_df = df.loc[(df["date"] >= t_start) & (df["date"] <= train_end)].copy()
    val_df = df.loc[(df["date"] > train_end) & (df["date"] <= val_end)].copy()
    if train_df.empty or val_df.empty:
        raise ValueError(f"Empty split for window {t_start}..{train_end} / val ..{val_end}.")

    models = fit_quantile_bundle(train_df, feature_cols, cat_cols)
    vp10, vp50, vp90 = predict_raw_quantiles(models, val_df, feature_cols)
    pad = fit_conformal_padding(val_df["demand_quantity"].to_numpy(), vp10, vp90)
    cp10, cp50, cp90 = apply_conformal_padding(vp10, vp50, vp90, pad)
    val_metrics = compute_metrics(val_df["demand_quantity"].to_numpy(), cp50, cp10, cp90)

    vid = version_id or f"v_{window_type}_{train_end.replace('-', '')}_{'ti' if include_time_index else 'noti'}"
    manifest = {
        "window_type": window_type,
        "rolling_days": int(rolling_days) if window_type == "rolling" else None,
        "train_start": t_start,
        "train_end": train_end,
        "val_end": val_end,
        "train_rows": int(len(train_df)),
        "val_rows": int(len(val_df)),
        "include_time_index": bool(include_time_index),
        "feature_count": len(feature_cols),
        "features": feature_cols,
        "data_sha256": data_hash,
        "padding_units": pad,
        "val_metrics": val_metrics,
        "note": "Real raw 2024-2025 data only. Earlier hyperparameter tuning used all of 2024-2025; only strategy comparisons on same data are meaningful.",
    }
    save_model_version(version_id=vid, models=models, padding_units=pad, manifest=manifest, registry_dir=registry_dir)

    ptr = get_active_pointer(registry_dir=registry_dir)
    gate_res = None
    if not ptr.get("active_version"):
        set_active_version(vid, reason="Initial champion registered", registry_dir=registry_dir)
    elif apply_gate:
        _, _, champ_manifest = load_model_version(str(ptr["active_version"]), registry_dir=registry_dir)
        gate_res = apply_gate_decision(
            challenger_version_id=vid,
            champion_metrics=champ_manifest["val_metrics"],
            challenger_metrics=val_metrics,
            registry_dir=registry_dir,
        )

    return {"version_id": vid, "manifest": manifest, "gate_decision": gate_res}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train and version a KitchenIQ LightGBM quantile bundle")
    parser.add_argument("--window-type", choices=["expanding", "rolling"], default="expanding")
    parser.add_argument("--rolling-days", type=int, default=365)
    parser.add_argument("--train-end", default="2025-09-30")
    parser.add_argument("--val-end", default="2025-11-30")
    parser.add_argument("--no-time-index", action="store_true")
    parser.add_argument("--version-id", default="")
    args = parser.parse_args(argv)
    out = train_and_register_version(
        window_type=args.window_type,
        rolling_days=args.rolling_days,
        train_end=args.train_end,
        val_end=args.val_end,
        include_time_index=not args.no_time_index,
        version_id=args.version_id or None,
    )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
