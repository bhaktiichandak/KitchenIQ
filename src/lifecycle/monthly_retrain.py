r"""Phase 4: Monthly retraining CLI with strict data checks, fair gate & proposal-only promotion.

Usage:
    .\venv\Scripts\python.exe -m src.lifecycle.monthly_retrain
    .\venv\Scripts\python.exe -m src.lifecycle.monthly_retrain --as-of 2026-12-01 --force --demo-synthetic
    .\venv\Scripts\python.exe -m src.lifecycle.registry rollback

SAFETY RULES:
- Never modifies ``models/optimized/``, ``data/raw/``, or ``data/processed/``.
- Runs only on day 1 of a month unless ``--force`` is passed.
- Validation window MUST be strictly AFTER the champion's seen-data cutoff.
- Never silently includes ``data/extended/synthetic/`` continuation rows (only when
  ``--demo-synthetic`` is explicitly set, and stamps results ``"demonstration only, not evidence"``).
- Proposal-only by default (``AUTO_PROMOTE_ENABLED = False``): owner must click Promote.
- Append-only run log (backed up before every write) and backup-before-write on ``active.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd

from src.forecasting.extend_2026 import EXTENDED_SYNTH_SALES_CSV
from src.forecasting.features import build_feature_row_batch, load_model_feature_metadata
from src.forecasting.live_engine import UPLOADED_SALES_CSV
from src.io_utils import read_csv_safe
from src.lifecycle import config as lc
from src.lifecycle.features import (
    compute_metrics,
    fit_conformal_padding,
    load_base_features,
    recompute_lag_and_rolling_causal,
    sha256_file,
)
from src.lifecycle.gate import evaluate_challenger_gate
from src.lifecycle.registry import (
    get_active_pointer,
    load_model_version,
    save_model_version,
    save_xgboost_version,
    set_active_version,
)
from src.orders.sales_progress import today_local_date


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def next_first_of_month(ref: date | None = None) -> str:
    d = ref if ref is not None else today_local_date()
    if d.month == 12:
        return date(d.year + 1, 1, 1).isoformat()
    return date(d.year, d.month + 1, 1).isoformat()


def _backup_log(log_path: Path) -> None:
    if log_path.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ%f")
        shutil.copy2(log_path, log_path.with_name(f"{log_path.name}.bak.{stamp}"))


def load_monthly_retrain_log(registry_dir: Path = lc.REGISTRY_DIR) -> list[dict[str, Any]]:
    log_path = Path(registry_dir) / "monthly_retrain_log.json"
    if not log_path.exists():
        return []
    try:
        data = json.loads(log_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _append_retrain_log(entry: dict[str, Any], registry_dir: Path = lc.REGISTRY_DIR) -> Path:
    rdir = Path(registry_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    log_path = rdir / "monthly_retrain_log.json"
    _backup_log(log_path)
    history = load_monthly_retrain_log(rdir)
    history.append(entry)
    log_path.write_text(json.dumps(history, indent=2), encoding="utf-8")
    return log_path


def _load_anomaly_dates(intraday_db_path: Path | None, cutoff_exclusive: str) -> set[tuple[str, str]]:
    if intraday_db_path is None or not Path(intraday_db_path).exists():
        return set()
    try:
        with sqlite3.connect(f"file:{intraday_db_path}?mode=ro", uri=True) as conn:
            rows = conn.execute(
                "SELECT outlet_id, sale_date FROM intraday_anomaly_logs WHERE sale_date < ?",
                (cutoff_exclusive,),
            ).fetchall()
        return {(str(r[0]).upper(), str(r[1])[:10]) for r in rows}
    except sqlite3.Error:
        return set()


def _champion_seen_cutoff(manifest: dict[str, Any]) -> str:
    """Strictly conservative cutoff: never evaluate champion on data it already saw."""
    candidates = [
        str(manifest.get("train_end") or "")[:10],
        str(manifest.get("val_end") or "")[:10],
        str(manifest.get("data_max_date_seen") or "")[:10],
    ]
    valid = [c for c in candidates if len(c) == 10]
    return max(valid) if valid else "2025-12-31"


def _check_contiguous_dates(df: pd.DataFrame) -> tuple[bool, list[str]]:
    """Verify no missing dates exist inside the combined daily range (breaks lag features)."""
    if df.empty:
        return False, ["No complete rows available."]
    dates = sorted(pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d").unique())
    expected = pd.date_range(dates[0], dates[-1], freq="D").strftime("%Y-%m-%d").tolist()
    missing = sorted(set(expected) - set(dates))
    if missing:
        return False, missing[:10]
    return True, []


def _append_extension_features(
    base_df: pd.DataFrame,
    ext_rows: pd.DataFrame,
    cat_cols: list[str],
    cat_levels: dict[str, list[str]],
    feature_cols: list[str],
) -> pd.DataFrame:
    """Build causal feature rows for dates beyond base forecast_features.csv."""
    if ext_rows.empty:
        return base_df.copy()

    df_ext = ext_rows.copy()
    df_ext["date"] = pd.to_datetime(df_ext["date"]).dt.strftime("%Y-%m-%d")
    df_ext["demand_quantity"] = pd.to_numeric(df_ext["demand_quantity"], errors="coerce").fillna(0.0)

    # Start from minimal columns needed to recompute lags & calendar features causally
    keep_cols = list(dict.fromkeys(["date", "outlet_id", "menu_item_id", "demand_quantity", "data_source", *[c for c in feature_cols if c in base_df.columns]]))
    merged_rows = []
    # For extension dates, reuse base feature metadata defaults cleanly via causal lag recompute
    base_part = base_df[[c for c in keep_cols if c in base_df.columns]].copy()
    if "data_source" not in base_part.columns:
        base_part["data_source"] = "raw_2024_2025"

    # Build minimal aligned extension frame carrying last known static attributes per (outlet, item)
    static_cols = [c for c in base_part.columns if c not in ("date", "demand_quantity", "data_source") and not c.startswith(("lag_", "rolling_", "demand_trend", "demand_ratio", "demand_cv", "recent_demand"))]
    last_static = (
        base_part.sort_values("date")
        .drop_duplicates(subset=["outlet_id", "menu_item_id"], keep="last")[static_cols]
        .copy()
    )
    ext_min = df_ext[["date", "outlet_id", "menu_item_id", "demand_quantity", "data_source"]].copy()
    ext_min["outlet_id"] = ext_min["outlet_id"].astype(str)
    ext_min["menu_item_id"] = ext_min["menu_item_id"].astype(str)
    last_static["outlet_id"] = last_static["outlet_id"].astype(str)
    last_static["menu_item_id"] = last_static["menu_item_id"].astype(str)
    ext_feat = ext_min.merge(last_static, on=["outlet_id", "menu_item_id"], how="left")

    # Overwrite date-derived & weather columns when present in extension rows
    dt_s = pd.to_datetime(ext_feat["date"])
    ext_feat["day"] = dt_s.dt.day
    ext_feat["day_of_week_num"] = dt_s.dt.day_of_week
    ext_feat["week_of_year"] = dt_s.dt.isocalendar().week.astype(int)
    ext_feat["month_num"] = dt_s.dt.month
    ext_feat["quarter"] = dt_s.dt.quarter
    ext_feat["day_of_year"] = dt_s.dt.day_of_year
    ext_feat["is_month_start"] = dt_s.dt.is_month_start.astype(int)
    ext_feat["is_month_end"] = dt_s.dt.is_month_end.astype(int)
    ext_feat["is_weekend"] = (dt_s.dt.day_of_week >= 5).astype(int)
    ext_feat["time_index"] = (dt_s - pd.Timestamp("2024-01-01")).dt.days
    ext_feat["dow_sin"] = np.sin(2.0 * np.pi * ext_feat["day_of_week_num"] / 7.0)
    ext_feat["dow_cos"] = np.cos(2.0 * np.pi * ext_feat["day_of_week_num"] / 7.0)
    ext_feat["month_sin"] = np.sin(2.0 * np.pi * ext_feat["month_num"] / 12.0)
    ext_feat["month_cos"] = np.cos(2.0 * np.pi * ext_feat["month_num"] / 12.0)
    for wc in ("temperature_c", "rainfall_mm", "humidity_pct", "regular_price", "selling_price", "discount_pct", "weather_condition", "festival_name", "is_public_holiday"):
        if wc in df_ext.columns and wc in ext_feat.columns:
            ext_feat[wc] = df_ext[wc].to_numpy()

    # Align dtypes before concat
    for c in cat_cols:
        levels = cat_levels.get(c, ["Unknown"])
        for frame in (base_part, ext_feat):
            if c in frame.columns:
                v = frame[c].astype(str)
                v = v.where(v.isin(levels), "Unknown")
                frame[c] = pd.Categorical(v, categories=levels)

    combined = pd.concat([base_part, ext_feat], ignore_index=True)
    combined = recompute_lag_and_rolling_causal(combined)
    for c in cat_cols:
        levels = cat_levels.get(c, ["Unknown"])
        if c in combined.columns:
            v = combined[c].astype(str)
            v = v.where(v.isin(levels), "Unknown")
            combined[c] = pd.Categorical(v, categories=levels)
    cat_set = set(cat_cols)
    for c in feature_cols:
        if c in combined.columns and c not in cat_set:
            combined[c] = pd.to_numeric(combined[c], errors="coerce").fillna(0.0)
    return combined


def _calibrate_bundle(models: dict[str, Any], cal_df: pd.DataFrame, feature_cols: list[str]) -> float:
    p10, _p50, p90 = _predict_lgbm_bundle(models, cal_df[feature_cols], pad=0.0)
    return float(fit_conformal_padding(cal_df["demand_quantity"].to_numpy(dtype=np.float64), p10, p90))


def _predict_lgbm_bundle(models: dict[str, Any], X: pd.DataFrame, pad: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    raw = np.column_stack([
        np.asarray(models["p10"].predict(X), dtype=np.float64),
        np.asarray(models["p50"].predict(X), dtype=np.float64),
        np.asarray(models["p90"].predict(X), dtype=np.float64),
    ])
    raw.sort(axis=1)
    p10 = np.maximum(0.0, raw[:, 0] - pad)
    p50 = np.maximum(0.0, raw[:, 1])
    p90 = np.maximum(p50, raw[:, 2] + pad)
    return p10, p50, p90


def _fit_lgbm_bundle(
    train_df: pd.DataFrame,
    feature_cols: list[str],
    cat_cols: list[str],
    *,
    init_boosters: dict[str, lgb.Booster] | None = None,
    n_estimators: int | None = None,
) -> dict[str, lgb.LGBMRegressor]:
    X = train_df[feature_cols]
    y = train_df["demand_quantity"].to_numpy(dtype=np.float64)
    cats = [c for c in cat_cols if c in feature_cols]
    params = dict(lc.LGBM_COMMON_PARAMS)
    if n_estimators is not None:
        params["n_estimators"] = int(n_estimators)
    out: dict[str, lgb.LGBMRegressor] = {}
    for label, alpha in (("p10", 0.10), ("p50", 0.50), ("p90", 0.90)):
        m = lgb.LGBMRegressor(objective="quantile", alpha=alpha, **params)
        fit_kw: dict[str, Any] = {"categorical_feature": cats}
        if init_boosters is not None and label in init_boosters:
            fit_kw["init_model"] = init_boosters[label]
        m.fit(X, y, **fit_kw)
        out[label] = m
    return out


def _try_fit_xgboost_bundle(
    train_df: pd.DataFrame,
    feature_cols: list[str],
    *,
    n_estimators: int | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        import xgboost as xgb
    except Exception as exc:
        return None, f"xgboost unavailable ({type(exc).__name__}); skipped"

    X = train_df[feature_cols]
    y = train_df["demand_quantity"].to_numpy(dtype=np.float64)
    params = dict(lc.XGB_COMMON_PARAMS)
    if n_estimators is not None:
        params["n_estimators"] = int(n_estimators)
    out: dict[str, Any] = {}
    for label, alpha in (("p10", 0.10), ("p50", 0.50), ("p90", 0.90)):
        m = xgb.XGBRegressor(objective="reg:quantileerror", quantile_alpha=alpha, **params)
        m.fit(X, y)
        out[label] = m
    return out, None


def _hash_dataframe(df: pd.DataFrame) -> str:
    cols = ["date", "outlet_id", "menu_item_id", "demand_quantity", "data_source"]
    avail = [c for c in cols if c in df.columns]
    payload = df[avail].sort_values(avail[:3]).to_csv(index=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def run_monthly_retrain(
    *,
    as_of: date | None = None,
    force: bool = False,
    demo_synthetic: bool = False,
    include_xgboost: bool = True,
    registry_dir: Path = lc.REGISTRY_DIR,
    uploaded_sales_csv: Path = UPLOADED_SALES_CSV,
    orders_db_path: Path | None = None,
    intraday_db_path: Path | None = None,
    auto_promote: bool | None = None,
    synthetic_sales_csv: Path = EXTENDED_SYNTH_SALES_CSV,
    n_estimators: int | None = None,
    extra_real_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Run (or cleanly skip) one monthly retraining cycle with strict fair gating & audit logging."""
    as_of_d = as_of if as_of is not None else today_local_date()
    as_of_s = as_of_d.isoformat()
    run_id = f"retrain_{as_of_d.strftime('%Y%m%d')}_{datetime.now(timezone.utc).strftime('%H%M%S')}"
    rdir = Path(registry_dir)
    should_auto_promote = lc.is_auto_promote_enabled() if auto_promote is None else bool(auto_promote)

    ptr = get_active_pointer(registry_dir=rdir)
    champ_ver = ptr.get("active_version")
    if not champ_ver:
        entry = {
            "run_id": run_id,
            "timestamp_utc": _now_utc(),
            "as_of_date": as_of_s,
            "status": "skipped",
            "skip_reason": "No active champion registered in models/registry/active.json.",
            "is_demo_synthetic": bool(demo_synthetic),
            "evidence_label": "demonstration only, not evidence" if demo_synthetic else "real data check",
            "next_run_date": next_first_of_month(as_of_d),
        }
        _append_retrain_log(entry, rdir)
        return entry

    # Rule 1: Run on day 1 of a month only unless --force is explicitly passed
    if as_of_d.day != 1 and not force:
        entry = {
            "run_id": run_id,
            "timestamp_utc": _now_utc(),
            "as_of_date": as_of_s,
            "champion_version": champ_ver,
            "status": "skipped",
            "skip_reason": f"Not the 1st of the month (as_of={as_of_s}); scheduled for {next_first_of_month(as_of_d)}. Pass --force to run now.",
            "is_demo_synthetic": bool(demo_synthetic),
            "evidence_label": "demonstration only, not evidence" if demo_synthetic else "scheduled check",
            "next_run_date": next_first_of_month(as_of_d),
        }
        _append_retrain_log(entry, rdir)
        return entry

    champ_boosters, champ_pad, champ_manifest = load_model_version(str(champ_ver), registry_dir=rdir)
    champ_cutoff = _champion_seen_cutoff(champ_manifest)

    # Load real base 2024-2025 history
    base_df, cat_cols, num_cols, cat_levels = load_base_features()
    base_df = base_df.loc[base_df["date"] < as_of_s].copy()
    base_df["data_source"] = "raw_2024_2025"
    feature_cols = list(dict.fromkeys([c for c in champ_manifest.get("features") or (cat_cols + num_cols) if c in base_df.columns]))

    # Collect strictly complete extension rows (date < as_of_s) tagged by source
    ext_frames: list[pd.DataFrame] = []
    if uploaded_sales_csv and Path(uploaded_sales_csv).exists():
        up = read_csv_safe(uploaded_sales_csv)
        if not up.empty and "date" in up.columns:
            up = up.copy()
            up["date"] = pd.to_datetime(up["date"]).dt.strftime("%Y-%m-%d")
            up = up.loc[(up["date"] > str(base_df["date"].max())) & (up["date"] < as_of_s)].copy()
            if not up.empty:
                up["data_source"] = "uploaded_sales"
                ext_frames.append(up)

    if extra_real_df is not None and not extra_real_df.empty:
        ex = extra_real_df.copy()
        ex["date"] = pd.to_datetime(ex["date"]).dt.strftime("%Y-%m-%d")
        ex = ex.loc[(ex["date"] > str(base_df["date"].max())) & (ex["date"] < as_of_s)].copy()
        if not ex.empty:
            if "data_source" not in ex.columns:
                ex["data_source"] = "uploaded_sales"
            ext_frames.append(ex)

    if orders_db_path is not None and Path(orders_db_path).exists():
        try:
            with sqlite3.connect(f"file:{orders_db_path}?mode=ro", uri=True) as conn:
                rows = conn.execute(
                    "SELECT sale_date AS date, outlet_id, menu_item_id, qty_sold AS demand_quantity FROM real_daily_sales WHERE sale_date < ? AND sale_date > ?",
                    (as_of_s, str(base_df["date"].max())),
                ).fetchall()
            if rows:
                qr_df = pd.DataFrame(rows, columns=["date", "outlet_id", "menu_item_id", "demand_quantity"])
                qr_df["data_source"] = "real_qr_orders"
                ext_frames.append(qr_df)
        except sqlite3.Error:
            pass

    if demo_synthetic and Path(synthetic_sales_csv).exists():
        syn = read_csv_safe(synthetic_sales_csv)
        if not syn.empty and "date" in syn.columns:
            syn = syn.copy()
            syn["date"] = pd.to_datetime(syn["date"]).dt.strftime("%Y-%m-%d")
            syn = syn.loc[(syn["date"] > str(base_df["date"].max())) & (syn["date"] < as_of_s)].copy()
            if not syn.empty:
                syn["data_source"] = "synthetic_continuation_v1"
                ext_frames.append(syn)

    ext_all = pd.concat(ext_frames, ignore_index=True) if ext_frames else pd.DataFrame()
    if not ext_all.empty:
        ext_all = ext_all.drop_duplicates(subset=["date", "outlet_id", "menu_item_id"], keep="last")

    # Data Check 1: Must have complete days strictly AFTER champion's seen-data cutoff!
    new_dates = sorted(ext_all.loc[ext_all["date"] > champ_cutoff, "date"].unique()) if not ext_all.empty else []
    if not new_dates:
        entry = {
            "run_id": run_id,
            "timestamp_utc": _now_utc(),
            "as_of_date": as_of_s,
            "champion_version": champ_ver,
            "champion_cutoff": champ_cutoff,
            "status": "skipped",
            "skip_reason": lc.NO_NEW_REAL_DAYS_REASON,
            "is_demo_synthetic": bool(demo_synthetic),
            "evidence_label": "demonstration only, not evidence" if demo_synthetic else "real data check",
            "row_counts_by_source": {"raw_2024_2025": int(len(base_df))},
            "next_run_date": next_first_of_month(as_of_d),
        }
        _append_retrain_log(entry, rdir)
        return entry

    # Data Check 2: Require minimum held-out validation window strictly AFTER champion cutoff
    if len(new_dates) < lc.RETRAIN_MIN_VAL_DAYS:
        entry = {
            "run_id": run_id,
            "timestamp_utc": _now_utc(),
            "as_of_date": as_of_s,
            "champion_version": champ_ver,
            "champion_cutoff": champ_cutoff,
            "status": "skipped",
            "skip_reason": (
                f"Only {len(new_dates)} complete day(s) after champion cutoff {champ_cutoff}; "
                f"need at least {lc.RETRAIN_MIN_VAL_DAYS} days for a fair held-out gate."
            ),
            "is_demo_synthetic": bool(demo_synthetic),
            "evidence_label": "demonstration only, not evidence" if demo_synthetic else "real data check",
            "next_run_date": next_first_of_month(as_of_d),
        }
        _append_retrain_log(entry, rdir)
        return entry

    full_df = _append_extension_features(base_df, ext_all, cat_cols, cat_levels, feature_cols)
    # Data Check 3: Contiguous date check (no gaps breaking lag features!)
    ok_contig, missing_dates = _check_contiguous_dates(full_df)
    if not ok_contig:
        entry = {
            "run_id": run_id,
            "timestamp_utc": _now_utc(),
            "as_of_date": as_of_s,
            "champion_version": champ_ver,
            "champion_cutoff": champ_cutoff,
            "status": "skipped",
            "skip_reason": f"Date gap(s) detected that break lag features: {missing_dates}",
            "is_demo_synthetic": bool(demo_synthetic),
            "evidence_label": "demonstration only, not evidence" if demo_synthetic else "real data check",
            "next_run_date": next_first_of_month(as_of_d),
        }
        _append_retrain_log(entry, rdir)
        return entry

    # Attach past intraday anomaly labels (completed days only)
    anom_pairs = _load_anomaly_dates(intraday_db_path, as_of_s)
    anomaly_rows_marked = 0
    if anom_pairs:
        keys = list(zip(full_df["outlet_id"].astype(str).str.upper(), full_df["date"].astype(str)))
        mask = pd.Series([k in anom_pairs for k in keys], index=full_df.index)
        anomaly_rows_marked = int(mask.sum())

    # Strict chronological split: validation window is the latest min(30, len(new_dates)//2 or len(new_dates))
    # complete days strictly AFTER champion_cutoff!
    val_len = min(30, max(lc.RETRAIN_MIN_VAL_DAYS, len(new_dates) // 3))
    val_start = new_dates[-val_len]
    val_end = new_dates[-1]
    pre_val_df = full_df.loc[full_df["date"] < val_start].copy()
    val_df = full_df.loc[(full_df["date"] >= val_start) & (full_df["date"] <= val_end)].copy()

    # Calibration split = last 14 days of pre_val_df (strictly before val_start!)
    pre_dates = sorted(pre_val_df["date"].unique())
    cal_len = min(14, max(7, len(pre_dates) // 10))
    cal_start = pre_dates[-cal_len]
    fit_df = pre_val_df.loc[pre_val_df["date"] < cal_start].copy()
    cal_df = pre_val_df.loc[pre_val_df["date"] >= cal_start].copy()

    data_hash = _hash_dataframe(full_df)
    src_counts = {str(k): int(v) for k, v in full_df["data_source"].value_counts().to_dict().items()}

    # Score champion strictly on untouched val_df (AFTER champion_cutoff!)
    c_p10, c_p50, c_p90 = _predict_lgbm_bundle(champ_boosters, val_df[feature_cols], champ_pad)
    champ_metrics = compute_metrics(val_df["demand_quantity"].to_numpy(), c_p50, c_p10, c_p90)

    candidates: list[dict[str, Any]] = []
    # Fair warm-start baseline: pre-val champion trained ONLY on data strictly before val_start (<= champ_cutoff)
    pre_champ_df = full_df.loc[full_df["date"] <= champ_cutoff].copy()
    pre_champ_models = _fit_lgbm_bundle(pre_champ_df, feature_cols, cat_cols, n_estimators=max(40, (n_estimators or lc.LGBM_COMMON_PARAMS["n_estimators"]) // 2))
    pre_champ_boosters = {k: m.booster_ for k, m in pre_champ_models.items()}

    # Candidate 1: lgbm_full
    lgbm_full = _fit_lgbm_bundle(fit_df, feature_cols, cat_cols, n_estimators=n_estimators)
    pad_full = _calibrate_bundle(lgbm_full, cal_df, feature_cols)
    f_p10, f_p50, f_p90 = _predict_lgbm_bundle(lgbm_full, val_df[feature_cols], pad_full)
    m_full = compute_metrics(val_df["demand_quantity"].to_numpy(), f_p50, f_p10, f_p90)
    candidates.append({
        "name": "lgbm_full",
        "algorithm": "lightgbm",
        "models": lgbm_full,
        "padding_units": pad_full,
        "val_metrics": m_full,
    })

    # Candidate 2: lgbm_warm_start (starts from pre_champ_boosters trained <= champ_cutoff)
    ws_trees = max(20, (n_estimators or lc.LGBM_COMMON_PARAMS["n_estimators"]) // 2)
    lgbm_ws = _fit_lgbm_bundle(fit_df, feature_cols, cat_cols, init_boosters=pre_champ_boosters, n_estimators=ws_trees)
    pad_ws = _calibrate_bundle(lgbm_ws, cal_df, feature_cols)
    w_p10, w_p50, w_p90 = _predict_lgbm_bundle(lgbm_ws, val_df[feature_cols], pad_ws)
    m_ws = compute_metrics(val_df["demand_quantity"].to_numpy(), w_p50, w_p10, w_p90)
    candidates.append({
        "name": "lgbm_warm_start",
        "algorithm": "lightgbm",
        "models": lgbm_ws,
        "padding_units": pad_ws,
        "val_metrics": m_ws,
    })

    # Candidate 3 (optional): xgboost_full
    xgb_note: str | None = None
    if include_xgboost:
        xgb_models, xgb_err = _try_fit_xgboost_bundle(fit_df, feature_cols, n_estimators=n_estimators)
        if xgb_models is not None:
            pad_xgb = _calibrate_bundle(xgb_models, cal_df, feature_cols)
            x_p10, x_p50, x_p90 = _predict_lgbm_bundle(xgb_models, val_df[feature_cols], pad_xgb)
            m_xgb = compute_metrics(val_df["demand_quantity"].to_numpy(), x_p50, x_p10, x_p90)
            candidates.append({
                "name": "xgboost_full",
                "algorithm": "xgboost",
                "models": xgb_models,
                "padding_units": pad_xgb,
                "val_metrics": m_xgb,
            })
        else:
            xgb_note = xgb_err

    # Gate decides best challenger (lowest WAPE)
    best = min(candidates, key=lambda c: c["val_metrics"]["wape_pct"])
    ver_id = f"monthly_{as_of_d.strftime('%Y%m%d')}_{best['name']}"
    manifest = {
        "window_type": "monthly_expanding",
        "algorithm": best["algorithm"],
        "candidate_name": best["name"],
        "train_start": str(fit_df["date"].min()),
        "train_end": str(fit_df["date"].max()),
        "cal_start": cal_start,
        "cal_end": str(cal_df["date"].max()),
        "val_start": val_start,
        "val_end": val_end,
        "data_max_date_seen": val_end,
        "features": feature_cols,
        "cat_cols": [c for c in cat_cols if c in feature_cols],
        "feature_count": len(feature_cols),
        "data_sha256": data_hash,
        "row_counts_by_source": src_counts,
        "anomaly_rows_seen": anomaly_rows_marked,
        "is_demo_synthetic": bool(demo_synthetic),
        "evidence_label": "demonstration only, not evidence" if demo_synthetic else "real held-out gate",
        "val_metrics": best["val_metrics"],
        "champion_version": champ_ver,
        "champion_val_metrics": champ_metrics,
        "note": (
            "DEMONSTRATION ONLY, NOT EVIDENCE — trained/evaluated with synthetic continuation data."
            if demo_synthetic
            else "Gains on synthetic or stationary data prove nothing about real drift."
        ),
    }

    if best["algorithm"] == "xgboost":
        save_xgboost_version(
            version_id=ver_id,
            models=best["models"],
            padding_units=best["padding_units"],
            manifest=manifest,
            registry_dir=rdir,
        )
    else:
        save_model_version(
            version_id=ver_id,
            models=best["models"],
            padding_units=best["padding_units"],
            manifest=manifest,
            registry_dir=rdir,
        )

    gate = evaluate_challenger_gate(champion_metrics=champ_metrics, challenger_metrics=best["val_metrics"])
    promoted = False
    if gate["promote"] and should_auto_promote:
        set_active_version(ver_id, reason=f"Auto-promoted by monthly gate (+{gate['wape_improvement_pp']:.2f} pp WAPE)", registry_dir=rdir)
        promoted = True

    entry = {
        "run_id": run_id,
        "timestamp_utc": _now_utc(),
        "as_of_date": as_of_s,
        "status": "promoted" if promoted else ("proposed" if gate["promote"] else "rejected"),
        "is_demo_synthetic": bool(demo_synthetic),
        "evidence_label": "demonstration only, not evidence" if demo_synthetic else "real held-out gate",
        "champion_version": champ_ver,
        "champion_cutoff": champ_cutoff,
        "challenger_version": ver_id,
        "winner_candidate": best["name"],
        "train_window": [str(fit_df["date"].min()), str(fit_df["date"].max())],
        "cal_window": [cal_start, str(cal_df["date"].max())],
        "val_window": [val_start, val_end],
        "row_counts_by_source": src_counts,
        "anomaly_rows_seen": anomaly_rows_marked,
        "data_sha256": data_hash,
        "champion_scores": champ_metrics,
        "challenger_scores": {c["name"]: c["val_metrics"] for c in candidates},
        "gate_decision": gate,
        "auto_promote_enabled": should_auto_promote,
        "pending_owner_approval": bool(gate["promote"] and not promoted),
        "xgboost_note": xgb_note,
        "next_run_date": next_first_of_month(as_of_d),
    }
    _append_retrain_log(entry, rdir)

    # Also record in gate_log.json (append-only)
    gate_log_path = rdir / "gate_log.json"
    _backup_log(gate_log_path)
    g_hist = json.loads(gate_log_path.read_text(encoding="utf-8")) if gate_log_path.exists() else []
    g_hist.append({
        "timestamp_utc": entry["timestamp_utc"],
        "champion_version": champ_ver,
        "challenger_version": ver_id,
        "evidence_label": entry["evidence_label"],
        "promoted": promoted,
        **gate,
    })
    gate_log_path.write_text(json.dumps(g_hist, indent=2), encoding="utf-8")
    return entry


def promote_version_by_owner(
    *,
    version_id: str,
    actor: str,
    reason: str = "",
    registry_dir: Path = lc.REGISTRY_DIR,
) -> dict[str, Any]:
    """Explicit owner-triggered promotion (backups active.json and appends audit entry)."""
    rdir = Path(registry_dir)
    ptr = set_active_version(
        version_id,
        reason=f"Owner promotion by {actor}: {reason.strip() or 'approved proposed challenger'}",
        registry_dir=rdir,
    )
    entry = {
        "run_id": f"promote_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}",
        "timestamp_utc": _now_utc(),
        "status": "owner_promoted",
        "actor": actor,
        "previous_version": ptr.get("previous_version"),
        "active_version": ptr.get("active_version"),
        "reason": ptr.get("reason"),
        "next_run_date": next_first_of_month(),
    }
    _append_retrain_log(entry, rdir)
    return ptr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KitchenIQ Phase 4 monthly retraining CLI")
    parser.add_argument("--as-of", type=str, default="", help="Simulated run date YYYY-MM-DD (default: today)")
    parser.add_argument("--force", action="store_true", help="Run even if not day 1 of the month")
    parser.add_argument("--demo-synthetic", action="store_true", help="Explicitly allow synthetic continuation (DEMO ONLY, NOT EVIDENCE)")
    parser.add_argument("--no-xgboost", action="store_true", help="Skip optional XGBoost challenger")
    parser.add_argument("--registry-dir", type=str, default="", help="Override registry directory")
    args = parser.parse_args(argv)

    as_of_d = date.fromisoformat(args.as_of) if args.as_of else None
    rdir = Path(args.registry_dir) if args.registry_dir else lc.REGISTRY_DIR
    res = run_monthly_retrain(
        as_of=as_of_d,
        force=args.force,
        demo_synthetic=args.demo_synthetic,
        include_xgboost=not args.no_xgboost,
        registry_dir=rdir,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
