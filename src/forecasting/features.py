"""Deterministic 75-feature builder matching ``models/optimized/feature_metadata.json``."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from src import config


def load_model_feature_metadata() -> dict[str, Any]:
    return json.loads((config.OPTIMIZED_MODELS_DIR / "feature_metadata.json").read_text(encoding="utf-8"))


def _to_float_bool(series: pd.Series) -> np.ndarray:
    if series.dtype == bool:
        return series.astype(np.float64).to_numpy()
    return series.astype(str).str.strip().str.lower().isin(["true", "1", "yes", "1.0"]).astype(np.float64).to_numpy()


def _month_to_season(month: int) -> str:
    if month in (12, 1, 2):
        return "Winter"
    if month in (3, 4, 5):
        return "Summer"
    if month in (6, 7, 8, 9):
        return "Monsoon"
    return "Post-Monsoon"


def build_feature_row_batch(
    *,
    target_date: pd.Timestamp,
    pairs_df: pd.DataFrame,
    history_demand: dict[tuple[str, str], dict[pd.Timestamp, float]],
    weather_day: dict[str, Any],
    calendar_override: dict[tuple[str, str], dict[str, Any]] | None,
    feature_meta: dict[str, Any],
    festival_default: str = "None",
    is_holiday_default: bool = False,
) -> pd.DataFrame:
    """Build exact 75-feature DataFrame for all ``(outlet_id, menu_item_id)`` rows on ``target_date``.

    Uses strictly historical demand from ``history_demand`` at dates ``< target_date`` (lags >= 1).
    """
    origin_ts = pd.Timestamp(feature_meta["time_index_origin"])
    dow_num = int(target_date.day_of_week)
    month_num = int(target_date.month)
    week_of_year = int(target_date.isocalendar().week)
    quarter = int((month_num - 1) // 3 + 1)
    day_of_year = int(target_date.day_of_year)
    time_index = float((target_date - origin_ts).days)
    is_month_start = 1.0 if target_date.is_month_start else 0.0
    is_month_end = 1.0 if target_date.is_month_end else 0.0
    is_weekend = 1.0 if dow_num >= 5 else 0.0
    dow_sin = float(np.sin(2.0 * np.pi * dow_num / 7.0))
    dow_cos = float(np.cos(2.0 * np.pi * dow_num / 7.0))
    month_sin = float(np.sin(2.0 * np.pi * (month_num - 1) / 12.0))
    month_cos = float(np.cos(2.0 * np.pi * (month_num - 1) / 12.0))
    season = _month_to_season(month_num)
    is_vac = 1.0 if (month_num in (5, 11) or (month_num == 12 and target_date.day >= 20)) else 0.0

    lags = feature_meta["lags"]  # [1,2,3,7,14,21,28]
    rows: list[dict[str, Any]] = []

    for p in pairs_df.itertuples(index=False):
        oid = str(p.outlet_id)
        mid = str(p.menu_item_id)
        h_map = history_demand.get((oid, mid), {})

        # Optional calendar/event/promo override lookup (exact -> outlet/ALL -> ALL/ALL)
        ov: dict[str, Any] = {}
        if calendar_override:
            ov = (
                calendar_override.get((oid, mid))
                or calendar_override.get((oid, "ALL"))
                or calendar_override.get(("ALL", mid))
                or calendar_override.get(("ALL", "ALL"))
                or {}
            )

        fest = str(ov.get("festival_name") or festival_default or "None")
        is_hol = 1.0 if (is_holiday_default or fest != "None") else 0.0
        ev_type = str(ov.get("event_type") or "None")
        ev_scale = str(ov.get("event_scale") or "None")
        is_ev = 1.0 if ev_type != "None" else 0.0
        is_promo_raw = ov.get("is_promotion", False)
        is_promo = 1.0 if str(is_promo_raw).strip().lower() in ("true", "1", "yes", "1.0") else 0.0
        promo_type = str(ov.get("promotion_type") or "None") if is_promo else "None"
        disc_pct = float(ov.get("discount_pct", 0.0) or 0.0) if is_promo else 0.0
        reg_p = float(p.regular_price)
        sell_p = round(reg_p * (1.0 - disc_pct / 100.0), 2) if disc_pct > 0 else reg_p

        # Strictly past lags (d - k) for k in [1..28]
        past_28 = []
        for k in range(1, 29):
            v = h_map.get(target_date - pd.Timedelta(days=k))
            if v is not None:
                past_28.append(float(v))
            else:
                past_28.append(np.nan)
        arr_28 = np.array(past_28, dtype=np.float64)
        arr_14 = arr_28[:14]
        arr_7 = arr_28[:7]

        def _s_mean(a: np.ndarray) -> float:
            vals = a[~np.isnan(a)]
            return float(vals.mean()) if len(vals) > 0 else np.nan

        def _s_std(a: np.ndarray) -> float:
            vals = a[~np.isnan(a)]
            return float(vals.std(ddof=1)) if len(vals) > 1 else 0.0

        def _s_min(a: np.ndarray) -> float:
            vals = a[~np.isnan(a)]
            return float(vals.min()) if len(vals) > 0 else np.nan

        def _s_max(a: np.ndarray) -> float:
            vals = a[~np.isnan(a)]
            return float(vals.max()) if len(vals) > 0 else np.nan

        rm7, rm14, rm28 = _s_mean(arr_7), _s_mean(arr_14), _s_mean(arr_28)
        rs7, rs14, rs28 = _s_std(arr_7), _s_std(arr_14), _s_std(arr_28)
        lag1 = arr_28[0]
        lag7 = arr_28[6]

        menu_age_d = float((target_date - pd.Timestamp(p.launch_date)).days)
        outlet_age_d = float((target_date - pd.Timestamp(p.outlet_opening_date)).days)

        row: dict[str, Any] = {
            "outlet_id": oid,
            "menu_item_id": mid,
            "location_type": str(p.location_type),
            "category": str(p.category),
            "cuisine": str(p.cuisine),
            "dietary_type": str(p.dietary_type),
            "meal_type": str(p.meal_type),
            "season": season,
            "festival_name": fest,
            "weather_condition": str(weather_day["weather_condition"]),
            "promotion_type": promo_type,
            "event_type": ev_type,
            "event_scale": ev_scale,
            "seating_capacity": float(p.seating_capacity),
            "regular_price": reg_p,
            "selling_price": sell_p,
            "discount_pct": disc_pct,
            "temperature_c": float(weather_day["temperature_c"]),
            "rainfall_mm": float(weather_day["rainfall_mm"]),
            "humidity_pct": float(weather_day["humidity_pct"]),
            "operating_hours": float(p.operating_hours),
            "is_weekend": is_weekend,
            "is_public_holiday": is_hol,
            "is_school_college_vacation": is_vac,
            "is_promotion": is_promo,
            "is_local_event": is_ev,
            "is_limited_time_offer": 0.0,
            "is_seasonal": 1.0 if str(p.is_seasonal).lower() in ("true", "1", "yes") else 0.0,
            "delivery_available": 1.0 if str(p.delivery_available).lower() in ("true", "1", "yes") else 0.0,
            "dine_in_available": 1.0 if str(p.dine_in_available).lower() in ("true", "1", "yes") else 0.0,
            "day": float(target_date.day),
            "day_of_week_num": float(dow_num),
            "week_of_year": float(week_of_year),
            "month_num": float(month_num),
            "quarter": float(quarter),
            "day_of_year": float(day_of_year),
            "is_month_start": is_month_start,
            "is_month_end": is_month_end,
            "time_index": time_index,
            "dow_sin": dow_sin,
            "dow_cos": dow_cos,
            "month_sin": month_sin,
            "month_cos": month_cos,
            "menu_age_days": menu_age_d,
            "outlet_age_days": outlet_age_d,
            "menu_age_weeks": float(menu_age_d // 7.0),
            "is_new_item": 1.0 if menu_age_d <= 30.0 else 0.0,
            "is_recently_launched": 1.0 if menu_age_d <= 90.0 else 0.0,
            "promo_days_elapsed": float(ov.get("promo_days_elapsed", 0.0) or 0.0) if is_promo else 0.0,
            "promo_days_remaining": float(ov.get("promo_days_remaining", 0.0) or 0.0) if is_promo else 0.0,
            "promo_duration_days": float(ov.get("promo_duration_days", 0.0) or 0.0) if is_promo else 0.0,
            "demand_trend_7_28": (rm7 - rm28) if (not np.isnan(rm7) and not np.isnan(rm28)) else np.nan,
            "demand_ratio_7_28": (rm7 / rm28) if (not np.isnan(rm7) and not np.isnan(rm28) and rm28 > 0) else np.nan,
            "demand_cv_28": (rs28 / rm28) if (not np.isnan(rm28) and rm28 > 0) else np.nan,
            "recent_demand_change": (lag1 - lag7) if (not np.isnan(lag1) and not np.isnan(lag7)) else np.nan,
            "rolling_mean_7": rm7,
            "rolling_std_7": rs7,
            "rolling_mean_14": rm14,
            "rolling_std_14": rs14,
            "rolling_mean_28": rm28,
            "rolling_std_28": rs28,
            "rolling_min_7": _s_min(arr_7),
            "rolling_max_7": _s_max(arr_7),
            "rolling_min_28": _s_min(arr_28),
            "rolling_max_28": _s_max(arr_28),
            "history_count_7": float(np.sum(~np.isnan(arr_7))),
            "history_count_14": float(np.sum(~np.isnan(arr_14))),
            "history_count_28": float(np.sum(~np.isnan(arr_28))),
        }
        for k in lags:
            row[f"lag_{k}"] = arr_28[k - 1]
        rows.append(row)

    df = pd.DataFrame(rows)
    # Enforce exact feature ordering and categorical dtypes/levels expected by LightGBM!
    for col in feature_meta["categorical_features"]:
        levels = feature_meta["category_levels"][col]
        df[col] = df[col].where(df[col].isin(levels), "Unknown")
        df[col] = pd.Categorical(df[col], categories=levels)
    for col in feature_meta["numeric_features"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df[feature_meta["features"]]
