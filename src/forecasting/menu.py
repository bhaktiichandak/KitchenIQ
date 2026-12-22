"""Read-only Cafe Menu builder combining live forecast prices, recipes, FEFO stock, and approved expiry offers.

RULES:
- Uses live_forecast_today.csv for latest regular_price (15 of 25 dishes changed price during 2024–2025).
- Uses recipes.csv + unexpired stock ledger balances for dish availability:
  Available / Limited / Unavailable (or 'unknown' when stock is not loaded).
- Approved, unexpired, IN-STOCK expiry offers (status == 'approved', action_type == 'offer',
  days_left >= 0, expiry_date >= today, availability != 'unavailable') appear on menu dishes
  with old/new price, valid_until date, customer label, Limited tag, and copyable message.
- Rejected, expired, or out-of-stock offers strictly disappear from both views.
- Proposed (unapproved) offers never appear as customer discounts or inside "With offer" totals.
- Base forecast numbers (units_p50, revenue_p50_inr) are NEVER mutated; the "With offer"
  comparison is returned as a separate, clearly labelled assumption block.
- build_customer_menu() returns a strict whitelist with ZERO manager, cost, stock, ingredient,
  forecast, or "expiry" data.
"""

from __future__ import annotations

import math
from datetime import date
from functools import lru_cache
from typing import Any

import pandas as pd

from src import config
from src.forecasting.expiry_offers import DEFAULT_CUSTOMER_LABEL
from src.io_utils import read_csv_safe

CATEGORY_ORDER: list[str] = [
    "Starters",
    "North Indian Main Course",
    "Rice & Indo-Chinese",
    "South Indian",
    "Indian Breads",
    "Desserts & Beverages",
]


def _format_short_date(iso_date: str) -> str:
    try:
        d = date.fromisoformat(iso_date[:10])
        return d.strftime("%d %b").lstrip("0")
    except ValueError:
        return iso_date


@lru_cache(maxsize=1)
def _load_dish_metadata() -> dict[str, dict[str, Any]]:
    """Load non-price static dish metadata (dietary_type, meal_type, cuisine, is_seasonal) from raw sales CSV."""
    cols = ["menu_item_id", "dietary_type", "meal_type", "cuisine", "is_seasonal"]
    sales_path = config.RAW_SALES_CSV
    if not sales_path.exists():
        return {}
    df = pd.read_csv(sales_path, usecols=cols)
    df = df.drop_duplicates(subset=["menu_item_id"], keep="last")
    out: dict[str, dict[str, Any]] = {}
    for row in df.itertuples(index=False):
        out[str(row.menu_item_id)] = {
            "dietary_type": str(row.dietary_type),
            "meal_type": str(row.meal_type),
            "cuisine": str(row.cuisine),
            "is_seasonal": bool(row.is_seasonal),
        }
    return out


def _compute_dish_availability(
    dish_id: str,
    today_p50: float,
    recipes_by_dish: dict[str, list[dict[str, Any]]],
    stock_map: dict[str, float] | None,
) -> dict[str, Any]:
    """Derive dish availability strictly from unexpired stock ledger quantities and recipes.csv."""
    if stock_map is None:
        return {
            "status": "unknown",
            "max_servings": None,
            "limiting_ingredient": None,
            "ingredient_count": len(recipes_by_dish.get(dish_id, [])),
        }
    reqs = recipes_by_dish.get(dish_id, [])
    if not reqs:
        return {
            "status": "unknown",
            "max_servings": None,
            "limiting_ingredient": None,
            "ingredient_count": 0,
        }
    min_servings: int | None = None
    limiting_name: str | None = None
    for req in reqs:
        qty_per = float(req["qty_per_serving"])
        if qty_per <= 0:
            continue
        avail = max(0.0, float(stock_map.get(str(req["ingredient_id"]), 0.0)))
        servings = math.floor(avail / qty_per + 1e-9)
        if min_servings is None or servings < min_servings:
            min_servings = servings
            limiting_name = str(req["ingredient_name"])

    if min_servings is None:
        return {
            "status": "unknown",
            "max_servings": None,
            "limiting_ingredient": None,
            "ingredient_count": len(reqs),
        }

    needed_today = max(1, math.ceil(today_p50))
    if min_servings < 1:
        status = "unavailable"
    elif min_servings < needed_today:
        status = "limited"
    else:
        status = "available"

    return {
        "status": status,
        "max_servings": int(min_servings),
        "limiting_ingredient": limiting_name,
        "ingredient_count": len(reqs),
    }


def build_customer_message(
    *,
    outlet_name: str,
    dish_name: str,
    old_price: float,
    new_price: float,
    discount_pct: float,
    valid_until: str,
    customer_label: str = DEFAULT_CUSTOMER_LABEL,
) -> str:
    disc_label = int(round(discount_pct)) if abs(discount_pct - round(discount_pct)) < 1e-6 else discount_pct
    return (
        f"{customer_label} at {outlet_name}: {dish_name} — "
        f"now ₹{new_price:,.2f} (was ₹{old_price:,.2f}, {disc_label}% off)! "
        f"Valid until {_format_short_date(valid_until)}. Limited availability, while supplies last."
    )


def build_cafe_menu(
    *,
    outlet_id: str,
    outlet_name: str,
    today_date: date,
    forecast_df: pd.DataFrame,
    forecast_date_override: str | None = None,
    recipes_df: pd.DataFrame | None = None,
    ledger_balances: list[dict[str, Any]] | None = None,
    expiry_offers_payload: dict[str, Any] | None = None,
    dish_metadata: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the complete Manager menu payload without mutating base forecasts."""
    today_str = today_date.isoformat()
    sub = forecast_df.loc[forecast_df["outlet_id"].astype(str) == str(outlet_id)].copy()
    if sub.empty:
        raise ValueError(f"No forecast rows found for outlet_id={outlet_id}.")

    dates_avail = sorted(sub["date"].astype(str).unique().tolist())
    if forecast_date_override and forecast_date_override in dates_avail:
        fc_date_str = forecast_date_override
    elif today_str in dates_avail:
        fc_date_str = today_str
    else:
        fc_date_str = dates_avail[0]
    today_df = sub.loc[sub["date"].astype(str) == fc_date_str].copy()

    if recipes_df is None:
        recipes_df = read_csv_safe(config.RECIPES_CSV)
    recipes_by_dish: dict[str, list[dict[str, Any]]] = {}
    for row in recipes_df.itertuples(index=False):
        did = str(row.menu_item_id)
        recipes_by_dish.setdefault(did, []).append({
            "ingredient_id": str(row.ingredient_id),
            "ingredient_name": str(row.ingredient_name),
            "qty_per_serving": float(row.qty_per_serving),
            "unit": str(row.unit),
        })

    stock_map: dict[str, float] | None = None
    if ledger_balances is not None:
        stock_map = {
            str(b["ingredient_id"]): float(b["estimated_stock_qty"])
            for b in ledger_balances
        }

    meta_map = dish_metadata if dish_metadata is not None else _load_dish_metadata()

    # Strictly filter offers: ONLY approved, unexpired, in-stock action_type='offer' appear.
    # Rejected, expired, or out-of-stock offers strictly disappear.
    approved_by_dish: dict[str, dict[str, Any]] = {}
    pending_by_dish: dict[str, dict[str, Any]] = {}
    uplift_pct = float((expiry_offers_payload or {}).get("uplift_assumption_pct", 30.0))

    for off in (expiry_offers_payload or {}).get("offers", []):
        if str(off.get("action_type")) != "offer":
            continue
        status = str(off.get("status", ""))
        if status == "rejected":
            continue
        exp_str = str(off.get("expiry_date", ""))[:10]
        try:
            exp_date = date.fromisoformat(exp_str)
        except ValueError:
            continue
        days_left = (exp_date - today_date).days
        if days_left < 0 or int(off.get("days_left", days_left)) < 0:
            continue

        did = str(off["dish_id"])
        if status == "approved":
            existing = approved_by_dish.get(did)
            if existing is None or float(off.get("estimated_rupees_saved_inr", 0.0)) > float(
                existing.get("estimated_rupees_saved_inr", 0.0)
            ):
                approved_by_dish[did] = {**off, "days_left": days_left}
        elif status == "proposed":
            pending_by_dish[did] = {
                "offer_id": str(off["offer_id"]),
                "ingredient_name": str(off["ingredient_name"]),
                "days_left": days_left,
                "discount_pct": float(off["discount_pct"]),
            }

    dishes: list[dict[str, Any]] = []
    active_offers_summary: list[dict[str, Any]] = []
    normal_units_total = 0.0
    normal_rev_total = 0.0
    with_offer_units_total = 0.0
    with_offer_rev_total = 0.0
    approved_offer_count = 0

    for row in today_df.itertuples(index=False):
        did = str(row.menu_item_id)
        dname = str(row.menu_item_name)
        cat = str(row.category)
        reg_price = round(float(row.regular_price), 2)
        p50 = float(row.p50)
        base_rev = float(row.revenue_p50_inr)

        normal_units_total += p50
        normal_rev_total += base_rev

        availability = _compute_dish_availability(did, p50, recipes_by_dish, stock_map)
        meta = meta_map.get(did, {})

        active_offer = None
        off = approved_by_dish.get(did)
        # Out-of-stock (unavailable) dishes NEVER display an active offer!
        if off is not None and availability["status"] != "unavailable":
            approved_offer_count += 1
            disc_pct = float(off["discount_pct"])
            # Server-derived price ONLY (ignore anything else)
            new_price = round(reg_price * (1.0 - disc_pct / 100.0), 2)
            valid_until = str(off["expiry_date"])[:10]
            cust_label = str(off.get("customer_label") or DEFAULT_CUSTOMER_LABEL)
            normal_before_exp = max(float(off.get("normal_plates_before_expiry", p50)), 1e-6)
            extra_needed = max(0.0, float(off.get("extra_plates_needed", 0.0)))
            today_extra = min(p50 * (uplift_pct / 100.0), extra_needed * (p50 / normal_before_exp))

            with_offer_units = p50 + today_extra
            with_offer_rev = with_offer_units * new_price
            with_offer_units_total += with_offer_units
            with_offer_rev_total += with_offer_rev

            cust_msg = build_customer_message(
                outlet_name=outlet_name,
                dish_name=dname,
                old_price=reg_price,
                new_price=new_price,
                discount_pct=disc_pct,
                valid_until=valid_until,
                customer_label=cust_label,
            )

            active_offer = {
                "offer_id": str(off["offer_id"]),
                "customer_label": cust_label,
                "limited_tag": True,
                "discount_pct": disc_pct,
                "original_price_inr": reg_price,
                "new_price_inr": new_price,
                "valid_until": valid_until,
                "customer_message": cust_msg,
                # Manager-only context (stripped in build_customer_menu)
                "reason_ingredient": str(off["ingredient_name"]),
                "batch_label": str(off.get("batch_label") or ""),
                "batch_qty": round(float(off.get("batch_qty", off.get("leftover_qty", 0.0))), 2),
                "days_left": int(off["days_left"]),
                "leftover_qty": round(float(off.get("leftover_qty", 0.0)), 2),
                "unit": str(off.get("unit", "")),
                "leftover_cleared_pct": round(float(off.get("leftover_cleared_pct", 0.0)), 1),
                "assumed_uplift_pct": uplift_pct,
                "estimated_net_benefit_inr": round(float(off.get("estimated_rupees_saved_inr", 0.0)), 2),
                "today_extra_plates_assumed": round(today_extra, 1),
            }
            active_offers_summary.append({
                "offer_id": active_offer["offer_id"],
                "dish_id": did,
                "dish_name": dname,
                "customer_label": cust_label,
                "discount_pct": disc_pct,
                "original_price_inr": reg_price,
                "new_price_inr": new_price,
                "valid_until": valid_until,
                "customer_message": cust_msg,
                "availability_status": availability["status"],
                "reason_ingredient": active_offer["reason_ingredient"],
                "batch_label": active_offer["batch_label"],
                "batch_qty": active_offer["batch_qty"],
                "days_left": active_offer["days_left"],
                "assumed_uplift_pct": uplift_pct,
            })
        else:
            with_offer_units_total += p50
            with_offer_rev_total += base_rev

        show_pending = (
            active_offer is None
            and availability["status"] != "unavailable"
            and pending_by_dish.get(did) is not None
        )

        dishes.append({
            "menu_item_id": did,
            "menu_item_name": dname,
            "category": cat,
            "dietary_type": meta.get("dietary_type", "Veg"),
            "meal_type": meta.get("meal_type", ""),
            "is_seasonal": bool(meta.get("is_seasonal", False)),
            "regular_price_inr": reg_price,
            "availability": availability,
            "active_offer": active_offer,
            "pending_offer": pending_by_dish.get(did) if show_pending else None,
            "forecast_today_p50": round(p50, 1),
            "forecast_today_revenue_inr": round(base_rev, 2),
        })

    def _cat_rank(cat_name: str) -> tuple[int, str]:
        try:
            return (CATEGORY_ORDER.index(cat_name), cat_name)
        except ValueError:
            return (len(CATEGORY_ORDER), cat_name)

    dishes.sort(key=lambda d: (_cat_rank(d["category"]), d["menu_item_name"]))

    categories: list[dict[str, Any]] = []
    seen: dict[str, list[dict[str, Any]]] = {}
    for d in dishes:
        seen.setdefault(d["category"], []).append(d)
    for cat_name in sorted(seen.keys(), key=_cat_rank):
        categories.append({"category": cat_name, "dishes": seen[cat_name]})

    avail_counts = {"available": 0, "limited": 0, "unavailable": 0, "unknown": 0}
    for d in dishes:
        st = str(d["availability"]["status"])
        avail_counts[st] = avail_counts.get(st, 0) + 1

    return {
        "outlet_id": outlet_id,
        "outlet_name": outlet_name,
        "today": today_str,
        "forecast_date": fc_date_str,
        "stock_loaded": stock_map is not None,
        "dish_count": len(dishes),
        "category_count": len(categories),
        "availability_counts": avail_counts,
        "approved_offer_count": approved_offer_count,
        "active_offers": active_offers_summary,
        "categories": categories,
        "offer_comparison": {
            "has_approved_offers": approved_offer_count > 0,
            "approved_offer_count": approved_offer_count,
            "uplift_assumption_pct": uplift_pct,
            "assumption_label": f"Assumed +{uplift_pct:g}% uplift on approved offer dish(es) — not guaranteed.",
            "normal_units_p50": round(normal_units_total, 1),
            "normal_revenue_p50_inr": round(normal_rev_total, 2),
            "with_offer_units_p50": round(with_offer_units_total, 1),
            "with_offer_revenue_p50_inr": round(with_offer_rev_total, 2),
            "delta_units": round(with_offer_units_total - normal_units_total, 1),
            "delta_revenue_inr": round(with_offer_rev_total - normal_rev_total, 2),
        },
        "data_gaps": [
            "No dish descriptions, photos, or structured allergen tags in the source dataset.",
            "Prices reflect the latest regular price (15 of 25 dishes changed price during 2024–2025).",
            "Availability uses standardized recipes.csv assumptions and unexpired stock ledger quantities.",
        ],
    }


def build_customer_menu(manager_menu: dict[str, Any]) -> dict[str, Any]:
    """Strict whitelist serializer for Customer view — ZERO manager, cost, stock, ingredient, forecast, or expiry data."""
    specials: list[dict[str, Any]] = []
    public_categories: list[dict[str, Any]] = []

    for cat in manager_menu.get("categories", []):
        pub_dishes: list[dict[str, Any]] = []
        for d in cat.get("dishes", []):
            avail_status = str(d["availability"]["status"])
            off = d.get("active_offer")
            pub_offer = None
            if off is not None and avail_status != "unavailable":
                pub_offer = {
                    "label": str(off["customer_label"]),
                    "discount_pct": float(off["discount_pct"]),
                    "original_price_inr": float(off["original_price_inr"]),
                    "new_price_inr": float(off["new_price_inr"]),
                    "valid_until": str(off["valid_until"]),
                    "limited_tag": True,
                }
                specials.append({
                    "menu_item_name": str(d["menu_item_name"]),
                    "dietary_type": str(d["dietary_type"]),
                    "category": str(cat["category"]),
                    "label": pub_offer["label"],
                    "discount_pct": pub_offer["discount_pct"],
                    "original_price_inr": pub_offer["original_price_inr"],
                    "new_price_inr": pub_offer["new_price_inr"],
                    "valid_until": pub_offer["valid_until"],
                    "limited_tag": True,
                    "availability_status": avail_status,
                })
            pub_dishes.append({
                "menu_item_name": str(d["menu_item_name"]),
                "dietary_type": str(d["dietary_type"]),
                "is_seasonal": bool(d.get("is_seasonal", False)),
                "regular_price_inr": float(d["regular_price_inr"]),
                "availability_status": avail_status,
                "offer": pub_offer,
            })
        public_categories.append({
            "category": str(cat["category"]),
            "dishes": pub_dishes,
        })

    return {
        "outlet_name": str(manager_menu["outlet_name"]),
        "today": str(manager_menu["today"]),
        "specials": specials,
        "categories": public_categories,
    }
