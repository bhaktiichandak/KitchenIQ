"""Confidence labels (high / medium / low) from forecast range width and recent rolling error.

RULE WORDING:
"Reflects the forecast range width and recent error — not a guarantee that the forecast is right."

DRIFT RULE NOTE:
``drift_fallback`` is NOT part of the evaluated confidence label because historical drift status
cannot be reproduced per 2026 origin. In live views, current drift status is shown strictly as
an extra **unevaluated** live-only overlay — never applied to past origins.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.io_utils import read_csv_safe
from src.uncertainty.config import DEFAULT_UNCERTAINTY_CONFIG, UncertaintyConfig

CONFIDENCE_WORDING = (
    "Reflects the forecast range width and recent error — not a guarantee that the forecast is right."
)
CALIBRATED_ON_MODEL = "v0_optimized_baseline"
CALIBRATION_RECHECK_NOTE = (
    f"Calibrated on model {CALIBRATED_ON_MODEL}; recheck after a model change."
)


def _read_active_model_version() -> str | None:
    """Read-only lookup of the active registry version id (never mutates)."""
    import json

    ptr = config.PROJECT_ROOT / "models" / "registry" / "active.json"
    if not ptr.exists():
        return None
    try:
        data = json.loads(ptr.read_text(encoding="utf-8"))
        val = data.get("active_version")
        return str(val) if val else None
    except Exception:
        return None

_LIVE_CONF_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def score_confidence_label(
    *,
    p10: float,
    p50: float,
    p90: float,
    recent_wape_pct: float | None,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> dict[str, Any]:
    """Compute evaluated confidence label strictly from relative P10–P90 width + recent error."""
    denom = max(float(p50), cfg.min_p50_denom)
    rel_width = max(0.0, float(p90) - float(p10)) / denom
    rw_used = float(recent_wape_pct) if (recent_wape_pct is not None and not np.isnan(recent_wape_pct)) else cfg.med_recent_wape_pct
    score = (
        cfg.weight_rel_width * (rel_width / cfg.med_rel_width)
        + cfg.weight_recent_wape * (rw_used / cfg.med_recent_wape_pct)
    )
    if score <= cfg.high_max_score:
        label = "high"
    elif score >= cfg.low_min_score:
        label = "low"
    else:
        label = "medium"

    rule_text = (
        f"{label.upper()} confidence (score {score:.2f}; high ≤ {cfg.high_max_score:.2f}, low ≥ {cfg.low_min_score:.2f}). "
        f"Range width (P90−P10)/P50 = {rel_width:.2f}; recent 28d WAPE = {rw_used:.1f}%. "
        f"{CONFIDENCE_WORDING} {CALIBRATION_RECHECK_NOTE}"
    )
    return {
        "confidence": label,
        "uncertainty_score": round(float(score), 4),
        "rel_width": round(float(rel_width), 4),
        "recent_wape_pct": round(float(rw_used), 2),
        "rule_explanation": rule_text,
        "drift_overlay_evaluated": False,
    }


def _file_sig(paths: tuple[Path, ...]) -> tuple[tuple[str, int, int], ...]:
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), -1, -1))
    return tuple(sig)


def load_live_trailing_wape_by_item(
    *,
    outlet_id: str,
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> tuple[dict[str, float], float]:
    """Compute latest trailing 28-day WAPE% per menu item from backtest_2026_daily.csv (cached by mtime)."""
    bt_path = config.PROJECT_ROOT / cfg.eval_csv_relpath
    if not bt_path.exists():
        return {}, cfg.med_recent_wape_pct
    bt = read_csv_safe(bt_path)
    bt["date"] = bt["date"].astype(str).str[:10]
    bt["actual"] = bt["actual"].astype(float)
    bt["lgbm_p50"] = bt["lgbm_p50"].astype(float)
    act = bt.drop_duplicates(["date", "outlet_id", "menu_item_id"])
    max_d = pd.Timestamp(act["date"].max())
    lo = (max_d - pd.Timedelta(days=cfg.rolling_wape_window_days)).strftime("%Y-%m-%d")
    win = act.loc[(act["date"] >= lo) & (act["outlet_id"] == str(outlet_id).strip().upper())]
    if win.empty:
        return {}, cfg.med_recent_wape_pct
    glob_w = float(100.0 * (win["actual"] - win["lgbm_p50"]).abs().sum() / max(1.0, win["actual"].abs().sum()))
    item_map: dict[str, float] = {}
    for mid, grp in win.groupby("menu_item_id"):
        denom = float(grp["actual"].abs().sum())
        if denom > 0:
            item_map[str(mid)] = float(100.0 * (grp["actual"] - grp["lgbm_p50"]).abs().sum() / denom)
    return item_map, glob_w


def get_live_confidence_bundle(
    *,
    outlet_id: str,
    mode: str = "synthetic",
    cfg: UncertaintyConfig = DEFAULT_UNCERTAINTY_CONFIG,
) -> dict[str, Any]:
    """Cached, fast live confidence labels for Today / Orders / Stock UI badges."""
    oid = str(outlet_id).strip().upper()
    fc_path = (EXTENDED_SYNTH_DIR if mode == "synthetic" else config.DATA_DIR / "extended" / "uploaded") / "live_forecast_today.csv"
    bt_path = config.PROJECT_ROOT / cfg.eval_csv_relpath
    drift_path = config.PROJECT_ROOT / "reports" / "ml_lifecycle" / "drift_status.json"
    active_ptr_path = config.PROJECT_ROOT / "models" / "registry" / "active.json"
    cache_key = (oid, mode, _file_sig((fc_path, bt_path, drift_path, active_ptr_path)))
    cached = _LIVE_CONF_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)
    active_model_version = _read_active_model_version()

    # Read live drift status ONLY as an explicitly unevaluated overlay note (never affects label!)
    live_drift_overlay = None
    if drift_path.exists():
        import json
        dj = json.loads(drift_path.read_text(encoding="utf-8"))
        live_drift_overlay = {
            "evaluated": False,
            "fallback_to_baseline": bool(dj.get("fallback_to_baseline", False)),
            "alert_active": bool(dj.get("alert_active", False)),
            "as_of_date": dj.get("as_of_date"),
            "note": "Extra live-only rule (NOT evaluated on 2026 origins; never applied to past origins).",
        }

    if not fc_path.exists():
        out = {
            "available": False,
            "outlet_id": oid,
            "wording": CONFIDENCE_WORDING,
            "calibrated_on_model": CALIBRATED_ON_MODEL,
            "active_model_version": active_model_version,
            "calibration_note": CALIBRATION_RECHECK_NOTE,
            "live_drift_overlay": live_drift_overlay,
            "by_dish": {},
            "summary_counts": {"high": 0, "medium": 0, "low": 0},
            "outlet_label": "medium",
            "outlet_rule_explanation": f"{CONFIDENCE_WORDING} {CALIBRATION_RECHECK_NOTE}",
        }
        _LIVE_CONF_CACHE[cache_key] = copy.deepcopy(out)
        return out

    fc = read_csv_safe(fc_path)
    fc["date"] = fc["date"].astype(str).str[:10]
    fc_o = fc.loc[fc["outlet_id"] == oid].copy()
    if fc_o.empty:
        out = {
            "available": False,
            "outlet_id": oid,
            "wording": CONFIDENCE_WORDING,
            "calibrated_on_model": CALIBRATED_ON_MODEL,
            "active_model_version": active_model_version,
            "calibration_note": CALIBRATION_RECHECK_NOTE,
            "live_drift_overlay": live_drift_overlay,
            "by_dish": {},
            "summary_counts": {"high": 0, "medium": 0, "low": 0},
            "outlet_label": "medium",
            "outlet_rule_explanation": f"{CONFIDENCE_WORDING} {CALIBRATION_RECHECK_NOTE}",
        }
        _LIVE_CONF_CACHE[cache_key] = copy.deepcopy(out)
        return out

    first_date = sorted(fc_o["date"].unique().tolist())[0]
    today_df = fc_o.loc[fc_o["date"] == first_date].copy()
    for col in ("p10", "p50", "p90"):
        today_df[col] = today_df[col].astype(float)

    wape_map, glob_wape = load_live_trailing_wape_by_item(outlet_id=oid, cfg=cfg)
    by_dish: dict[str, dict[str, Any]] = {}
    counts = {"high": 0, "medium": 0, "low": 0}
    for r in today_df.itertuples(index=False):
        mid = str(r.menu_item_id)
        sc = score_confidence_label(
            p10=float(r.p10),
            p50=float(r.p50),
            p90=float(r.p90),
            recent_wape_pct=wape_map.get(mid, glob_wape),
            cfg=cfg,
        )
        counts[sc["confidence"]] += 1
        by_dish[mid] = {
            "menu_item_id": mid,
            "menu_item_name": str(r.menu_item_name),
            **sc,
        }

    # Outlet-level summary badge for Today / Orders / Stock header strip
    outlet_sc = score_confidence_label(
        p10=float(today_df["p10"].sum()),
        p50=float(today_df["p50"].sum()),
        p90=float(today_df["p90"].sum()),
        recent_wape_pct=glob_wape,
        cfg=cfg,
    )

    out = {
        "available": True,
        "outlet_id": oid,
        "forecast_date": first_date,
        "wording": CONFIDENCE_WORDING,
        "calibrated_on_model": CALIBRATED_ON_MODEL,
        "active_model_version": active_model_version,
        "calibration_note": CALIBRATION_RECHECK_NOTE,
        "cutoffs": {
            "med_rel_width": cfg.med_rel_width,
            "med_recent_wape_pct": cfg.med_recent_wape_pct,
            "high_max_score": cfg.high_max_score,
            "low_min_score": cfg.low_min_score,
        },
        "outlet_label": outlet_sc["confidence"],
        "outlet_score": outlet_sc["uncertainty_score"],
        "outlet_rule_explanation": outlet_sc["rule_explanation"],
        "summary_counts": counts,
        "by_dish": by_dish,
        "live_drift_overlay": live_drift_overlay,
    }
    _LIVE_CONF_CACHE[cache_key] = copy.deepcopy(out)
    return out
