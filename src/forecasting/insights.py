"""Manager/Owner-only Waste & Food-Cost Analytics (never exposed to Customer view).

Uses strictly existing repo data:
- stock_ledger_events (event_type == 'waste') × ingredients.csv default_unit_cost
- ledger_batches (expired qty excluded) × default_unit_cost (expired stock value at risk)
- recipes.csv × default_unit_cost vs latest regular_price from live_forecast_today.csv
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from src import config
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger


def build_waste_and_margin_insights(
    *,
    outlet_id: str,
    ledger: StockLedger,
    forecast_df: pd.DataFrame,
    today: date | None = None,
) -> dict[str, Any]:
    from src.orders import sales_progress
    from src.perf_cache import read_csv_cached
    today_d = today if today is not None else sales_progress.today_local_date()
    ing_df = read_csv_cached(config.SIMULATED_DATA_DIR / "ingredients.csv")
    cost_map = {str(r.ingredient_id): float(r.default_unit_cost) for r in ing_df.itertuples(index=False)}
    name_map = {str(r.ingredient_id): str(r.ingredient_name) for r in ing_df.itertuples(index=False)}
    unit_map = {str(r.ingredient_id): str(r.unit) for r in ing_df.itertuples(index=False)}

    # 1. Waste events cost breakdown
    events = ledger.get_events(outlet_id, limit=500)
    waste_by_ing: dict[str, dict[str, Any]] = {}
    total_waste_inr = 0.0
    waste_event_count = 0
    for ev in events:
        if str(ev["event_type"]) != "waste":
            continue
        waste_event_count += 1
        iid = str(ev["ingredient_id"])
        qty_wasted = abs(float(ev["qty_delta"]))
        unit_cost = cost_map.get(iid, 0.0)
        cost_inr = qty_wasted * unit_cost
        total_waste_inr += cost_inr
        entry = waste_by_ing.setdefault(
            iid,
            {
                "ingredient_id": iid,
                "ingredient_name": name_map.get(iid, iid),
                "unit": unit_map.get(iid, str(ev["unit"])),
                "qty_wasted": 0.0,
                "unit_cost_inr": round(unit_cost, 2),
                "waste_cost_inr": 0.0,
                "event_count": 0,
            },
        )
        entry["qty_wasted"] += qty_wasted
        entry["waste_cost_inr"] += cost_inr
        entry["event_count"] += 1

    top_wasted = sorted(waste_by_ing.values(), key=lambda x: -x["waste_cost_inr"])
    for item in top_wasted:
        item["qty_wasted"] = round(item["qty_wasted"], 3)
        item["waste_cost_inr"] = round(item["waste_cost_inr"], 2)

    # 2. Expired stock currently sitting in ledger (value lost/at risk)
    balances = ledger.get_estimated_balances(outlet_id, as_of_date=today_d.isoformat()) if ledger.has_stock_data(outlet_id) else []
    expired_value_inr = 0.0
    expired_items: list[dict[str, Any]] = []
    for b in balances:
        exp_q = float(b["expired_qty_excluded"])
        if exp_q > 0.0:
            iid = str(b["ingredient_id"])
            val = round(exp_q * cost_map.get(iid, 0.0), 2)
            expired_value_inr += val
            expired_items.append({
                "ingredient_id": iid,
                "ingredient_name": b["ingredient_name"],
                "expired_qty": round(exp_q, 3),
                "unit": b["unit"],
                "value_inr": val,
            })

    # 3. Dish food-cost % and gross margin (using latest regular_price + standardized recipes.csv)
    recipes = read_csv_safe(config.RECIPES_CSV)
    fc_o = forecast_df.loc[forecast_df["outlet_id"].astype(str) == str(outlet_id)].copy()
    dish_rows: list[dict[str, Any]] = []
    if not fc_o.empty:
        first_date = sorted(fc_o["date"].astype(str).unique())[0]
        latest = fc_o.loc[fc_o["date"].astype(str) == first_date].drop_duplicates("menu_item_id")
        rec_cost_by_dish: dict[str, float] = {}
        for r in recipes.itertuples(index=False):
            did = str(r.menu_item_id)
            rec_cost_by_dish[did] = rec_cost_by_dish.get(did, 0.0) + float(r.qty_per_serving) * cost_map.get(str(r.ingredient_id), 0.0)

        for r in latest.itertuples(index=False):
            did = str(r.menu_item_id)
            price = float(r.regular_price)
            food_cost = rec_cost_by_dish.get(did, 0.0)
            margin_inr = price - food_cost
            food_cost_pct = (100.0 * food_cost / price) if price > 0 else 0.0
            dish_rows.append({
                "menu_item_id": did,
                "menu_item_name": str(r.menu_item_name),
                "category": str(r.category),
                "regular_price_inr": round(price, 2),
                "recipe_cost_inr": round(food_cost, 2),
                "gross_margin_inr": round(margin_inr, 2),
                "food_cost_pct": round(food_cost_pct, 1),
                "is_high_food_cost": food_cost_pct > 40.0,
            })
        dish_rows.sort(key=lambda x: -x["food_cost_pct"])

    avg_fc_pct = (
        round(sum(d["food_cost_pct"] for d in dish_rows) / len(dish_rows), 1)
        if dish_rows
        else 0.0
    )

    return {
        "outlet_id": outlet_id,
        "today": today_d.isoformat(),
        "waste_summary": {
            "total_waste_cost_inr": round(total_waste_inr, 2),
            "waste_event_count": waste_event_count,
            "expired_value_inr": round(expired_value_inr, 2),
            "expired_items": expired_items,
            "top_wasted_ingredients": top_wasted[:10],
        },
        "margin_summary": {
            "dish_count": len(dish_rows),
            "avg_food_cost_pct": avg_fc_pct,
            "high_food_cost_count": sum(1 for d in dish_rows if d["is_high_food_cost"]),
            "dishes": dish_rows,
        },
        "disclaimer": "Uses standardized recipes.csv and default_unit_cost assumptions (synthetic data). Not audited accounting figures.",
    }
