"""Phase 1 Intraday Replan builder: Morning Plan vs Revised Plan (deterministic, zero LLM math).

Every number comes strictly from Python/SQLite/CSV. Never mutates stock, orders, or trained models.
All proposed actions require explicit manager approval in the existing Orders, Stock, or Transfers screens.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pandas as pd

from src import config
from src.ledger.shortage_risk import compute_expiry_offers_from_df
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.intraday.config import DEFAULT_CONFIG, IntradayConfig
from src.intraday.hourly import (
    evaluate_intraday_series,
    load_hourly_curve_for_outlet,
    load_today_real_hourly_orders,
)
from src.intraday.noon_preregister_config import SAME_DAY_UNMODELLED_NOTE
from src.intraday.scenarios import build_noon_scenarios
from src.intraday.store import IntradayStore
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger
from src.orders.sales_progress import get_business_tz_name
from src.orders.store import CustomerOrderStore
from src.transfers.store import TransferStore
from src.transfers.suggestions import generate_transfer_suggestions

HONESTY_DISCLAIMER = (
    "Nowcast accuracy cannot be validated until real hourly data exists; the demo only shows behaviour. "
    "Staffing and kitchen capacity are not modelled. Never claims a cause for demand changes. "
    "Trained LightGBM model is unchanged; every action requires explicit manager approval."
)


_STATIC_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}


def _file_sig(path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


def _load_static_csv(key: str, path, postprocess=None) -> Any:
    sig = _file_sig(path)
    cached = _STATIC_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    val = read_csv_safe(path)
    if postprocess is not None:
        val = postprocess(val)
    _STATIC_CACHE[key] = (sig, val)
    return val


def load_day_forecast_df(
    *,
    outlet_id: str,
    sale_date: str,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return ``(day_df_for_outlet, full_forecast_df)`` from live_forecast_today.csv (mtime-cached)."""
    src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
    fc_path = src_dir / "live_forecast_today.csv"
    if not fc_path.exists():
        return pd.DataFrame(), pd.DataFrame()

    def _prep_fc(df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["date"] = out["date"].astype(str).str[:10]
        for col in ("point", "p10", "p50", "p90", "regular_price"):
            if col in out.columns:
                out[col] = out[col].astype(float)
        return out

    fc = _load_static_csv(f"fc:{mode}", fc_path, _prep_fc)
    oid = str(outlet_id).strip().upper()
    fc_o = fc.loc[fc["outlet_id"] == oid]
    if fc_o.empty:
        return pd.DataFrame(), fc
    day_df = fc_o.loc[fc_o["date"] == sale_date]
    if day_df.empty:
        # Use earliest horizon date if system date doesn't match stale forecast file (label transparently!)
        first_date = sorted(fc_o["date"].unique().tolist())[0]
        day_df = fc_o.loc[fc_o["date"] == first_date]
    return day_df, fc


def _estimate_runout_hour(
    *,
    usable_qty: float,
    remaining_hours: list[int],
    curve: dict[int, float],
    remaining_share_total: float,
    ing_need_remaining: float,
) -> int | None:
    """Return the first remaining service hour when cumulative remaining need exceeds usable stock."""
    if remaining_share_total <= 0 or ing_need_remaining <= 0:
        return None
    if usable_qty <= 0:
        return remaining_hours[0] if remaining_hours else None
    cum_need = 0.0
    for h in remaining_hours:
        share_frac = float(curve.get(h, 0.0)) / remaining_share_total
        cum_need += ing_need_remaining * share_frac
        if cum_need > usable_qty:
            return h
    return None


def compute_intraday_replan(
    *,
    outlet_id: str,
    order_store: CustomerOrderStore,
    intraday_store: IntradayStore,
    ledger: StockLedger,
    transfer_store: TransferStore | None = None,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    source: Literal["real", "demo"] = "real",
    approvals_db_path=None,
    now_utc: datetime | None = None,
    tz_name: str | None = None,
    cfg: IntradayConfig = DEFAULT_CONFIG,
    log_if_outlier: bool = True,
) -> dict[str, Any]:
    """Compute complete Phase 1 Intraday Replan comparing Morning Plan vs Revised Plan."""
    oid = str(outlet_id).strip().upper()
    tz_label = get_business_tz_name(tz_name)
    tz = ZoneInfo(tz_label)
    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_local = now.astimezone(tz)
    sale_date = now_local.date().isoformat()

    day_df, full_fc_df = load_day_forecast_df(outlet_id=oid, sale_date=sale_date, mode=mode)
    if day_df.empty:
        return {
            "available": False,
            "outlet_id": oid,
            "sale_date": sale_date,
            "timezone": tz_label,
            "message": f"No live forecast found for {oid} (mode='{mode}').",
            "honesty_note": HONESTY_DISCLAIMER,
        }

    forecast_date_used = str(day_df["date"].iloc[0])
    day_p50 = float(day_df["p50"].sum())
    day_p10 = float(day_df["p10"].sum())
    day_p90 = float(day_df["p90"].sum())

    curve, curve_source, learned_days = load_hourly_curve_for_outlet(
        order_store=order_store,
        outlet_id=oid,
        before_date=sale_date,
        tz_name=tz_label,
        cfg=cfg,
    )

    # Strict source separation: real QR orders vs isolated demo_hourly_orders
    demo_scenario: str | None = None
    dish_hour_units: dict[tuple[str, int], float] = {}
    hour_units: dict[int, float] = {}
    hour_rev: dict[int, float] = {}
    order_count = 0
    is_demo = False
    data_source_label = "real_qr_orders"
    last_completed_hour: int | None

    if source == "demo":
        demo_scenario, demo_rows = intraday_store.get_demo_orders(outlet_id=oid, sale_date=sale_date)
        is_demo = True
        data_source_label = f"demo_hourly_orders:{demo_scenario or 'none'}"
        if demo_rows:
            for r in demo_rows:
                h = int(r["hour_local"])
                q = float(r["qty"])
                hour_units[h] = hour_units.get(h, 0.0) + q
                hour_rev[h] = hour_rev.get(h, 0.0) + float(r["revenue_inr"])
                dish_hour_units[(str(r["menu_item_id"]), h)] = dish_hour_units.get((str(r["menu_item_id"]), h), 0.0) + q
                order_count += 1
            last_completed_hour = max(hour_units.keys())
        else:
            last_completed_hour = None
    else:
        hour_units, hour_rev, dish_hour_units, order_count = load_today_real_hourly_orders(
            order_store=order_store,
            outlet_id=oid,
            sale_date=sale_date,
            tz_name=tz_label,
        )
        # COMPLETED hours only — never evaluate the current in-progress hour!
        if now_local.hour <= cfg.service_open_hour:
            last_completed_hour = None
        else:
            last_completed_hour = min(cfg.service_close_hour - 1, now_local.hour - 1)

    eval_res = evaluate_intraday_series(
        day_p50=day_p50,
        day_p10=day_p10,
        day_p90=day_p90,
        hour_units=hour_units,
        hour_rev=hour_rev,
        order_count=order_count,
        curve=curve,
        last_completed_hour=last_completed_hour,
        cfg=cfg,
    )

    # Log flagged outlier day for future retraining labels (preserving any manager reason!)
    anomaly_log: dict[str, Any] | None = None
    if log_if_outlier and eval_res["is_outlier"] and eval_res["outlier_direction"] in ("above", "below"):
        anomaly_log = intraday_store.log_anomaly(
            outlet_id=oid,
            sale_date=sale_date,
            direction=str(eval_res["outlier_direction"]),
            evaluated_through_hour=int(eval_res["last_completed_hour"] or 0),
            completed_hours=int(eval_res["completed_hours"]),
            actual_so_far=float(eval_res["actual_so_far_service_hours"]),
            expected_so_far=float(eval_res["expected_so_far"]),
            miss_pct=float(eval_res["miss_pct"]),
            old_forecast_p50=float(eval_res["morning_day_forecast_p50"]),
            new_forecast_p50=float(eval_res["revised_day_forecast_p50"]),
            multiplier=float(eval_res["applied_multiplier"]),
            data_source=data_source_label,
            is_demo=is_demo,
        )

    # Remaining service hours for Morning vs Revised plan
    rem_hours = [
        h for h in range(cfg.service_open_hour, cfg.service_close_hour)
        if last_completed_hour is None or h > last_completed_hour
    ]
    rem_share_total = sum(float(curve.get(h, 0.0)) for h in rem_hours)
    elapsed_share = float(eval_res["elapsed_share"])
    outlet_mult = float(eval_res["applied_multiplier"])

    # Per-dish prep list ONLY (extra shrinkage toward outlet multiplier / 1.0!)
    prep_rows: list[dict[str, Any]] = []
    morning_dish_rem: dict[str, float] = {}
    revised_dish_rem: dict[str, float] = {}

    for r in day_df.itertuples(index=False):
        mid = str(r.menu_item_id)
        mname = str(r.menu_item_name)
        d_p50 = float(r.p50)
        m_rem = round(d_p50 * rem_share_total, 1)
        if eval_res["is_outlier"] and eval_res["completed_hours"] > 0:
            dish_act = sum(q for (m_k, h_k), q in dish_hour_units.items() if m_k == mid and (last_completed_hour is not None and h_k <= last_completed_hour))
            dish_exp = d_p50 * elapsed_share
            dish_ratio = (dish_act / dish_exp) if dish_exp >= 1.0 else outlet_mult
            w = cfg.dish_extra_shrinkage_weight
            dish_mult_raw = (elapsed_share * dish_ratio + w * outlet_mult) / (elapsed_share + w)
            dish_mult = max(cfg.correction_min, min(cfg.correction_max, dish_mult_raw))
            rev_rem = round(m_rem * dish_mult, 1)
        else:
            dish_mult = 1.0
            rev_rem = m_rem
        morning_dish_rem[mid] = m_rem
        revised_dish_rem[mid] = rev_rem
        prep_rows.append({
            "menu_item_id": mid,
            "menu_item_name": mname,
            "morning_remaining_plates": m_rem,
            "revised_remaining_plates": rev_rem,
            "delta_plates": round(rev_rem - m_rem, 1),
            "dish_multiplier": round(dish_mult, 3),
        })
    prep_rows.sort(key=lambda x: (-abs(x["delta_plates"]), -x["revised_remaining_plates"]))

    # Ingredient run-out hours & proposed actions (read-only; NEVER auto-executed!)
    recipes_rows: list[tuple[str, str, float]] = _load_static_csv(
        "recipes_rows",
        config.RECIPES_CSV,
        lambda df: [(str(r.menu_item_id), str(r.ingredient_id), float(r.qty_per_serving)) for r in df.itertuples(index=False)],
    )
    ing_meta: dict[str, dict[str, Any]] = _load_static_csv(
        "ing_meta",
        config.SIMULATED_DATA_DIR / "ingredients.csv",
        lambda df: df.set_index("ingredient_id").to_dict("index"),
    )
    primary_lt_all: dict[str, dict[str, tuple[str, float]]] = _load_static_csv(
        "primary_lt_all",
        config.SIMULATED_DATA_DIR / "supplier_items.csv",
        lambda df: {
            str(o_id): {
                str(i_id): (
                    str(grp.sort_values(["unit_price", "supplier_id"]).iloc[0]["supplier_id"]),
                    float(grp.sort_values(["unit_price", "supplier_id"]).iloc[0]["lead_time_days_mean"]),
                )
                for i_id, grp in o_grp.groupby("ingredient_id")
            }
            for o_id, o_grp in df.groupby("outlet_id")
        },
    )
    primary_lt: dict[str, tuple[str, float]] = primary_lt_all.get(oid, {})

    ing_morning_rem: dict[str, float] = {}
    ing_revised_rem: dict[str, float] = {}
    for mid, iid, q_ps in recipes_rows:
        ing_morning_rem[iid] = ing_morning_rem.get(iid, 0.0) + morning_dish_rem.get(mid, 0.0) * q_ps
        ing_revised_rem[iid] = ing_revised_rem.get(iid, 0.0) + revised_dish_rem.get(mid, 0.0) * q_ps

    shortages_revised: list[dict[str, Any]] = []
    urgent_orders: list[dict[str, Any]] = []
    bal_map: dict[str, dict[str, Any]] = {}
    stock_loaded = ledger.has_stock_data(oid)
    if stock_loaded:
        balances = ledger.get_estimated_balances(oid, as_of_date=sale_date)
        bal_map = {str(b["ingredient_id"]): b for b in balances}
        for iid in sorted(ing_revised_rem.keys()):
            if iid not in ing_meta:
                continue
            need_rev = round(ing_revised_rem[iid], 3)
            need_morn = round(ing_morning_rem.get(iid, 0.0), 3)
            b = bal_map.get(iid)
            usable = max(0.0, float(b["estimated_stock_qty"])) if b else 0.0
            runout_h = _estimate_runout_hour(
                usable_qty=usable,
                remaining_hours=rem_hours,
                curve=curve,
                remaining_share_total=rem_share_total,
                ing_need_remaining=need_rev,
            )
            if runout_h is not None or usable < need_rev:
                gap = round(max(0.0, need_rev - usable), 3)
                sup_id, lt_days = primary_lt.get(iid, ("N/A", 1.5))
                hours_until = (runout_h - (last_completed_hour if last_completed_hour is not None else cfg.service_open_hour)) if runout_h is not None else 0
                cannot_arrive_today = (lt_days * 24.0) > max(0.0, float(hours_until))
                item_rec = {
                    "ingredient_id": iid,
                    "ingredient_name": str(ing_meta[iid]["ingredient_name"]),
                    "unit": str(ing_meta[iid]["unit"]),
                    "usable_stock_qty": round(usable, 3),
                    "morning_remaining_need": need_morn,
                    "revised_remaining_need": need_rev,
                    "shortfall_qty": gap,
                    "estimated_runout_hour": f"{runout_h:02d}:00" if runout_h is not None else None,
                    "primary_supplier_id": sup_id,
                    "lead_time_days": lt_days,
                    "cannot_arrive_before_runout": cannot_arrive_today,
                    "same_day_note": SAME_DAY_UNMODELLED_NOTE if cannot_arrive_today else None,
                }
                shortages_revised.append(item_rec)
                urgent_orders.append({
                    **item_rec,
                    "status": "proposed",
                    "action": "emergency_transfer_recommended" if cannot_arrive_today else "urgent_order_draft",
                    "emergency_request_action": (
                        {
                            "to_outlet_id": oid,
                            "ingredient_id": iid,
                            "shortfall_qty": gap,
                            "cta": "Open Emergency Request",
                        }
                        if cannot_arrive_today
                        else None
                    ),
                    "note": (
                        SAME_DAY_UNMODELLED_NOTE
                        if cannot_arrive_today
                        else f"Propose urgent PO draft ({gap:.2f} {item_rec['unit']}); manager approval required in Orders."
                    ),
                })

    # Expiry offers when pace is below expected and near-expiry stock exists (proposed only!)
    offer_suggestions: list[dict[str, Any]] = []
    if stock_loaded and (eval_res["outlier_direction"] == "below" or eval_res["miss_pct"] <= -10.0):
        exp_res = compute_expiry_offers_from_df(
            outlet_id=oid,
            batches_df=ledger.get_batches_df(oid),
            today=date.fromisoformat(sale_date),
            forecast_df=full_fc_df,
            sqlite_path=approvals_db_path,
        )
        offer_suggestions = [
            {
                "offer_id": o["offer_id"],
                "ingredient_name": o["ingredient_name"],
                "dish_name": o.get("dish_name"),
                "days_left": o.get("days_left"),
                "discount_pct": o.get("discount_pct"),
                "leftover_qty": o.get("leftover_qty"),
                "status": "proposed",
                "action_type": o.get("action_type"),
            }
            for o in exp_res.get("offers", [])[:5]
        ]

    # Emergency transfers (reuse existing policy-compliant suggestions engine; proposed only!)
    transfer_suggestions: list[dict[str, Any]] = []
    if shortages_revised:
        active_pairs = transfer_store.active_pairs() if transfer_store is not None else set()
        t_res = generate_transfer_suggestions(
            ledger=ledger,
            approvals_db_path=approvals_db_path,
            mode=mode,
            today=date.fromisoformat(sale_date),
            forecast_df=full_fc_df,
            active_transfer_pairs=active_pairs,
            filter_outlet_id=oid,
        )
        short_iids = {s["ingredient_id"] for s in shortages_revised}
        transfer_suggestions = [
            s for s in t_res.get("suggestions", [])
            if s["to_outlet_id"] == oid and s["ingredient_id"] in short_iids
        ][:5]

    # Phase 1b: Equal-prominence noon scenarios (Back to Normal vs Pace Continues assumption)
    day_df_records = day_df[["menu_item_id", "menu_item_name", "p50"]].to_dict("records")
    noon_scenarios = build_noon_scenarios(
        eval_res=eval_res,
        day_df_records=day_df_records,
        dish_hour_units=dish_hour_units,
        recipes_rows=recipes_rows,
        bal_map=bal_map,
        ing_meta=ing_meta,
        primary_lt=primary_lt,
        rem_hours=rem_hours,
        rem_share_total=rem_share_total,
        curve=curve,
        stock_loaded=stock_loaded,
        order_count=order_count,
        last_completed_hour=last_completed_hour,
        urgent_order_drafts=urgent_orders[:10],
        expiry_offer_suggestions=offer_suggestions,
        emergency_transfer_suggestions=transfer_suggestions,
        cfg=cfg,
    )

    return {
        "available": True,
        "outlet_id": oid,
        "sale_date": sale_date,
        "forecast_date_used": forecast_date_used,
        "timezone": tz_label,
        "data_source": data_source_label,
        "is_demo": is_demo,
        "demo_scenario": demo_scenario,
        "curve_source": curve_source,
        "curve_learned_days": learned_days,
        "service_hours": {
            "open_hour": cfg.service_open_hour,
            "close_hour": cfg.service_close_hour,
            "label": f"{cfg.service_open_hour:02d}:00–{cfg.service_close_hour:02d}:00",
        },
        "config": cfg.to_dict(),
        "order_count_used": order_count,
        "stock_loaded": stock_loaded,
        "model_unchanged": True,
        **eval_res,
        "morning_vs_revised": {
            "morning_day_p50": eval_res["morning_day_forecast_p50"],
            "revised_day_p50": eval_res["revised_day_forecast_p50"],
            "morning_remaining_units": eval_res["morning_remaining_units"],
            "revised_remaining_units": eval_res["revised_remaining_units"],
            "remaining_hours_count": len(rem_hours),
            "prep_rows": prep_rows[:12],
            "shortages_count": len(shortages_revised),
            "shortages": shortages_revised[:10],
            "urgent_order_drafts": urgent_orders[:10],
            "expiry_offer_suggestions": offer_suggestions,
            "emergency_transfer_suggestions": transfer_suggestions,
        },
        "noon_scenarios": noon_scenarios,
        "anomaly_log": anomaly_log,
        "honesty_note": HONESTY_DISCLAIMER,
    }
