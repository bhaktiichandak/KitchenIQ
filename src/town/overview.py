"""Read-only Town Dashboard aggregator reusing existing single-outlet definitions verbatim.

SOURCE & PARITY GUARANTEE:
- Expected sales today: ``live_forecast_today.csv`` P50 revenue & plates (same as ``Today``).
- Sold so far today: ``CustomerOrderStore.get_real_daily_sales`` + ``compute_sales_progress``.
- Shortage counts & triggers: ``compute_shortage_risk_and_actions`` (frozen ``baseline_sS`` − ``on_order``).
- Near-expiry stock: unexpired batches with ``0 <= days_left <= 3`` (same FEFO window as ``Stock`` / ``Expiry Offers``).
- Waste (last 7 days): ``stock_ledger_events`` where ``event_type == 'waste'`` × ``ingredients.csv default_unit_cost``
  (same formula as ``insights.py``, filtered to ``[today-6d, today]``).
- 7-day historical sales trend: ``restaurant_sales_2026_synthetic.csv`` (and raw 2024–2025 if needed) × dish price.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal

import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR, EXTENDED_SYNTH_SALES_CSV
from src.forecasting.insights import build_waste_and_margin_insights
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.io_utils import read_csv_safe
from src.ledger.shortage_risk import compute_shortage_risk_and_actions
from src.ledger.stock_ledger import StockLedger
from src.orders.sales_progress import compute_sales_progress, today_local_str
from src.orders.store import CustomerOrderStore

OUTLET_IDS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")

# Server-side status rules (returned verbatim for hover tooltips — React never hardcodes these!)
WASTE_AMBER_THRESHOLD_INR = 500.0
WASTE_RED_THRESHOLD_INR = 2000.0
NEAR_EXPIRY_RED_THRESHOLD_INR = 10000.0
SURPLUS_DAYS_OF_COVER = 7.0
NEAR_EXPIRY_WINDOW_DAYS = 3

STATUS_RULES = {
    "sales_vs_forecast": (
        "Neutral when no real QR orders exist today. With orders: Green ≥ 70% of forecast, "
        "Amber 30–69%, Red < 30%."
    ),
    "stock_value": "Neutral when no stock is loaded; Green when ledger stock is loaded.",
    "waste_7d": (
        f"Green ≤ ₹{WASTE_AMBER_THRESHOLD_INR:,.0f}, "
        f"Amber ₹{WASTE_AMBER_THRESHOLD_INR + 1:,.0f}–₹{WASTE_RED_THRESHOLD_INR:,.0f}, "
        f"Red > ₹{WASTE_RED_THRESHOLD_INR:,.0f} (last 7 days)."
    ),
    "shortage_count": "Green = 0 reorder triggers, Amber = 1+ non-critical triggers, Red = 1+ critical shortages.",
    "expiry_risk": (
        f"Green = ₹0 near-expiry & ₹0 expired, "
        f"Amber = near-expiry (0–{NEAR_EXPIRY_WINDOW_DAYS}d) < ₹{NEAR_EXPIRY_RED_THRESHOLD_INR:,.0f}, "
        f"Red = expired stock > ₹0 OR near-expiry ≥ ₹{NEAR_EXPIRY_RED_THRESHOLD_INR:,.0f}."
    ),
    "overall": (
        "Red if stock data missing, any critical shortage, expired stock > ₹0, "
        f"or 7d waste > ₹{WASTE_RED_THRESHOLD_INR:,.0f}; Amber if any reorder trigger, near-expiry > ₹0, "
        f"or 7d waste > ₹{WASTE_AMBER_THRESHOLD_INR:,.0f}; else Green."
    ),
}


def _load_outlet_names() -> dict[str, str]:
    path = config.SIMULATED_DATA_DIR / "outlets.csv"
    if not path.exists():
        return {oid: oid for oid in OUTLET_IDS}
    from src.perf_cache import read_csv_cached
    df = read_csv_cached(path)
    return {str(r.outlet_id): str(r.outlet_name) for r in df.itertuples(index=False)}


def _load_7d_synthetic_sales_by_outlet(today_d: date) -> tuple[dict[str, list[dict[str, Any]]], str]:
    """Past 7 completed days [today-7d .. today-1d] from synthetic sales × regular_price."""
    from src.perf_cache import read_csv_cached
    end_d = today_d - timedelta(days=1)
    start_d = today_d - timedelta(days=7)
    s_str = start_d.isoformat()
    e_str = end_d.isoformat()
    dates = [(start_d + timedelta(days=i)).isoformat() for i in range(7)]

    frames: list[pd.DataFrame] = []
    if start_d.year <= 2025 and config.RAW_SALES_CSV.exists():
        raw = read_csv_cached(config.RAW_SALES_CSV)
        price_col = "regular_price" if "regular_price" in raw.columns else "selling_price"
        sub = raw.loc[(raw["date"] >= s_str) & (raw["date"] <= e_str)]
        if not sub.empty:
            frames.append(sub[["date", "outlet_id", "demand_quantity", price_col]].rename(columns={price_col: "unit_price"}))
    if EXTENDED_SYNTH_SALES_CSV.exists():
        ext = read_csv_cached(EXTENDED_SYNTH_SALES_CSV)
        price_col = "regular_price" if "regular_price" in ext.columns else "selling_price"
        sub = ext.loc[(ext["date"] >= s_str) & (ext["date"] <= e_str)]
        if not sub.empty:
            frames.append(sub[["date", "outlet_id", "demand_quantity", price_col]].rename(columns={price_col: "unit_price"}))

    empty = {oid: [{"date": d, "revenue_inr": 0.0, "plates": 0.0} for d in dates] for oid in OUTLET_IDS}
    if not frames:
        return empty, f"{s_str} to {e_str}"

    df = pd.concat(frames, ignore_index=True)
    df["date_str"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    win = df.loc[(df["date_str"] >= s_str) & (df["date_str"] <= e_str)].copy()
    win["demand_quantity"] = win["demand_quantity"].astype(float)
    win["unit_price"] = win["unit_price"].astype(float)
    win["revenue_inr"] = win["demand_quantity"] * win["unit_price"]
    agg = win.groupby(["outlet_id", "date_str"], as_index=False)[["revenue_inr", "demand_quantity"]].sum()

    lookup = {
        (str(r.outlet_id), str(r.date_str)): (round(float(r.revenue_inr), 2), round(float(r.demand_quantity), 1))
        for r in agg.itertuples(index=False)
    }
    out: dict[str, list[dict[str, Any]]] = {}
    for oid in OUTLET_IDS:
        out[oid] = [
            {
                "date": d,
                "revenue_inr": lookup.get((oid, d), (0.0, 0.0))[0],
                "plates": lookup.get((oid, d), (0.0, 0.0))[1],
            }
            for d in dates
        ]
    return out, f"{s_str} to {e_str}"


def _daily_waste_7d(
    ledger: StockLedger,
    outlet_id: str,
    cost_map: dict[str, float],
    today_d: date,
) -> tuple[float, list[dict[str, Any]]]:
    """Exact waste cost (INR) over the last 7 days [today-6d .. today], reusing insights.py cost formula."""
    start_d = today_d - timedelta(days=6)
    dates = [(start_d + timedelta(days=i)).isoformat() for i in range(7)]
    by_day: dict[str, float] = {d: 0.0 for d in dates}
    events = ledger.get_events(outlet_id, limit=500)
    for ev in events:
        if str(ev["event_type"]) != "waste":
            continue
        ed = str(ev["event_date"])[:10]
        if ed not in by_day:
            continue
        iid = str(ev["ingredient_id"])
        qty_wasted = abs(float(ev["qty_delta"]))
        by_day[ed] += qty_wasted * cost_map.get(iid, 0.0)
    series = [{"date": d, "waste_cost_inr": round(by_day[d], 2)} for d in dates]
    total = round(sum(x["waste_cost_inr"] for x in series), 2)
    return total, series


def build_town_overview(
    *,
    ledger: StockLedger,
    order_store: CustomerOrderStore,
    approvals_db_path,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
) -> dict[str, Any]:
    """Build read-only Town Dashboard payload across all 5 outlets."""
    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    today_str = today_d.isoformat()
    sale_date_local = today_local_str() if today is None else today_str

    src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
    fc_path = src_dir / "live_forecast_today.csv"
    fc_df = read_csv_safe(fc_path) if fc_path.exists() else pd.DataFrame()
    if not fc_df.empty:
        for col in ("p10", "p50", "p90", "revenue_p50_inr"):
            if col in fc_df.columns:
                fc_df[col] = fc_df[col].astype(float)

    ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    cost_map = {str(r.ingredient_id): float(r.default_unit_cost) for r in ing_df.itertuples(index=False)}
    name_map = {str(r.ingredient_id): str(r.ingredient_name) for r in ing_df.itertuples(index=False)}
    unit_map = {str(r.ingredient_id): str(r.unit) for r in ing_df.itertuples(index=False)}
    outlet_names = _load_outlet_names()

    order_store.sync_real_daily_sales()
    sales_7d_map, sales_window_label = _load_7d_synthetic_sales_by_outlet(today_d)

    outlets_summary: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    # ingredient_id -> {outlet_id: cell}
    ing_matrix_map: dict[str, dict[str, dict[str, Any]]] = {
        str(r.ingredient_id): {} for r in ing_df.itertuples(index=False)
    }

    tot_expected_rev = 0.0
    tot_expected_plates = 0.0
    tot_sold_rev = 0.0
    tot_sold_units = 0
    tot_real_orders = 0
    tot_near_expiry_val = 0.0
    tot_waste_7d = 0.0
    outlets_with_alerts = 0
    any_demo_stock = False
    fc_date_used = today_str

    for oid in OUTLET_IDS:
        oname = outlet_names.get(oid, oid)
        has_stock = ledger.has_stock_data(oid)
        is_demo_outlet = False

        # 1. Forecast today (exact same slice as Today / sales_progress)
        fc_o = fc_df.loc[fc_df["outlet_id"].astype(str) == oid] if not fc_df.empty else pd.DataFrame()
        if not fc_o.empty:
            fc_today = fc_o.loc[fc_o["date"].astype(str) == today_str]
            use_fc = fc_today if not fc_today.empty else fc_o.loc[fc_o["date"].astype(str) == str(fc_o["date"].astype(str).min())]
            fc_date_used = str(use_fc["date"].iloc[0])
            exp_rev = round(float(use_fc["revenue_p50_inr"].sum()), 2)
            exp_plates = round(float(use_fc["p50"].sum()), 1)
        else:
            exp_rev = 0.0
            exp_plates = 0.0

        # 2. Sold so far today (exact same function as Today)
        real_rows = order_store.get_real_daily_sales(outlet_id=oid, sale_date=sale_date_local)
        o_stats = order_store.get_today_order_stats(outlet_id=oid, sale_date=sale_date_local)
        prog = compute_sales_progress(
            outlet_id=oid,
            real_rows_today=real_rows,
            real_order_count_today=o_stats["real_order_count_today"],
            open_orders_count=o_stats["open_orders_count"],
            open_orders_units=o_stats["open_orders_units"],
            forecast_units_p50=exp_plates,
            forecast_revenue_p50_inr=exp_rev,
            sale_date=sale_date_local,
        )
        sold_rev = float(prog["sold_net_revenue_inr"])
        sold_units = int(prog["sold_units_so_far"])
        real_order_cnt = int(prog["real_order_count_today"])
        pct_of_fc = float(prog["pct_of_full_day_revenue"])

        if real_order_cnt == 0:
            sales_status = "neutral"
            sales_note = "No live orders today"
        elif pct_of_fc >= 70.0:
            sales_status = "green"
            sales_note = f"{pct_of_fc:.1f}% of forecast"
        elif pct_of_fc >= 30.0:
            sales_status = "amber"
            sales_note = f"{pct_of_fc:.1f}% of forecast"
        else:
            sales_status = "red"
            sales_note = f"{pct_of_fc:.1f}% of forecast"

        # 3. Stock value, near-expiry value, expired value, shortage triggers, waste 7d
        usable_stock_val = 0.0
        near_expiry_val = 0.0
        near_expiry_batch_count = 0
        expired_val = 0.0
        shortage_count = 0
        critical_shortage_count = 0
        waste_7d = 0.0
        waste_series = [{"date": (today_d - timedelta(days=6 - i)).isoformat(), "waste_cost_inr": 0.0} for i in range(7)]

        if has_stock:
            batches_df = ledger.get_batches_df(oid)
            if not batches_df.empty and "is_demo" in batches_df.columns:
                is_demo_outlet = bool(int(batches_df["is_demo"].astype(int).max()) == 1)
                if is_demo_outlet:
                    any_demo_stock = True

            # Usable & near-expiry stock value (exclude expired days_left < 0)
            near_exp_qty_by_ing: dict[str, float] = {}
            for b in batches_df.itertuples(index=False):
                rem = float(b.available_qty)
                if rem <= 0.0:
                    continue
                iid = str(b.ingredient_id)
                ucost = cost_map.get(iid, 0.0)
                exp_s = str(b.expiry_date)[:10]
                try:
                    d_left = (date.fromisoformat(exp_s) - today_d).days
                except ValueError:
                    continue
                if d_left < 0:
                    continue
                usable_stock_val += rem * ucost
                if 0 <= d_left <= NEAR_EXPIRY_WINDOW_DAYS:
                    near_expiry_val += rem * ucost
                    near_expiry_batch_count += 1
                    near_exp_qty_by_ing[iid] = near_exp_qty_by_ing.get(iid, 0.0) + rem

            usable_stock_val = round(usable_stock_val, 2)
            near_expiry_val = round(near_expiry_val, 2)

            # Expired value matches insights.py verbatim
            if not fc_df.empty:
                ins = build_waste_and_margin_insights(outlet_id=oid, ledger=ledger, forecast_df=fc_df, today=today_d)
                expired_val = round(float(ins["waste_summary"]["expired_value_inr"]), 2)
            else:
                bals = ledger.get_estimated_balances(oid, as_of_date=today_str)
                expired_val = round(sum(float(b["expired_qty_excluded"]) * cost_map.get(str(b["ingredient_id"]), 0.0) for b in bals), 2)

            # Shortage count & triggers match Today's Actions / Orders verbatim
            act = compute_shortage_risk_and_actions(
                outlet_id=oid,
                ledger=ledger,
                mode=mode,
                today=today_d,
                forecast_df=fc_df if not fc_df.empty else None,
                approvals_db_path=approvals_db_path,
            )
            triggers = act.get("actions_to_order", [])
            shortage_count = len(triggers)
            critical_shortage_count = sum(1 for r in triggers if str(r.get("risk_class")) == "critical")

            waste_7d, waste_series = _daily_waste_7d(ledger, oid, cost_map, today_d)

            # Priority alerts for this outlet
            for r in triggers:
                est_cost = round(float(r.get("estimated_po_cost_inr", 0.0)), 2)
                sev = "red" if str(r.get("risk_class")) == "critical" else "amber"
                alerts.append({
                    "id": f"{oid}-shortage-{r['ingredient_id']}",
                    "outlet_id": oid,
                    "outlet_name": oname,
                    "type": "shortage",
                    "severity": sev,
                    "title": f"{r['ingredient_name']} running low ({r['days_of_cover']}d cover)",
                    "detail": f"Est. PO: ₹{est_cost:,.0f} ({r['suggested_order_qty']} {r['unit']})",
                    "impact_inr": est_cost,
                    "target_screen": "orders",
                })
            if near_expiry_val > 0.0:
                alerts.append({
                    "id": f"{oid}-near-expiry",
                    "outlet_id": oid,
                    "outlet_name": oname,
                    "type": "near_expiry",
                    "severity": "red" if near_expiry_val >= NEAR_EXPIRY_RED_THRESHOLD_INR else "amber",
                    "title": f"{near_expiry_batch_count} batch(es) expiring within {NEAR_EXPIRY_WINDOW_DAYS} days",
                    "detail": f"Near-expiry usable stock value: ₹{near_expiry_val:,.0f}",
                    "impact_inr": near_expiry_val,
                    "target_screen": "stock",
                })
            if expired_val > 0.0:
                alerts.append({
                    "id": f"{oid}-expired",
                    "outlet_id": oid,
                    "outlet_name": oname,
                    "type": "expired",
                    "severity": "red",
                    "title": "Expired stock waiting to be discarded",
                    "detail": f"Excluded expired value: ₹{expired_val:,.0f}",
                    "impact_inr": expired_val,
                    "target_screen": "stock",
                })

            # Populate Ingredient × Outlet matrix from act["items"]
            item_lookup = {str(r["ingredient_id"]): r for r in act.get("items", [])}
            trigger_ids = {str(r["ingredient_id"]) for r in triggers}
            for iid in ing_matrix_map:
                r = item_lookup.get(iid)
                if r is None:
                    ing_matrix_map[iid][oid] = {"status": "no_data", "qty": 0.0, "days_of_cover": None, "near_expiry_qty": 0.0}
                    continue
                cover = float(r.get("days_of_cover", 0.0))
                stock_q = float(r.get("estimated_stock_qty", 0.0))
                ne_q = round(near_exp_qty_by_ing.get(iid, 0.0), 2)
                if iid in trigger_ids or cover < 1.0:
                    st = "shortage"
                elif ne_q > 0.0:
                    st = "near_expiry"
                elif cover > SURPLUS_DAYS_OF_COVER:
                    st = "surplus"
                else:
                    st = "ok"
                ing_matrix_map[iid][oid] = {
                    "status": st,
                    "qty": round(stock_q, 2),
                    "days_of_cover": round(cover, 1) if cover < 900 else None,
                    "near_expiry_qty": ne_q,
                }
        else:
            alerts.append({
                "id": f"{oid}-no-stock",
                "outlet_id": oid,
                "outlet_name": oname,
                "type": "missing_data",
                "severity": "red",
                "title": "No stock count loaded",
                "detail": "Load DEMO stock or import a stock CSV to monitor shortages and expiry.",
                "impact_inr": 0.0,
                "target_screen": "stock",
            })
            for iid in ing_matrix_map:
                ing_matrix_map[iid][oid] = {"status": "no_data", "qty": 0.0, "days_of_cover": None, "near_expiry_qty": 0.0}

        # Colour statuses per metric
        shortage_status = "red" if critical_shortage_count > 0 else ("amber" if shortage_count > 0 else ("neutral" if not has_stock else "green"))
        expiry_status = (
            "neutral" if not has_stock
            else ("red" if (expired_val > 0.0 or near_expiry_val >= NEAR_EXPIRY_RED_THRESHOLD_INR) else ("amber" if near_expiry_val > 0.0 else "green"))
        )
        waste_status = (
            "neutral" if not has_stock
            else ("red" if waste_7d > WASTE_RED_THRESHOLD_INR else ("amber" if waste_7d > WASTE_AMBER_THRESHOLD_INR else "green"))
        )
        stock_status = "green" if has_stock else "red"

        if (not has_stock) or critical_shortage_count > 0 or expired_val > 0.0 or waste_7d > WASTE_RED_THRESHOLD_INR or near_expiry_val >= NEAR_EXPIRY_RED_THRESHOLD_INR:
            overall_status = "red"
        elif shortage_count > 0 or near_expiry_val > 0.0 or waste_7d > WASTE_AMBER_THRESHOLD_INR:
            overall_status = "amber"
        else:
            overall_status = "green"

        has_alert = overall_status in ("red", "amber")
        if has_alert:
            outlets_with_alerts += 1

        tot_expected_rev += exp_rev
        tot_expected_plates += exp_plates
        tot_sold_rev += sold_rev
        tot_sold_units += sold_units
        tot_real_orders += real_order_cnt
        tot_near_expiry_val += near_expiry_val
        tot_waste_7d += waste_7d

        outlets_summary.append({
            "outlet_id": oid,
            "outlet_name": oname,
            "has_stock_data": has_stock,
            "is_demo_stock": is_demo_outlet,
            "overall_status": overall_status,
            "expected_sales_today_inr": exp_rev,
            "expected_plates_today": exp_plates,
            "sold_so_far_today_inr": sold_rev,
            "sold_units_today": sold_units,
            "real_order_count_today": real_order_cnt,
            "pct_of_forecast_today": pct_of_fc,
            "sales_status": sales_status,
            "sales_note": sales_note,
            "stock_value_inr": usable_stock_val,
            "stock_status": stock_status,
            "waste_7d_inr": waste_7d,
            "waste_status": waste_status,
            "shortage_count": shortage_count,
            "critical_shortage_count": critical_shortage_count,
            "shortage_status": shortage_status,
            "near_expiry_value_inr": near_expiry_val,
            "near_expiry_batch_count": near_expiry_batch_count,
            "expired_value_inr": expired_val,
            "expiry_status": expiry_status,
            "sales_7d_series": sales_7d_map[oid],
            "waste_7d_series": waste_series,
        })

    # Sort priority alerts: severity (red before amber), then highest ₹ impact first
    alerts.sort(key=lambda a: (0 if a["severity"] == "red" else 1, -float(a["impact_inr"]), a["outlet_id"]))

    # Build Ingredient × Outlet matrix rows
    ingredient_matrix: list[dict[str, Any]] = []
    for iid in sorted(ing_matrix_map.keys()):
        cells = ing_matrix_map[iid]
        statuses = {c["status"] for c in cells.values()}
        has_shortage = "shortage" in statuses
        has_surplus = "surplus" in statuses
        has_near_expiry = "near_expiry" in statuses
        is_imbalanced = has_shortage and (has_surplus or has_near_expiry)
        ingredient_matrix.append({
            "ingredient_id": iid,
            "ingredient_name": name_map.get(iid, iid),
            "unit": unit_map.get(iid, ""),
            "has_shortage": has_shortage,
            "has_surplus": has_surplus,
            "has_near_expiry": has_near_expiry,
            "is_imbalanced": is_imbalanced,
            "outlets": cells,
        })
    ingredient_matrix.sort(key=lambda x: (0 if x["is_imbalanced"] else (1 if x["has_shortage"] else 2), x["ingredient_name"]))

    tot_expected_rev = round(tot_expected_rev, 2)
    tot_expected_plates = round(tot_expected_plates, 1)
    tot_sold_rev = round(tot_sold_rev, 2)
    tot_near_expiry_val = round(tot_near_expiry_val, 2)
    tot_waste_7d = round(tot_waste_7d, 2)

    fc_source = f"{mode}:live_forecast_today.csv (P50)"
    kpis = [
        {
            "key": "expected_sales_today",
            "label": "Expected sales today",
            "value_inr": tot_expected_rev,
            "sub_text": f"{tot_expected_plates:,.1f} expected plates across 5 outlets",
            "data_source": fc_source,
            "as_of_date": fc_date_used,
            "is_demo_or_synthetic": mode == "synthetic",
            "badge": "Synthetic" if mode == "synthetic" else "Uploaded + model",
        },
        {
            "key": "sold_so_far_today",
            "label": "Sold so far today",
            "value_inr": tot_sold_rev,
            "sub_text": (
                f"{tot_sold_units} plates from {tot_real_orders} real QR order(s)"
                if tot_real_orders > 0
                else "No live QR orders today yet"
            ),
            "data_source": "customer_orders_v1.sqlite (real_daily_sales)",
            "as_of_date": sale_date_local,
            "is_demo_or_synthetic": False,
            "badge": "Real QR orders",
        },
        {
            "key": "outlets_with_alerts",
            "label": "Outlets with alerts",
            "value_count": outlets_with_alerts,
            "value_of": len(OUTLET_IDS),
            "sub_text": f"{len(alerts)} active alert(s) across town",
            "data_source": "ledger_v1.sqlite + baseline_sS",
            "as_of_date": today_str,
            "is_demo_or_synthetic": any_demo_stock,
            "badge": "Demo/synthetic" if any_demo_stock else "Live ledger",
        },
        {
            "key": "near_expiry_value",
            "label": "Near-expiry stock value",
            "value_inr": tot_near_expiry_val,
            "sub_text": f"Usable batches expiring in 0–{NEAR_EXPIRY_WINDOW_DAYS} days",
            "data_source": "ledger_v1.sqlite × ingredients.csv",
            "as_of_date": today_str,
            "is_demo_or_synthetic": any_demo_stock,
            "badge": "Demo/synthetic" if any_demo_stock else "Live ledger",
        },
        {
            "key": "waste_7d",
            "label": "Waste (last 7 days)",
            "value_inr": tot_waste_7d,
            "sub_text": f"Recorded waste events ({(today_d - timedelta(days=6)).isoformat()} to {today_str})",
            "data_source": "stock_ledger_events × ingredients.csv",
            "as_of_date": f"{(today_d - timedelta(days=6)).isoformat()} to {today_str}",
            "is_demo_or_synthetic": any_demo_stock,
            "badge": "Demo/synthetic" if any_demo_stock else "Live ledger",
        },
    ]

    from src.forecasting.live_engine import compute_live_staleness
    stale_data = compute_live_staleness(mode=mode, today=today_d)

    return {
        "as_of_date": today_str,
        "forecast_date": fc_date_used,
        "stale_data": stale_data,
        "sales_history_window": sales_window_label,
        "mode": mode,
        "read_only": True,
        "any_demo_stock": any_demo_stock,
        "disclaimer": (
            "Synthetic / demo proof-of-concept data. Hand-made demo imbalances across outlets are for "
            "display only — they are NOT evidence that stock sharing reduces waste; that will be measured separately."
        ),
        "status_rules": STATUS_RULES,
        "kpis": kpis,
        "outlets": outlets_summary,
        "priority_alerts": alerts,
        "ingredient_matrix": ingredient_matrix,
        "sources": {
            "expected_sales": fc_source,
            "sold_so_far": "customer_orders_v1.sqlite (real_daily_sales)",
            "sales_trend_7d": f"restaurant_sales_2026_synthetic.csv ({sales_window_label}, synthetic)",
            "stock_and_waste": "ledger_v1.sqlite × ingredients.csv default_unit_cost",
            "shortages": "compute_shortage_risk_and_actions (frozen baseline_sS − on_order)",
        },
    }
