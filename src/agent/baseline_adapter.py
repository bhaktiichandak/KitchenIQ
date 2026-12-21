"""Adapter exposing the default ``baseline_sS`` policy as Pydantic ``Recommendation`` objects.

DOES NOT modify ``opt_config.py``, ``engine.py``, ``evaluate.py``, or the ``baseline_sS``
ordering logic. Reproduces **day-0 orders only** from information available at each
forecast origin (never reads ``scenario_labels*`` or realized planning-week demand).

IMPORTANT: Stage 4 evaluation results apply rolling 7-day ``(s, S)`` replenishment
during days 1..7 and do **NOT** evaluate these 28 day-0 rows alone.
"""

from __future__ import annotations

import math
import sqlite3

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe
from src.inventory import warmup_config as wc
from src.inventory.risk import _parse_bool
from src.optimization.models import Recommendation

logger = get_logger("kitcheniq.baseline_adapter")


def _round_up_pack(qty: float, pack: float) -> float:
    return round(math.ceil(max(0.0, qty) / pack - 1e-12) * pack, 6)


def _round_down_pack(qty: float, pack: float) -> float:
    return round(math.floor(max(0.0, qty) / pack + 1e-12) * pack, 6)


def build_baseline_ss_recommendations(
    *,
    variant: str = "warmup_v2",
    write_outputs: bool = True,
) -> list[Recommendation]:
    """Build validated day-0 ``Recommendation`` objects for the default ``baseline_sS`` policy."""
    suffix = "_v2" if variant == "warmup_v2" else ""
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / f"inventory_batches{suffix}.csv")
    deliveries = read_csv_safe(config.SIMULATED_DATA_DIR / f"scheduled_deliveries{suffix}.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    recipes = read_csv_safe(config.RECIPES_CSV)
    risk_path = (
        config.PROCESSED_DATA_DIR / "stockout_risk_v2.csv"
        if variant == "warmup_v2"
        else config.STOCKOUT_RISK_CSV
    )
    risk_df = read_csv_safe(risk_path)

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    # Strict anti-leakage: drop planning-week actual demand immediately.
    bt = bt.drop(columns=["demand_quantity"], errors="ignore")
    bt["is_active"] = _parse_bool(bt["is_active"])

    policy_map = {
        str(r["param_name"]): float(r["param_value"])
        for _, r in policy_df.iterrows()
        if str(r["param_type"]) in ("float", "int")
    }
    ing_info = ing_meta.set_index("ingredient_id").to_dict("index")
    risk_map = {
        (str(r.origin), str(r.outlet_id), str(r.ingredient_id)): float(r.stockout_prob_horizon)
        for r in risk_df.itertuples(index=False)
    }

    primary_si: dict[tuple[str, str], pd.Series] = {}
    for (oid, iid), grp in supplier_items.groupby(["outlet_id", "ingredient_id"]):
        primary_si[(str(oid), str(iid))] = grp.sort_values(["unit_price", "supplier_id"]).iloc[0]

    recs: list[Recommendation] = []
    counter = 1

    for origin in config.FORECAST_ORIGINS:
        origin_ts = pd.Timestamp(origin)
        fc_o = bt.loc[bt["origin"] == origin_ts].copy()
        det = fc_o.merge(
            recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]],
            on="menu_item_id",
            how="inner",
            validate="many_to_many",
        )
        det["p50_qty"] = det["p50"].astype(float) * det["qty_per_serving"].astype(float)
        avg_daily_map = (
            det.groupby(["outlet_id", "ingredient_id"])["p50_qty"].sum() / 7.0
        ).to_dict()

        b_o = batches.loc[batches["snapshot_origin"] == origin].copy()
        b_o["exp_ts"] = pd.to_datetime(b_o["expiry_date"])
        b_o = b_o.loc[b_o["exp_ts"] >= origin_ts]
        on_hand_map = b_o.groupby(["outlet_id", "ingredient_id"])["available_to_use_qty"].sum().to_dict()

        d_o = deliveries.loc[deliveries["snapshot_origin"] == origin]
        on_order_map = d_o.groupby(["outlet_id", "ingredient_id"])["expected_qty"].sum().to_dict() if not d_o.empty else {}

        outlet_ids = sorted(fc_o["outlet_id"].unique().tolist())
        ing_ids = sorted(ing_meta["ingredient_id"].unique().tolist())

        for oid in outlet_ids:
            for iid in ing_ids:
                avg_daily = float(avg_daily_map.get((oid, iid), 0.0))
                if avg_daily <= 0.0:
                    continue
                im = ing_info[iid]
                perish = str(im["perishability_class"])
                shelf_life = int(im["shelf_life_days"])
                ss_days = float(policy_map[f"safety_stock_days_{perish}_perish"])
                cycle_days = min(
                    float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]),
                    max(1.0, shelf_life * wc.MAX_CYCLE_SHELF_LIFE_FRAC),
                )
                si_row = primary_si[(oid, iid)]
                lt_mean = float(si_row["lead_time_days_mean"])
                rop = avg_daily * (ss_days + lt_mean)
                s_max = rop + avg_daily * cycle_days

                on_hand = float(on_hand_map.get((oid, iid), 0.0))
                on_order = float(on_order_map.get((oid, iid), 0.0))
                inv_pos = on_hand + on_order

                if inv_pos > rop:
                    continue

                pack = float(si_row["pack_size"])
                moq = float(si_row["min_order_qty"])
                max_cap = float(si_row["max_supply_capacity"])
                unit_price = float(si_row["unit_price"])
                ord_qty = _round_up_pack(max(moq, s_max - inv_pos), pack)
                if ord_qty > max_cap:
                    ord_qty = _round_down_pack(max_cap, pack)
                if ord_qty < moq:
                    ord_qty = _round_up_pack(moq, pack)

                lead_days = max(1, int(math.ceil(lt_mean)))
                arr_date = (origin_ts + pd.Timedelta(days=lead_days)).strftime("%Y-%m-%d")
                po_cost = round(ord_qty * unit_price, 2)
                p_before = risk_map.get((origin, oid, iid), 0.0)
                # Conservative non-invented display note: actual mitigated risk comes from Stage 4 eval.
                recs.append(
                    Recommendation(
                        id=f"BASE_{origin.replace('-', '')}_{counter:04d}",
                        origin=origin,
                        variant=variant,
                        type="purchase_order",
                        outlet_id=oid,
                        ingredient_id=iid,
                        ingredient_name=str(im["ingredient_name"]),
                        quantity=ord_qty,
                        unit=str(im["unit"]),
                        counterparty_id=str(si_row["supplier_id"]),
                        arrival_date=arr_date,
                        cost_inr=po_cost,
                        expected_benefit_inr=0.0,
                        expected_stockout_prob_before=round(p_before, 4),
                        expected_stockout_prob_after=round(p_before, 4),
                        constraints_applied=[
                            "policy=baseline_sS_default",
                            f"ip({inv_pos:.2f})<=s({rop:.2f})",
                            f"order_up_to_S={s_max:.2f}",
                            f"pack_size_multiple({pack})",
                            f"moq>={moq}",
                            f"supply_cap<={max_cap}",
                        ],
                        evidence_refs=[
                            f"policy_parameters:safety_stock_days_{perish}_perish={ss_days}",
                            f"supplier_items:{si_row['supplier_id']}:{oid}:{iid}",
                            f"stockout_risk_{variant}:{origin}:{oid}:{iid}",
                        ],
                        numeric_justification=(
                            f"[DEFAULT baseline_sS] IP={inv_pos:.2f} (on_hand={on_hand:.2f} + on_order={on_order:.2f}) "
                            f"<= ROP s={rop:.2f} {im['unit']}; order-up-to S={s_max:.2f} -> PO {ord_qty:.2f} {im['unit']} "
                            f"from {si_row['supplier_id']} at INR {unit_price:.2f}/{im['unit']} = INR {po_cost:.2f}, "
                            f"est arrival {arr_date}. Unmitigated risk={p_before:.3f} (see Stage 4 eval for mitigated metrics)."
                        ),
                        data_timestamp=origin,
                        status="proposed",
                    )
                )
                counter += 1

    if write_outputs:
        rows = []
        for r in recs:
            d = r.model_dump()
            d["constraints_applied"] = "; ".join(d["constraints_applied"])
            d["evidence_refs"] = "; ".join(d["evidence_refs"])
            rows.append(d)
        df = pd.DataFrame(rows) if rows else pd.DataFrame(columns=list(Recommendation.model_fields.keys()))
        out_csv = config.PROCESSED_DATA_DIR / f"recommendations_baseline_sS_{'v2' if variant == 'warmup_v2' else 'v1'}.csv"
        df.to_csv(out_csv, index=False)
        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            df.to_sql(
                f"recommendations_baseline_sS_{'v2' if variant == 'warmup_v2' else 'v1'}",
                conn,
                if_exists="replace",
                index=False,
            )
            conn.commit()
        logger.info(
            "Baseline (s, S) adapter wrote %d day-0-only proposed orders (%s). "
            "Stage 4 results evaluate rolling 7-day (s, S) and do NOT evaluate these %d rows alone.",
            len(recs), variant, len(recs),
        )

    return recs


if __name__ == "__main__":
    out = build_baseline_ss_recommendations(variant="warmup_v2", write_outputs=True)
    print(f"Generated {len(out)} baseline_sS day-0 proposed Recommendation objects.")
