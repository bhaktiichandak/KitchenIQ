"""Stage 4 deterministic constraint-aware recommendation heuristic.

STRICT ANTI-LEAKAGE & GOVERNANCE:
- Uses ONLY information available at each ``origin``: forecasts (point/p10/p50/p90),
  opening inventory batches, pending POs/deliveries, supplier terms, transfer costs,
  storage capacities, policy parameters, and pre-origin menu regular prices.
- NEVER reads ``scenario_labels``, ``scenario_labels_v2``, realized planning-week
  demand, or any evaluation output.
- Outputs validated Pydantic ``Recommendation`` objects with ``status = 'proposed'``.
  NO action is executed in this stage.
- Promotions are evaluated separately with a clearly labelled SIMULATED uplift and
  kept OUT of the headline baseline comparison.
"""

from __future__ import annotations

import math
import sqlite3
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe
from src.inventory.risk import _parse_bool
from src.optimization import opt_config as oc
from src.optimization.models import Recommendation, SupplierCandidateScore

logger = get_logger("kitcheniq.opt_engine")

_WEEKDAY_MAP = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3, "Fri": 4, "Sat": 5, "Sun": 6}


def _round_up_pack(qty: float, pack: float) -> float:
    if qty <= 0.0:
        return 0.0
    return round(math.ceil(qty / pack - 1e-12) * pack, 6)


def _round_down_pack(qty: float, pack: float) -> float:
    if qty <= 0.0:
        return 0.0
    return round(math.floor(qty / pack + 1e-12) * pack, 6)


def _next_delivery_offset(origin_ts: pd.Timestamp, mean_lead_days: float, delivery_days_str: str) -> int:
    """Earliest calendar-day offset >= ceil(mean_lead_days) matching supplier's delivery weekdays."""
    min_days = max(1, int(math.ceil(mean_lead_days)))
    allowed_wd = {_WEEKDAY_MAP[d.strip()] for d in delivery_days_str.split(",") if d.strip() in _WEEKDAY_MAP}
    if not allowed_wd:
        return min_days
    for off in range(min_days, min_days + 8):
        if (origin_ts + pd.Timedelta(days=off)).day_of_week in allowed_wd:
            return off
    return min_days


def compute_unit_stockout_penalties(
    raw_prices_pre_origin: pd.DataFrame,
    recipes: pd.DataFrame,
    ingredients: pd.DataFrame,
) -> dict[str, float]:
    """Compute cost-share weighted contribution margin penalty per unit (INR/kg or INR/L).

    Formula (frozen in ``opt_config.py``):
      For each dish d using ingredient i:
        dish_ing_cost_d = sum_j (qty_{d,j} * unit_cost_j)
        contrib_margin_d = regular_price_d - dish_ing_cost_d
        attributed_penalty_{d,i} = unit_cost_i * (contrib_margin_d / dish_ing_cost_d)
      penalty_i = max(unit_cost_i, mean_{d uses i}(attributed_penalty_{d,i}))
    """
    menu_price = (
        raw_prices_pre_origin.groupby("menu_item_id", as_index=False)["regular_price"]
        .median()
        .rename(columns={"regular_price": "med_regular_price"})
    )
    cost_map = dict(zip(ingredients["ingredient_id"], ingredients["default_unit_cost"].astype(float)))
    rec = recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]].copy()
    rec["unit_cost"] = rec["ingredient_id"].map(cost_map)
    rec["ing_cost"] = rec["qty_per_serving"].astype(float) * rec["unit_cost"]
    dish_cost = rec.groupby("menu_item_id", as_index=False)["ing_cost"].sum().rename(columns={"ing_cost": "dish_ing_cost"})
    dish_info = menu_price.merge(dish_cost, on="menu_item_id", how="inner")
    dish_info["contrib_margin"] = dish_info["med_regular_price"] - dish_info["dish_ing_cost"]
    dish_info["margin_ratio"] = np.where(
        dish_info["dish_ing_cost"] > 0.0,
        dish_info["contrib_margin"] / dish_info["dish_ing_cost"],
        0.0,
    )
    joined = rec.merge(dish_info[["menu_item_id", "margin_ratio"]], on="menu_item_id", how="inner")
    joined["attr_penalty"] = joined["unit_cost"] * joined["margin_ratio"]
    mean_pen = joined.groupby("ingredient_id")["attr_penalty"].mean().to_dict()

    penalties: dict[str, float] = {}
    for ing_id, u_cost in cost_map.items():
        val = float(mean_pen.get(ing_id, u_cost))
        penalties[str(ing_id)] = round(max(u_cost * oc.STOCKOUT_PENALTY_MIN_COST_MULT, val), 4)
    return penalties


def _compute_item_forecasts_by_ingredient(
    fc_origin: pd.DataFrame,
    recipes: pd.DataFrame,
) -> pd.DataFrame:
    """Aggregate origin forecast menu-item demand (p50, p90) into ingredient demand."""
    det = fc_origin.merge(
        recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]],
        on="menu_item_id",
        how="inner",
        validate="many_to_many",
    )
    det["p50_qty"] = det["p50"].astype(float) * det["qty_per_serving"].astype(float)
    det["p90_qty"] = det["p90"].astype(float) * det["qty_per_serving"].astype(float)
    return (
        det.groupby(["origin", "outlet_id", "ingredient_id"], as_index=False)[["p50_qty", "p90_qty"]]
        .sum()
    )


def evaluate_supplier_candidates(
    *,
    origin: str,
    outlet_id: str,
    ingredient_id: str,
    needed_qty: float,
    receiver_room_qty: float,
    days_until_stockout: int,
    unit_cost_ref: float,
    supplier_items_oi: pd.DataFrame,
    weights: dict[str, float] = oc.SUPPLIER_SCORE_WEIGHTS,
) -> list[SupplierCandidateScore]:
    """Score every candidate supplier transparently with explicit numeric components."""
    origin_ts = pd.Timestamp(origin)
    raw_candidates: list[dict[str, Any]] = []

    for row in supplier_items_oi.itertuples(index=False):
        pack = float(row.pack_size)
        moq = float(row.min_order_qty)
        max_cap_sup = float(row.max_supply_capacity)
        unit_price = float(row.unit_price)
        rel = float(row.reliability)
        lead_eff = _next_delivery_offset(origin_ts, float(row.lead_time_days_mean), str(row.delivery_days_of_week))

        rec_qty = _round_up_pack(max(moq, needed_qty), pack)
        disq_reasons: list[str] = []
        if rec_qty > max_cap_sup:
            rec_qty = _round_down_pack(max_cap_sup, pack)
        if rec_qty < moq:
            disq_reasons.append(f"max_supply_capacity({max_cap_sup})<MOQ({moq})")
        if receiver_room_qty < moq:
            disq_reasons.append(f"receiver_room({receiver_room_qty:.2f})<MOQ({moq})")
            rec_qty = 0.0
        elif rec_qty > receiver_room_qty:
            rec_qty = _round_down_pack(receiver_room_qty, pack)
            if rec_qty < moq:
                disq_reasons.append(f"pack_rounded_room({rec_qty:.2f})<MOQ({moq})")

        arrives_before = lead_eff < days_until_stockout
        feasible = len(disq_reasons) == 0 and rec_qty >= moq

        # Lead-time score: 0.0 if arrives strictly before stock-out; 0.25 if on same day; 0.85-1.0 if late
        if lead_eff < days_until_stockout:
            lt_score = 0.0
        elif lead_eff == days_until_stockout:
            lt_score = 0.25
        else:
            lt_score = min(1.0, 0.70 + 0.10 * (lead_eff - days_until_stockout))

        overshoot = max(0.0, rec_qty - needed_qty) / max(needed_qty, 1.0)
        cap_fit_score = float(min(1.0, overshoot / 2.0)) if feasible else 1.0
        landed_cost = round(rec_qty * unit_price, 2)
        unit_landed = unit_price

        raw_candidates.append({
            "supplier_id": str(row.supplier_id),
            "recommended_qty": round(rec_qty, 6),
            "pack_size": pack,
            "min_order_qty": moq,
            "max_supply_capacity": max_cap_sup,
            "unit_price_inr": unit_price,
            "landed_cost_inr": landed_cost,
            "unit_landed": unit_landed,
            "lead_time_days_effective": lead_eff,
            "days_until_stockout": int(days_until_stockout),
            "arrives_before_stockout": bool(arrives_before),
            "reliability": rel,
            "delivery_days_of_week": str(row.delivery_days_of_week),
            "lt_score": float(lt_score),
            "rel_score": float(max(0.0, min(1.0, 1.0 - rel))),
            "cap_fit_score": cap_fit_score,
            "feasible": feasible,
            "disq": "; ".join(disq_reasons),
        })

    if not raw_candidates:
        return []

    prices = [c["unit_landed"] for c in raw_candidates]
    p_min, p_max = min(prices), max(prices)

    scored: list[SupplierCandidateScore] = []
    for c in raw_candidates:
        cost_score = 0.0 if math.isclose(p_max, p_min) else (c["unit_landed"] - p_min) / (p_max - p_min)
        w_score = (
            weights["landed_cost"] * cost_score
            + weights["lead_time_vs_stockout"] * c["lt_score"]
            + weights["reliability"] * c["rel_score"]
            + weights["capacity_and_moq_fit"] * c["cap_fit_score"]
        )
        scored.append(
            SupplierCandidateScore(
                origin=origin,
                outlet_id=outlet_id,
                ingredient_id=ingredient_id,
                supplier_id=c["supplier_id"],
                recommended_qty=c["recommended_qty"],
                pack_size=c["pack_size"],
                min_order_qty=c["min_order_qty"],
                max_supply_capacity=c["max_supply_capacity"],
                unit_price_inr=c["unit_price_inr"],
                landed_cost_inr=c["landed_cost_inr"],
                lead_time_days_effective=c["lead_time_days_effective"],
                days_until_stockout=c["days_until_stockout"],
                arrives_before_stockout=c["arrives_before_stockout"],
                reliability=c["reliability"],
                delivery_days_of_week=c["delivery_days_of_week"],
                landed_cost_score=round(cost_score, 4),
                lead_time_score=round(c["lt_score"], 4),
                reliability_score=round(c["rel_score"], 4),
                capacity_moq_score=round(c["cap_fit_score"], 4),
                weighted_score=round(w_score, 4),
                feasible=c["feasible"],
                selected=False,
                disqualification_reason=c["disq"],
            )
        )

    # Sort feasible & arriving-before-stockout first, then lowest weighted score.
    scored.sort(key=lambda s: (not s.feasible, not s.arrives_before_stockout, s.weighted_score, s.supplier_id))
    return scored


def generate_recommendations(
    *,
    variant: str = "warmup_v2",
    batches_df: pd.DataFrame | None = None,
    deliveries_df: pd.DataFrame | None = None,
    storage_cap_df: pd.DataFrame | None = None,
    risk_df: pd.DataFrame | None = None,
    transfer_costs_df: pd.DataFrame | None = None,
    supplier_items_df: pd.DataFrame | None = None,
    ingredients_df: pd.DataFrame | None = None,
    recipes_df: pd.DataFrame | None = None,
    forecasts_df: pd.DataFrame | None = None,
    raw_prices_df: pd.DataFrame | None = None,
    origins: tuple[str, ...] = config.FORECAST_ORIGINS,
    write_outputs: bool = True,
) -> tuple[list[Recommendation], list[SupplierCandidateScore], pd.DataFrame, dict[str, float]]:
    """Run deterministic Stage 4 heuristic over all origins for the selected variant.

    NEVER reads ``scenario_labels*`` or realized planning-week demand.
    """
    if variant not in ("warmup_v2", "stress_test_v1"):
        raise ValueError(f"Unsupported variant: {variant}")

    suffix = "_v2" if variant == "warmup_v2" else ""
    if batches_df is None:
        batches_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches{suffix}.csv")
    if deliveries_df is None:
        deliveries_df = read_csv_safe(config.SIMULATED_DATA_DIR / f"scheduled_deliveries{suffix}.csv")
    if storage_cap_df is None:
        storage_cap_df = read_csv_safe(config.SIMULATED_DATA_DIR / "storage_capacity.csv")
    if risk_df is None:
        risk_path = (
            config.PROCESSED_DATA_DIR / "stockout_risk_v2.csv"
            if variant == "warmup_v2"
            else config.STOCKOUT_RISK_CSV
        )
        risk_df = read_csv_safe(risk_path)
    if transfer_costs_df is None:
        transfer_costs_df = read_csv_safe(config.SIMULATED_DATA_DIR / "transfer_costs.csv")
    if supplier_items_df is None:
        supplier_items_df = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    if ingredients_df is None:
        ingredients_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv")
    if recipes_df is None:
        recipes_df = read_csv_safe(config.RECIPES_CSV)
    if forecasts_df is None:
        forecasts_df = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    else:
        forecasts_df = forecasts_df.copy()
        forecasts_df["origin"] = pd.to_datetime(forecasts_df["origin"])
        forecasts_df["date"] = pd.to_datetime(forecasts_df["date"])
    # STRICT ANTI-LEAKAGE: drop realized demand immediately!
    forecasts_df = forecasts_df.drop(columns=["demand_quantity"], errors="ignore")
    forecasts_df["is_active"] = _parse_bool(forecasts_df["is_active"])

    if raw_prices_df is None:
        raw_prices_df = read_csv_safe(
            config.RAW_SALES_CSV,
            usecols=["date", "menu_item_id", "regular_price"],
            parse_dates=["date"],
        )

    ing_meta = ingredients_df.set_index("ingredient_id").to_dict("index")
    cap_map = {
        (str(r.outlet_id), str(r.storage_category)): float(r.max_capacity_qty)
        for r in storage_cap_df.itertuples(index=False)
    }
    tc_map = {
        (str(r.from_outlet_id), str(r.to_outlet_id)): r
        for r in transfer_costs_df.itertuples(index=False)
    }
    rec_by_ing = {
        str(ing_id): grp for ing_id, grp in recipes_df.groupby("ingredient_id")
    }
    rec_by_menu = {
        str(mid): grp for mid, grp in recipes_df.groupby("menu_item_id")
    }

    recs: list[Recommendation] = []
    all_sup_scores: list[SupplierCandidateScore] = []
    feasibility_rows: list[dict[str, Any]] = []
    rec_counter = 1
    penalties_last: dict[str, float] = {}

    for origin in origins:
        origin_ts = pd.Timestamp(origin)
        # Compute penalty strictly from prices <= origin (zero future data).
        prices_pre = raw_prices_df.loc[raw_prices_df["date"] <= origin_ts]
        penalties = compute_unit_stockout_penalties(prices_pre, recipes_df, ingredients_df)
        penalties_last = penalties

        fc_o = forecasts_df.loc[forecasts_df["origin"] == origin_ts].copy()
        fc_ing = _compute_item_forecasts_by_ingredient(fc_o, recipes_df)
        fc_ing_map = {
            (str(r.outlet_id), str(r.ingredient_id)): (float(r.p50_qty), float(r.p90_qty))
            for r in fc_ing.itertuples(index=False)
        }

        b_o = batches_df.loc[batches_df["snapshot_origin"] == origin].copy()
        b_o["exp_ts"] = pd.to_datetime(b_o["expiry_date"])
        # Filter out already-expired batches at origin (never use or transfer expired stock).
        b_o = b_o.loc[b_o["exp_ts"] >= origin_ts].copy()

        d_o = deliveries_df.loc[deliveries_df["snapshot_origin"] == origin].copy()
        in_transit_map = (
            d_o.groupby(["outlet_id", "ingredient_id"])["expected_qty"].sum().to_dict()
            if not d_o.empty
            else {}
        )

        # Track remaining zone storage room per (outlet_id, storage_category)
        zone_used: dict[tuple[str, str], float] = {}
        for (oid, cat), qty_sum in b_o.groupby(["outlet_id", "storage_category"])["available_qty"].sum().items():
            zone_used[(str(oid), str(cat))] = float(qty_sum)
        # Add in-transit scheduled deliveries to occupied zone capacity.
        if not d_o.empty:
            for r in d_o.itertuples(index=False):
                cat = str(ing_meta[str(r.ingredient_id)]["storage_category"])
                zone_used[(str(r.outlet_id), cat)] = zone_used.get((str(r.outlet_id), cat), 0.0) + float(r.expected_qty)

        # Track mutable donor usable stock per (outlet_id, ingredient_id, batch_id)
        batch_avail: dict[tuple[str, str, str], float] = {
            (str(r.outlet_id), str(r.ingredient_id), str(r.batch_id)): float(r.available_to_use_qty)
            for r in b_o.itertuples(index=False)
        }
        donor_reserved_total: dict[tuple[str, str], float] = {}
        ss_map = {
            (str(oid), str(iid)): float(val)
            for (oid, iid), val in b_o.groupby(["outlet_id", "ingredient_id"])["safety_stock"].first().items()
        }

        risk_o = risk_df.loc[risk_df["origin"] == origin].sort_values(
            ["expected_shortage_qty", "stockout_prob_horizon"], ascending=False
        )
        all_outlets = sorted(b_o["outlet_id"].unique().tolist())

        # Precompute pre-origin menu prices for promotion eval.
        med_price_map = prices_pre.groupby("menu_item_id")["regular_price"].median().to_dict()

        for row in risk_o.itertuples(index=False):
            oid = str(row.outlet_id)
            iid = str(row.ingredient_id)
            iname = str(row.ingredient_name)
            unit = str(row.unit)
            cat = str(ing_meta[iid]["storage_category"])
            perish = str(ing_meta[iid]["perishability_class"])
            shelf_life = int(ing_meta[iid]["shelf_life_days"])
            unit_cost = float(ing_meta[iid]["default_unit_cost"])
            unit_penalty = float(penalties[iid])

            prob_before = float(row.stockout_prob_horizon)
            exp_short = float(row.expected_shortage_qty)
            p50_7d, p90_7d = fc_ing_map.get((oid, iid), (0.0, 0.0))
            in_transit = float(in_transit_map.get((oid, iid), 0.0))
            ss_qty = float(ss_map.get((oid, iid), 0.0))
            max_zone = float(cap_map.get((oid, cat), 1e9))
            room = max(0.0, max_zone - zone_used.get((oid, cat), 0.0))

            # Earliest likely stock-out offset in days (1..7)
            if pd.notna(row.earliest_likely_stockout_date) and str(row.earliest_likely_stockout_date).strip() != "":
                days_to_so = max(1, int((pd.Timestamp(row.earliest_likely_stockout_date) - origin_ts).days))
            else:
                days_to_so = oc.HORIZON_DAYS

            needs_action = (prob_before >= oc.TRIGGER_STOCKOUT_PROB) and (exp_short >= oc.TRIGGER_MIN_SHORTAGE_QTY)
            if not needs_action:
                feasibility_rows.append({
                    "origin": origin, "outlet_id": oid, "ingredient_id": iid,
                    "outcome": "no_shortage", "shortage_before": round(exp_short, 3),
                    "transfer_qty": 0.0, "po_qty": 0.0, "not_preventable": False,
                })
                continue

            # Target deficit covers expected shortage + safety stock buffer capped at practical cycle
            remaining_need = exp_short
            transfer_total = 0.0
            po_qty_placed = 0.0
            not_preventable = False

            # --- STEP 1: FEFO inter-outlet transfers ---
            donor_candidates: list[dict[str, Any]] = []
            for d_oid in all_outlets:
                if d_oid == oid:
                    continue
                tc = tc_map.get((d_oid, oid))
                if tc is None:
                    continue
                lt_tr = int(tc.lead_time_days)
                if cat in ("chilled", "frozen") and int(tc.cold_chain_allowed) != 1:
                    continue
                # Transfer only arrives usefully before/on stockout day.
                if (1 + lt_tr) > days_to_so:
                    continue

                d_p50, d_p90 = fc_ing_map.get((d_oid, iid), (0.0, 0.0))
                d_ss = float(ss_map.get((d_oid, iid), 0.0))
                d_daily_p50 = d_p50 / float(oc.HORIZON_DAYS)
                # Conservative donor protection: p90 over horizon + safety stock AND min cover days!
                donor_keep = max(
                    d_p90 + d_ss,
                    oc.MIN_DONOR_COVER_DAYS_AFTER_TRANSFER * d_daily_p50,
                )
                d_batches = b_o.loc[(b_o["outlet_id"] == d_oid) & (b_o["ingredient_id"] == iid)].sort_values("exp_ts")
                total_usable_now = sum(batch_avail[(d_oid, iid, str(b.batch_id))] for b in d_batches.itertuples(index=False))
                surplus_total = max(0.0, total_usable_now - donor_keep)
                if surplus_total <= oc.MIN_TRANSFER_QTY:
                    continue

                # Eligible batches must stay usable past expiry buffer upon receiver arrival.
                arrival_ts = origin_ts + pd.Timedelta(days=1 + lt_tr)
                eligible_qty = 0.0
                chosen_batches: list[str] = []
                for b in d_batches.itertuples(index=False):
                    days_rem_at_recv = int((b.exp_ts - arrival_ts).days)
                    b_qty = batch_avail[(d_oid, iid, str(b.batch_id))]
                    if days_rem_at_recv > oc.EXPIRY_BUFFER_DAYS and b_qty > 0.0:
                        eligible_qty += b_qty
                        chosen_batches.append(str(b.batch_id))

                max_share_qty = surplus_total * oc.MAX_TRANSFER_SHARE_OF_SURPLUS
                qty_cand = min(eligible_qty, max_share_qty, remaining_need, room)
                if qty_cand < oc.MIN_TRANSFER_QTY:
                    continue

                tr_cost = float(tc.fixed_cost) + qty_cand * float(tc.cost_per_unit)
                if (tr_cost / qty_cand) >= oc.MAX_TRANSFER_COST_TO_PENALTY_RATIO * unit_penalty:
                    continue

                donor_candidates.append({
                    "donor_id": d_oid,
                    "qty": round(qty_cand, 3),
                    "cost": round(tr_cost, 2),
                    "unit_cost_eff": tr_cost / qty_cand,
                    "lead_time": lt_tr,
                    "arrival_date": arrival_ts.strftime("%Y-%m-%d"),
                    "donor_keep": round(donor_keep, 3),
                    "donor_before": round(total_usable_now, 3),
                    "batches": chosen_batches,
                    "cold_chain": int(tc.cold_chain_allowed),
                })

            if donor_candidates:
                donor_candidates.sort(key=lambda c: (c["unit_cost_eff"], c["donor_id"]))
                best = donor_candidates[0]
                t_qty = float(best["qty"])
                # Deduct FEFO from donor mutable batch pool!
                rem_deduct = t_qty
                used_b_ids: list[str] = []
                for bid in best["batches"]:
                    if rem_deduct <= 1e-9:
                        break
                    avail_b = batch_avail[(best["donor_id"], iid, bid)]
                    take = min(avail_b, rem_deduct)
                    batch_avail[(best["donor_id"], iid, bid)] = avail_b - take
                    rem_deduct -= take
                    if take > 0:
                        used_b_ids.append(f"{bid}:{take:.2f}")

                transfer_total += t_qty
                remaining_need = max(0.0, remaining_need - t_qty)
                room = max(0.0, room - t_qty)
                zone_used[(oid, cat)] = zone_used.get((oid, cat), 0.0) + t_qty
                zone_used[(best["donor_id"], cat)] = max(0.0, zone_used.get((best["donor_id"], cat), 0.0) - t_qty)

                benefit = round(t_qty * unit_penalty - best["cost"], 2)
                prob_after = round(max(0.0, prob_before * (remaining_need / max(exp_short, 1e-9))), 4)
                recs.append(
                    Recommendation(
                        id=f"REC_{origin.replace('-', '')}_{rec_counter:04d}",
                        origin=origin,
                        variant=variant,
                        type="transfer",
                        outlet_id=oid,
                        ingredient_id=iid,
                        ingredient_name=iname,
                        quantity=t_qty,
                        unit=unit,
                        counterparty_id=best["donor_id"],
                        arrival_date=best["arrival_date"],
                        cost_inr=best["cost"],
                        expected_benefit_inr=benefit,
                        expected_stockout_prob_before=round(prob_before, 4),
                        expected_stockout_prob_after=prob_after,
                        constraints_applied=[
                            f"donor_p90_plus_ss_protected(>={best['donor_keep']:.2f}{unit})",
                            f"max_transfer_share<={oc.MAX_TRANSFER_SHARE_OF_SURPLUS:.0%}",
                            f"expiry_buffer>{oc.EXPIRY_BUFFER_DAYS}d",
                            "fefo_batches_selected",
                            f"cold_chain_allowed={bool(best['cold_chain'])}",
                            "receiver_storage_capacity_checked",
                        ],
                        evidence_refs=[
                            f"stockout_risk_{variant}:{origin}:{oid}:{iid}",
                            f"batches:{','.join(used_b_ids[:3])}",
                            f"transfer_costs:{best['donor_id']}->{oid}",
                        ],
                        numeric_justification=(
                            f"Move {t_qty:.2f} {unit} {iname} from {best['donor_id']} (usable={best['donor_before']:.2f}, "
                            f"protected={best['donor_keep']:.2f}, post={best['donor_before']-t_qty:.2f}) to {oid}; "
                            f"cost=INR {best['cost']:.2f}, avoided_penalty=INR {t_qty*unit_penalty:.2f}, "
                            f"unmitigated_risk={prob_before:.3f} -> est={prob_after:.3f}."
                        ),
                        data_timestamp=origin,
                        status="proposed",
                    )
                )
                rec_counter += 1

            # --- STEP 2: Supplier Purchase Orders ---
            if remaining_need >= oc.TRIGGER_MIN_SHORTAGE_QTY:
                target_cycle = min(
                    float(oc.BASELINE_TARGET_CYCLE_DAYS_BY_PERISH[perish]),
                    max(1.0, shelf_life * oc.BASELINE_MAX_CYCLE_SHELF_LIFE_FRAC),
                )
                # Size PO to cover remaining shortage + modest buffer up to policy cycle (net of pending already counted in risk).
                order_need = remaining_need + (p50_7d / float(oc.HORIZON_DAYS)) * max(0.0, target_cycle - 1.0)
                si_oi = supplier_items_df.loc[
                    (supplier_items_df["outlet_id"] == oid) & (supplier_items_df["ingredient_id"] == iid)
                ]
                candidates = evaluate_supplier_candidates(
                    origin=origin,
                    outlet_id=oid,
                    ingredient_id=iid,
                    needed_qty=order_need,
                    receiver_room_qty=room,
                    days_until_stockout=days_to_so,
                    unit_cost_ref=unit_cost,
                    supplier_items_oi=si_oi,
                )
                feasible_cands = [c for c in candidates if c.feasible]
                timely_cands = [c for c in feasible_cands if c.arrives_before_stockout]

                if timely_cands:
                    winner = timely_cands[0]
                    winner.selected = True
                    all_sup_scores.extend(candidates)

                    po_qty_placed = float(winner.recommended_qty)
                    room = max(0.0, room - po_qty_placed)
                    zone_used[(oid, cat)] = zone_used.get((oid, cat), 0.0) + po_qty_placed
                    arr_date = (origin_ts + pd.Timedelta(days=winner.lead_time_days_effective)).strftime("%Y-%m-%d")
                    benefit = round(remaining_need * unit_penalty - winner.landed_cost_inr, 2)
                    prob_after = round(max(0.0, prob_before * 0.15), 4)
                    recs.append(
                        Recommendation(
                            id=f"REC_{origin.replace('-', '')}_{rec_counter:04d}",
                            origin=origin,
                            variant=variant,
                            type="purchase_order",
                            outlet_id=oid,
                            ingredient_id=iid,
                            ingredient_name=iname,
                            quantity=po_qty_placed,
                            unit=unit,
                            counterparty_id=winner.supplier_id,
                            arrival_date=arr_date,
                            cost_inr=winner.landed_cost_inr,
                            expected_benefit_inr=benefit,
                            expected_stockout_prob_before=round(prob_before, 4),
                            expected_stockout_prob_after=prob_after,
                            constraints_applied=[
                                f"pack_size_multiple({winner.pack_size})",
                                f"moq>={winner.min_order_qty}",
                                f"supply_cap<={winner.max_supply_capacity}",
                                f"arrives_before_stockout({winner.lead_time_days_effective}d<{days_to_so}d)",
                                f"delivery_days={winner.delivery_days_of_week}",
                                f"pending_po_qty={in_transit:.2f}{unit}_accounted",
                                "receiver_storage_capacity_checked",
                            ],
                            evidence_refs=[
                                f"stockout_risk_{variant}:{origin}:{oid}:{iid}",
                                f"supplier_items:{winner.supplier_id}:{oid}:{iid}",
                            ],
                            numeric_justification=(
                                f"Order {po_qty_placed:.2f} {unit} {iname} from {winner.supplier_id} "
                                f"(score={winner.weighted_score:.3f}: cost={winner.landed_cost_score:.2f}, "
                                f"lt={winner.lead_time_score:.2f}, rel={winner.reliability_score:.2f}, "
                                f"fit={winner.capacity_moq_score:.2f}); landed_cost=INR {winner.landed_cost_inr:.2f}, "
                                f"arrives={arr_date} (< stockout +{days_to_so}d), penalty_rate=INR {unit_penalty:.2f}/{unit}."
                            ),
                            data_timestamp=origin,
                            status="proposed",
                        )
                    )
                    rec_counter += 1
                else:
                    # NO supplier can feasibly arrive before likely stock-out -> flag honestly!
                    all_sup_scores.extend(candidates)
                    not_preventable = True
                    reason = (
                        "capacity_or_moq_blocked"
                        if not feasible_cands
                        else f"earliest_supplier_lead({min(c.lead_time_days_effective for c in feasible_cands)}d)>=stockout({days_to_so}d)"
                    )
                    recs.append(
                        Recommendation(
                            id=f"REC_{origin.replace('-', '')}_{rec_counter:04d}",
                            origin=origin,
                            variant=variant,
                            type="escalation",
                            outlet_id=oid,
                            ingredient_id=iid,
                            ingredient_name=iname,
                            quantity=round(remaining_need, 3),
                            unit=unit,
                            counterparty_id="MANUAL_ESCALATION",
                            arrival_date="",
                            cost_inr=0.0,
                            expected_benefit_inr=0.0,
                            expected_stockout_prob_before=round(prob_before, 4),
                            expected_stockout_prob_after=round(prob_before, 4),
                            constraints_applied=["not_preventable_by_ordering", reason],
                            evidence_refs=[
                                f"stockout_risk_{variant}:{origin}:{oid}:{iid}",
                                f"supplier_candidates:{origin}:{oid}:{iid}",
                            ],
                            numeric_justification=(
                                f"NOT PREVENTABLE BY ORDERING: remaining shortage {remaining_need:.2f} {unit} {iname} at {oid} "
                                f"(unmitigated_risk={prob_before:.3f}, earliest_stockout=+{days_to_so}d); {reason}. "
                                "Escalate for emergency local sourcing or temporary menu 86-ing."
                            ),
                            data_timestamp=origin,
                            status="proposed",
                        )
                    )
                    rec_counter += 1

            if transfer_total > 0 and po_qty_placed > 0:
                outcome = "resolved_by_both"
            elif transfer_total > 0 and not not_preventable:
                outcome = "resolved_by_transfer"
            elif po_qty_placed > 0 and not not_preventable:
                outcome = "resolved_by_po"
            else:
                outcome = "not_preventable"

            feasibility_rows.append({
                "origin": origin, "outlet_id": oid, "ingredient_id": iid,
                "outcome": outcome, "shortage_before": round(exp_short, 3),
                "transfer_qty": round(transfer_total, 3), "po_qty": round(po_qty_placed, 3),
                "not_preventable": not_preventable,
            })

        # --- STEP 3: Promotions for near-expiry surplus batches (SEPARATE section!) ---
        near_exp = b_o.loc[
            (b_o["exp_ts"] >= origin_ts)
            & (b_o["exp_ts"] <= origin_ts + pd.Timedelta(days=oc.NEAR_EXPIRY_ALERT_DAYS))
            & (b_o["available_to_use_qty"] >= oc.PROMO_MIN_SURPLUS_QTY)
        ].copy()
        promo_seen: set[tuple[str, str]] = set()
        for b in near_exp.itertuples(index=False):
            oid = str(b.outlet_id)
            iid = str(b.ingredient_id)
            if (oid, iid) in promo_seen:
                continue
            rem_qty = float(batch_avail.get((oid, iid, str(b.batch_id)), 0.0))
            if rem_qty < oc.PROMO_MIN_SURPLUS_QTY:
                continue
            days_left = max(1, int((b.exp_ts - origin_ts).days) + 1)
            p50_7d, _ = fc_ing_map.get((oid, iid), (0.0, 0.0))
            expected_use = (p50_7d / float(oc.HORIZON_DAYS)) * days_left
            at_risk_qty = max(0.0, rem_qty - expected_use)
            if at_risk_qty < oc.PROMO_MIN_SURPLUS_QTY:
                continue

            # Candidate dishes using this ingredient
            dish_rows = rec_by_ing.get(iid)
            if dish_rows is None or dish_rows.empty:
                continue

            best_promo: dict[str, Any] | None = None
            for dr in dish_rows.itertuples(index=False):
                mid = str(dr.menu_item_id)
                q_per_serv = float(dr.qty_per_serving)
                reg_price = float(med_price_map.get(mid, 0.0))
                if reg_price <= 0.0 or q_per_serv <= 0.0:
                    continue
                # Forecast servings for this dish over remaining shelf life days
                d_fc = fc_o.loc[
                    (fc_o["outlet_id"] == oid)
                    & (fc_o["menu_item_id"] == mid)
                    & (fc_o["date"] <= origin_ts + pd.Timedelta(days=days_left))
                ]
                base_serv = float(d_fc["p50"].sum())
                extra_serv = base_serv * oc.PROMO_SIMULATED_UPLIFT_FRACTION
                if extra_serv < 1.0:
                    continue

                # Check partner ingredients availability at this outlet
                dish_rec = rec_by_menu[mid]
                partner_ok = True
                dish_ing_cost = 0.0
                for pr in dish_rec.itertuples(index=False):
                    p_iid = str(pr.ingredient_id)
                    p_cost = float(ing_meta[p_iid]["default_unit_cost"])
                    dish_ing_cost += float(pr.qty_per_serving) * p_cost
                    if p_iid == iid:
                        continue
                    avail_partner = float(
                        b_o.loc[(b_o["outlet_id"] == oid) & (b_o["ingredient_id"] == p_iid), "available_to_use_qty"].sum()
                    )
                    if avail_partner < extra_serv * float(pr.qty_per_serving):
                        partner_ok = False
                        break
                if not partner_ok:
                    continue

                waste_saved_qty = min(at_risk_qty, extra_serv * q_per_serv)
                disc_price = reg_price * (1.0 - oc.PROMO_DEFAULT_DISCOUNT_PCT / 100.0)
                margin_extra = extra_serv * (disc_price - dish_ing_cost)
                discount_loss_base = base_serv * (reg_price - disc_price)
                waste_saved_val = waste_saved_qty * float(ing_meta[iid]["default_unit_cost"])
                net_benefit = margin_extra + waste_saved_val - discount_loss_base - oc.PROMO_MARKETING_COST_PER_EVENT_INR
                if net_benefit > 0.0 and (best_promo is None or net_benefit > best_promo["net_benefit"]):
                    best_promo = {
                        "menu_item_id": mid,
                        "menu_item_name": str(dr.menu_item_name),
                        "waste_saved_qty": round(waste_saved_qty, 3),
                        "net_benefit": round(net_benefit, 2),
                        "extra_serv": round(extra_serv, 1),
                        "base_serv": round(base_serv, 1),
                    }

            if best_promo is not None:
                promo_seen.add((oid, iid))
                recs.append(
                    Recommendation(
                        id=f"REC_{origin.replace('-', '')}_{rec_counter:04d}",
                        origin=origin,
                        variant=variant,
                        type="promotion",
                        outlet_id=oid,
                        ingredient_id=iid,
                        ingredient_name=str(ing_meta[iid]["ingredient_name"]),
                        quantity=best_promo["waste_saved_qty"],
                        unit=str(ing_meta[iid]["unit"]),
                        counterparty_id=best_promo["menu_item_id"],
                        arrival_date="",
                        cost_inr=oc.PROMO_MARKETING_COST_PER_EVENT_INR,
                        expected_benefit_inr=best_promo["net_benefit"],
                        expected_stockout_prob_before=0.0,
                        expected_stockout_prob_after=0.0,
                        constraints_applied=[
                            f"near_expiry<={oc.NEAR_EXPIRY_ALERT_DAYS}d",
                            "partner_ingredients_available",
                            f"discount_pct={oc.PROMO_DEFAULT_DISCOUNT_PCT:.1f}%<=25%",
                            "SIMULATED_UPLIFT_ASSUMPTION_EXCLUDED_FROM_HEADLINE_EVAL",
                        ],
                        evidence_refs=[
                            f"batch:{b.batch_id}",
                            f"menu_item:{best_promo['menu_item_id']}",
                        ],
                        numeric_justification=(
                            f"SIMULATED +{oc.PROMO_SIMULATED_UPLIFT_FRACTION:.0%} uplift promo ({oc.PROMO_DEFAULT_DISCOUNT_PCT:.0f}% off) "
                            f"on {best_promo['menu_item_name']} ({best_promo['menu_item_id']}) at {oid} to clear "
                            f"{best_promo['waste_saved_qty']:.2f} {ing_meta[iid]['unit']} near-expiry {ing_meta[iid]['ingredient_name']} "
                            f"(base={best_promo['base_serv']:.1f}, extra={best_promo['extra_serv']:.1f} serv); "
                            f"promo_cost=INR {oc.PROMO_MARKETING_COST_PER_EVENT_INR:.0f}, est_net_benefit=INR {best_promo['net_benefit']:.2f}. "
                            "Excluded from headline policy comparison."
                        ),
                        data_timestamp=origin,
                        status="proposed",
                    )
                )
                rec_counter += 1

    feas_df = pd.DataFrame(feasibility_rows)

    if write_outputs:
        rec_rows = []
        for r in recs:
            d = r.model_dump()
            d["constraints_applied"] = "; ".join(d["constraints_applied"])
            d["evidence_refs"] = "; ".join(d["evidence_refs"])
            rec_rows.append(d)
        rec_df = pd.DataFrame(rec_rows) if rec_rows else pd.DataFrame(columns=list(Recommendation.model_fields.keys()))
        sup_df = pd.DataFrame([s.model_dump() for s in all_sup_scores])

        rec_csv = config.PROCESSED_DATA_DIR / f"recommendations_{'v2' if variant == 'warmup_v2' else 'v1'}.csv"
        rec_df.to_csv(rec_csv, index=False)

        if variant == "warmup_v2":
            sup_df.to_csv(config.PROCESSED_DATA_DIR / "supplier_candidates_v2.csv", index=False)
            feas_df.to_csv(config.PROCESSED_DATA_DIR / "feasibility_summary_v2.csv", index=False)

        tbl_name = "recommendations_v2" if variant == "warmup_v2" else "recommendations_v1"
        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            rec_df.to_sql(tbl_name, conn, if_exists="replace", index=False)
            if variant == "warmup_v2":
                sup_df.to_sql("supplier_candidates_v2", conn, if_exists="replace", index=False)
            conn.commit()

        logger.info(
            "Stage 4 (%s) generated %d validated proposed recs: %s",
            variant,
            len(recs),
            pd.Series([r.type for r in recs]).value_counts().to_dict() if recs else {},
        )

    return recs, all_sup_scores, feas_df, penalties_last
