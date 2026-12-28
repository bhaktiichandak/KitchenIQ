"""Labelled synthetic hourly order generator ('busy_day' and 'slow_day') for Phase 1 demos.

Writes ONLY to ``demo_hourly_orders`` in ``data/simulated/intraday_replan_v1.sqlite``.
NEVER writes to ``customer_orders`` or ``real_daily_sales``.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.intraday.config import DEFAULT_CONFIG, IntradayConfig, default_assumed_curve
from src.intraday.store import IntradayStore


def generate_demo_hourly_rows(
    *,
    day_forecast_df: pd.DataFrame,
    scenario: str,
    through_hour: int = 15,
    seed: int = 2026,
    cfg: IntradayConfig = DEFAULT_CONFIG,
) -> list[dict[str, Any]]:
    """Generate deterministic Poisson-sampled hourly demo orders for completed hours up to ``through_hour``."""
    if scenario not in ("busy_day", "slow_day"):
        raise ValueError("scenario must be 'busy_day' or 'slow_day'.")
    mult = cfg.demo_busy_multiplier if scenario == "busy_day" else cfg.demo_slow_multiplier
    curve = default_assumed_curve()
    rng = np.random.default_rng(int(seed) + (1 if scenario == "busy_day" else 2))

    # Clamp hours to completed service hours (inclusive of through_hour - 1 if within service window)
    last_completed = min(cfg.service_close_hour - 1, max(cfg.service_open_hour, int(through_hour)))
    rows: list[dict[str, Any]] = []
    items = day_forecast_df[["menu_item_id", "menu_item_name", "p50", "regular_price"]].to_dict("records")

    for h in range(cfg.service_open_hour, last_completed + 1):
        share = float(curve.get(h, 0.0))
        if share <= 0.0:
            continue
        for it in items:
            lam = max(0.0, float(it["p50"]) * share * mult)
            qty = int(rng.poisson(lam)) if lam > 0 else 0
            if qty > 0:
                price = float(it["regular_price"])
                rows.append({
                    "hour_local": h,
                    "menu_item_id": str(it["menu_item_id"]),
                    "menu_item_name": str(it["menu_item_name"]),
                    "qty": qty,
                    "revenue_inr": round(qty * price, 2),
                })
    return rows


def seed_demo_day(
    *,
    store: IntradayStore,
    outlet_id: str,
    sale_date: str,
    day_forecast_df: pd.DataFrame,
    scenario: str,
    actor: str,
    actor_role: str,
    through_hour: int = 15,
    seed: int = 2026,
    cfg: IntradayConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Generate and persist labelled demo hourly orders in the isolated demo table."""
    rows = generate_demo_hourly_rows(
        day_forecast_df=day_forecast_df,
        scenario=scenario,
        through_hour=through_hour,
        seed=seed,
        cfg=cfg,
    )
    count = store.replace_demo_orders(
        outlet_id=outlet_id,
        sale_date=sale_date,
        scenario=scenario,
        rows=rows,
        actor=actor,
        actor_role=actor_role,
    )
    total_units = sum(int(r["qty"]) for r in rows)
    total_rev = round(sum(float(r["revenue_inr"]) for r in rows), 2)
    return {
        "outlet_id": outlet_id,
        "sale_date": sale_date,
        "scenario": scenario,
        "is_demo": True,
        "data_source": "demo_hourly_orders",
        "rows_inserted": count,
        "total_units": total_units,
        "total_revenue_inr": total_rev,
        "hours_covered": f"{cfg.service_open_hour:02d}:00–{min(cfg.service_close_hour - 1, max(cfg.service_open_hour, int(through_hour))) + 1:02d}:00",
        "note": (
            "DEMO / SYNTHETIC hourly orders saved in isolated demo_hourly_orders table. "
            "Never written to customer_orders or real_daily_sales. Demo only shows behaviour — "
            "nowcast accuracy cannot be validated until real hourly data exists."
        ),
    }
