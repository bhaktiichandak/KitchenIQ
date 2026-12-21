"""No-key Open-Meteo Nagpur weather forecast fetcher with clearly labelled fallback."""

from __future__ import annotations

import json
import urllib.request
from datetime import date
from typing import Any

import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe

logger = get_logger("kitcheniq.weather")

# City-center Nagpur coordinates from data/simulated/outlets.csv (OUT02 Sitabuldi).
NAGPUR_LAT = 21.1466
NAGPUR_LON = 79.0882


def _wmo_to_condition(code: int, temp_c: float, rain_mm: float) -> str:
    """Map WMO weather code + rain/temp into model's weather_condition vocabulary."""
    if rain_mm >= 15.0 or code in (65, 67, 82, 95, 96, 99):
        return "Heavy Rain"
    if rain_mm > 0.0 or code in (51, 53, 55, 56, 57, 61, 63, 66, 80, 81):
        return "Light Rain"
    if code in (1, 2, 3, 45, 48):
        return "Cloudy"
    if temp_c >= 38.0:
        return "Hot"
    if temp_c <= 22.0:
        return "Cold"
    return "Clear"


def _historical_fallback_weather(dates: list[date]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Compute historical monthly average Nagpur weather from 2024-2025 raw CSV."""
    raw = read_csv_safe(
        config.RAW_SALES_CSV,
        usecols=["date", "temperature_c", "rainfall_mm", "humidity_pct", "weather_condition"],
    ).drop_duplicates("date")
    raw["month_num"] = pd.to_datetime(raw["date"]).dt.month
    by_m = {}
    for m, grp in raw.groupby("month_num"):
        temp_m = round(float(grp["temperature_c"].astype(float).mean()), 1)
        rain_m = round(float(grp["rainfall_mm"].astype(float).mean()), 1)
        hum_m = round(float(grp["humidity_pct"].astype(float).mean()), 1)
        mode_cond = str(grp["weather_condition"].astype(str).mode().iloc[0])
        by_m[int(m)] = {
            "temperature_c": temp_m,
            "rainfall_mm": rain_m,
            "humidity_pct": hum_m,
            "weather_condition": mode_cond,
        }
    out = {d.isoformat(): dict(by_m[d.month]) for d in dates}
    meta = {
        "weather_source": "historical_monthly_fallback",
        "is_live_weather": False,
        "location": f"Nagpur ({NAGPUR_LAT}, {NAGPUR_LON})",
        "note": "Live Open-Meteo API unavailable or blocked; using 2024-2025 monthly average Nagpur weather.",
    }
    return out, meta


def fetch_nagpur_weather_forecast(
    dates: list[date],
    *,
    timeout_sec: float = 8.0,
    force_fallback: bool = False,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Fetch 8-day Nagpur forecast from Open-Meteo (no key). Falls back cleanly if blocked."""
    if force_fallback:
        return _historical_fallback_weather(dates)

    # Request up to 16 days to cover today + 7 days safely
    forecast_days = max(8, min(16, (max(dates) - date.today()).days + 2)) if dates else 8
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={NAGPUR_LAT}&longitude={NAGPUR_LON}"
        f"&daily=temperature_2m_max,precipitation_sum,relative_humidity_2m_mean,weather_code"
        f"&timezone=Asia%2FKolkata&forecast_days={forecast_days}"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "KitchenIQ-POC/1.0"})
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        daily = payload["daily"]
        by_date: dict[str, dict[str, Any]] = {}
        for i, dt_str in enumerate(daily["time"]):
            temp_c = round(float(daily["temperature_2m_max"][i]), 1)
            rain_mm = round(float(daily["precipitation_sum"][i] or 0.0), 1)
            hum_pct = round(float(daily["relative_humidity_2m_mean"][i] or 50.0), 1)
            w_code = int(daily["weather_code"][i] or 0)
            by_date[str(dt_str)] = {
                "temperature_c": temp_c,
                "rainfall_mm": rain_mm,
                "humidity_pct": hum_pct,
                "weather_condition": _wmo_to_condition(w_code, temp_c, rain_mm),
            }
        # Verify every requested date is covered; otherwise fall back per missing date
        fb_map, _ = _historical_fallback_weather(dates)
        result: dict[str, dict[str, Any]] = {}
        used_fb = 0
        for d in dates:
            ds = d.isoformat()
            if ds in by_date:
                result[ds] = by_date[ds]
            else:
                result[ds] = fb_map[ds]
                used_fb += 1
        meta = {
            "weather_source": "open_meteo_live" if used_fb == 0 else "open_meteo_partial_fallback",
            "is_live_weather": True,
            "location": f"Nagpur ({NAGPUR_LAT}, {NAGPUR_LON})",
            "api_provider": "Open-Meteo (no API key)",
            "temperature_mapping": "daily temperature_2m_max (closest match to raw Nagpur daytime temperature_c)",
            "fallback_days_count": used_fb,
        }
        return result, meta
    except Exception as exc:
        logger.warning("Open-Meteo weather fetch failed (%s: %s) -> using labelled historical fallback", type(exc).__name__, exc)
        out, meta = _historical_fallback_weather(dates)
        meta["fetch_error"] = f"{type(exc).__name__}: {exc}"
        return out, meta
