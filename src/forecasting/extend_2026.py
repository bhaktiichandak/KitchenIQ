"""NEW synthetic 2026 continuation generator (2026-01-01 to yesterday).

IMPORTANT: The original ``generate_dataset.py`` is NOT present in this repository.
This module is a **new statistical continuation approximation** fitted strictly from
``data/raw/restaurant_sales.csv`` (2024-01-01 to 2025-12-31, Nagpur).

NEVER modifies ``data/raw/restaurant_sales.csv`` or any existing processed/model file.
Writes ONLY to ``data/extended/synthetic/restaurant_sales_2026_synthetic.csv`` and
tags every row with ``is_synthetic = True`` and ``data_generator = 'synthetic_continuation_v1'``.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json

logger = get_logger("kitcheniq.extend_2026")

EXTENDED_SYNTH_DIR: Path = config.PROJECT_ROOT / "data" / "extended" / "synthetic"
EXTENDED_SYNTH_SALES_CSV: Path = EXTENDED_SYNTH_DIR / "restaurant_sales_2026_synthetic.csv"
EXTENDED_SYNTH_META_JSON: Path = EXTENDED_SYNTH_DIR / "continuation_metadata.json"

FIXED_HOLIDAYS: dict[tuple[int, int], str] = {
    (1, 1): "New Year",
    (1, 26): "Republic Day",
    (5, 1): "Maharashtra Day",
    (8, 15): "Independence Day",
    (12, 25): "Christmas",
}


def _month_to_season(month: int) -> str:
    if month in (12, 1, 2):
        return "Winter"
    if month in (3, 4, 5):
        return "Summer"
    if month in (6, 7, 8, 9):
        return "Monsoon"
    return "Post-Monsoon"


def generate_synthetic_2026_continuation(
    *,
    start_date: date = date(2026, 1, 1),
    end_date: date | None = None,
    seed: int = config.RANDOM_SEED + 2026,
    write_outputs: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Generate clearly labelled synthetic 2026 sales from ``start_date`` through ``end_date`` (default: yesterday)."""
    if end_date is None:
        end_date = date.today() - timedelta(days=1)
    if end_date < start_date:
        raise ValueError(f"end_date ({end_date}) must be >= start_date ({start_date})")

    rng = np.random.default_rng(seed)
    raw = read_csv_safe(config.RAW_SALES_CSV)
    raw["date_dt"] = pd.to_datetime(raw["date"])
    raw["month_num"] = raw["date_dt"].dt.month
    raw["dow"] = raw["date_dt"].dt.dayofweek
    raw["demand_f"] = raw["demand_quantity"].astype(float)

    # Master outlet x item metadata taken strictly from last snapshot in 2024-2025 raw CSV
    meta_cols = [
        "outlet_id", "outlet_name", "city", "location", "location_type", "seating_capacity",
        "outlet_opening_date", "menu_item_id", "menu_item_name", "category", "cuisine",
        "dietary_type", "meal_type", "ingredient_tags", "launch_date", "is_seasonal",
        "regular_price", "delivery_available", "dine_in_available",
    ]
    base_pairs = (
        raw.sort_values("date")
        .drop_duplicates(["outlet_id", "menu_item_id"], keep="last")[meta_cols]
        .sort_values(["outlet_id", "menu_item_id"])
        .reset_index(drop=True)
    )

    # Typical open-day operating hours per outlet
    open_mask = raw["is_outlet_open"].astype(str).str.lower().isin(["true", "1", "yes"])
    op_hours_map = (
        raw.loc[open_mask].groupby("outlet_id")["operating_hours"].apply(lambda s: float(s.astype(float).median())).to_dict()
    )

    # Historical active-demand stats per (outlet, item, month, dow) + fallback (outlet, item)
    active_raw = raw.loc[
        (raw["is_available"].astype(str).str.lower().isin(["true", "1", "yes"]))
        & open_mask
        & (raw["demand_f"] >= 0)
    ].copy()
    stats_md = (
        active_raw.groupby(["outlet_id", "menu_item_id", "month_num", "dow"])["demand_f"]
        .agg(["mean", "std"])
        .reset_index()
    )
    md_map = {
        (r.outlet_id, r.menu_item_id, int(r.month_num), int(r.dow)): (
            float(r.mean),
            float(r.std) if pd.notna(r.std) and float(r.std) > 0 else max(1.0, float(r.mean) * 0.18),
        )
        for r in stats_md.itertuples(index=False)
    }
    stats_oi = active_raw.groupby(["outlet_id", "menu_item_id"])["demand_f"].agg(["mean", "std"]).reset_index()
    oi_map = {
        (r.outlet_id, r.menu_item_id): (
            float(r.mean),
            float(r.std) if pd.notna(r.std) and float(r.std) > 0 else max(1.0, float(r.mean) * 0.22),
        )
        for r in stats_oi.itertuples(index=False)
    }

    # Historical monthly weather distributions (city-level Nagpur, shared across all 5 outlets)
    weather_daily = raw[["date_dt", "month_num", "temperature_c", "rainfall_mm", "humidity_pct", "weather_condition"]].drop_duplicates("date_dt")
    w_by_month = {}
    for m, grp in weather_daily.groupby("month_num"):
        w_by_month[int(m)] = {
            "temp_mean": float(grp["temperature_c"].astype(float).mean()),
            "temp_sd": float(grp["temperature_c"].astype(float).std()) or 2.0,
            "hum_mean": float(grp["humidity_pct"].astype(float).mean()),
            "hum_sd": float(grp["humidity_pct"].astype(float).std()) or 8.0,
            "rain_prob": float((grp["rainfall_mm"].astype(float) > 0).mean()),
            "rain_pos": grp.loc[grp["rainfall_mm"].astype(float) > 0, "rainfall_mm"].astype(float).to_numpy(),
            "conds": grp["weather_condition"].astype(str).value_counts(normalize=True).to_dict(),
        }

    # Historical availability rate per (outlet, item, month) for seasonal items
    avail_raw = raw.copy()
    avail_raw["avail_b"] = avail_raw["is_available"].astype(str).str.lower().isin(["true", "1", "yes"]).astype(int)
    avail_prob_map = avail_raw.groupby(["outlet_id", "menu_item_id", "month_num"])["avail_b"].mean().to_dict()

    dates = pd.date_range(start_date, end_date, freq="D")
    rows: list[dict[str, Any]] = []
    # Small AR(1) weather-coupled noise per (outlet, item) to mimic realistic day-to-day autocorrelation
    prev_shock = np.zeros(len(base_pairs), dtype=np.float64)

    for dt in dates:
        m = int(dt.month)
        dow = int(dt.dayofweek)
        dow_name = dt.strftime("%A")
        is_wknd = dow >= 5
        season = _month_to_season(m)
        fest = FIXED_HOLIDAYS.get((m, int(dt.day)), "None")
        is_hol = fest != "None"
        is_vac = m in (5, 11) or (m == 12 and dt.day >= 20)

        # Sample city-level Nagpur weather for the day
        wm = w_by_month[m]
        temp_c = round(float(np.clip(rng.normal(wm["temp_mean"], wm["temp_sd"]), 10.0, 47.0)), 1)
        hum_pct = round(float(np.clip(rng.normal(wm["hum_mean"], wm["hum_sd"]), 15.0, 99.0)), 1)
        rain_mm = (
            round(float(rng.choice(wm["rain_pos"])), 1)
            if (len(wm["rain_pos"]) > 0 and rng.random() < wm["rain_prob"])
            else 0.0
        )
        cond_keys = list(wm["conds"].keys())
        cond_probs = np.array([wm["conds"][k] for k in cond_keys], dtype=np.float64)
        cond_probs /= cond_probs.sum()
        if rain_mm >= 15.0:
            w_cond = "Heavy Rain"
        elif rain_mm > 0.0:
            w_cond = "Light Rain"
        elif temp_c >= 38.0:
            w_cond = "Hot"
        elif temp_c <= 22.0:
            w_cond = "Cold"
        else:
            w_cond = str(rng.choice(cond_keys, p=cond_probs))

        dt_str = dt.strftime("%Y-%m-%d")
        shocks = 0.45 * prev_shock + np.sqrt(1.0 - 0.45**2) * rng.normal(0.0, 1.0, size=len(base_pairs))
        prev_shock = shocks

        for idx, pair in enumerate(base_pairs.itertuples(index=False)):
            oid = str(pair.outlet_id)
            mid = str(pair.menu_item_id)
            is_seas = str(pair.is_seasonal).lower() in ("true", "1", "yes")
            p_av = float(avail_prob_map.get((oid, mid, m), 1.0)) if is_seas else 1.0
            is_av = (rng.random() < p_av) if p_av < 0.99 else True

            mu, sd = md_map.get((oid, mid, m, dow), oi_map[(oid, mid)])
            # Mild holiday boost & heavy rain dip
            mult = 1.0
            if is_hol:
                mult *= 1.15
            if rain_mm >= 15.0:
                mult *= 0.88
            dem_val = int(max(0, round(mu * mult + sd * shocks[idx]))) if is_av else 0
            reg_p = float(pair.regular_price)
            rev_val = round(dem_val * reg_p, 2)

            rows.append({
                "date": dt_str,
                "outlet_id": oid,
                "outlet_name": str(pair.outlet_name),
                "city": str(pair.city),
                "location": str(pair.location),
                "location_type": str(pair.location_type),
                "seating_capacity": int(pair.seating_capacity),
                "outlet_opening_date": str(pair.outlet_opening_date),
                "menu_item_id": mid,
                "menu_item_name": str(pair.menu_item_name),
                "category": str(pair.category),
                "cuisine": str(pair.cuisine),
                "dietary_type": str(pair.dietary_type),
                "meal_type": str(pair.meal_type),
                "ingredient_tags": str(pair.ingredient_tags),
                "launch_date": str(pair.launch_date),
                "is_seasonal": str(pair.is_seasonal),
                "is_available": bool(is_av),
                "availability_status": "Available" if is_av else "Seasonal Unavailable",
                "day_of_week": dow_name,
                "is_weekend": bool(is_wknd),
                "month": m,
                "season": season,
                "is_public_holiday": bool(is_hol),
                "festival_name": fest,
                "is_school_college_vacation": bool(is_vac),
                "temperature_c": temp_c,
                "rainfall_mm": rain_mm,
                "humidity_pct": hum_pct,
                "weather_condition": w_cond,
                "regular_price": reg_p,
                "selling_price": reg_p,
                "discount_pct": 0.0,
                "is_promotion": False,
                "promotion_id": "None",
                "promotion_type": "None",
                "promotion_start_date": "",
                "promotion_end_date": "",
                "is_limited_time_offer": False,
                "is_local_event": False,
                "event_name": "None",
                "event_type": "None",
                "event_scale": "None",
                "is_outlet_open": True,
                "operating_hours": float(op_hours_map.get(oid, 12.0)),
                "delivery_available": str(pair.delivery_available),
                "dine_in_available": str(pair.dine_in_available),
                "demand_quantity": dem_val,
                "quantity_sold": dem_val,
                "lost_sales_quantity": 0,
                "stockout_flag": False,
                "revenue": rev_val,
                "zero_type": "None" if dem_val > 0 else "Unavailable",
                "is_synthetic": True,
                "data_generator": "synthetic_continuation_v1",
            })

    ext_df = pd.DataFrame(rows)
    meta = {
        "data_generator": "synthetic_continuation_v1",
        "disclaimer": (
            "NEW statistical continuation generator fitted from 2024-2025 raw CSV. "
            "Original generate_dataset.py is NOT present in this repository. "
            "ALL rows are synthetic — NOT real cafe sales."
        ),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "n_days": int(len(dates)),
        "rows": int(len(ext_df)),
        "outlets": int(ext_df["outlet_id"].nunique()),
        "menu_items": int(ext_df["menu_item_id"].nunique()),
        "seed": int(seed),
        "mean_demand_active": round(float(ext_df.loc[ext_df["is_available"], "demand_quantity"].mean()), 2),
        "fixed_holidays_only": True,
        "notes": [
            "Does not simulate movable 2026 Indian lunar festivals, future promos, or local events unless supplied via optional_calendar_events.csv.",
            "Original data/raw/restaurant_sales.csv was NOT modified.",
        ],
    }

    if write_outputs:
        EXTENDED_SYNTH_DIR.mkdir(parents=True, exist_ok=True)
        ext_df.to_csv(EXTENDED_SYNTH_SALES_CSV, index=False)
        write_json(meta, EXTENDED_SYNTH_META_JSON)
        logger.info(
            "Generated synthetic 2026 continuation (%s..%s): %d rows -> %s",
            meta["start_date"], meta["end_date"], len(ext_df), EXTENDED_SYNTH_SALES_CSV,
        )

    return ext_df, meta


if __name__ == "__main__":
    _, m = generate_synthetic_2026_continuation()
    print("Generated synthetic 2026 continuation:", m)
