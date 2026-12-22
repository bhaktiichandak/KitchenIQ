"""Strict CSV validators & handlers for Cafe Manager uploads (sales, stock, optional calendar)."""

from __future__ import annotations

import io
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from src import config
from src.forecasting.live_engine import (
    EXTENDED_UPLOADED_DIR,
    OPTIONAL_CALENDAR_CSV,
    UPLOADED_SALES_CSV,
    UPLOADED_STOCK_CSV,
    run_live_forecast,
)
from src.io_utils import read_csv_safe

MAX_CSV_BYTES = 10 * 1024 * 1024  # 10 MB safety cap


def _parse_csv_text(csv_text: str) -> pd.DataFrame:
    if not csv_text or not csv_text.strip():
        raise ValueError("Uploaded CSV content is empty.")
    if len(csv_text.encode("utf-8")) > MAX_CSV_BYTES:
        raise ValueError("Uploaded CSV exceeds 10 MB limit.")
    try:
        df = pd.read_csv(io.StringIO(csv_text), keep_default_na=False, na_values=[""])
    except Exception as exc:
        raise ValueError(f"Could not parse CSV: {exc}") from exc
    if df.empty:
        raise ValueError("Uploaded CSV contains headers only and zero data rows.")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def _known_ids() -> tuple[set[str], set[str], set[str]]:
    raw = read_csv_safe(config.RAW_SALES_CSV, usecols=["outlet_id", "menu_item_id"]).drop_duplicates()
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv", usecols=["ingredient_id"])
    return (
        set(raw["outlet_id"].astype(str).unique()),
        set(raw["menu_item_id"].astype(str).unique()),
        set(ing["ingredient_id"].astype(str).unique()),
    )


def validate_and_save_sales_csv(
    csv_text: str,
    *,
    today: date | None = None,
    sales_out_path: Path | None = None,
    refresh_forecast: bool = True,
) -> dict[str, Any]:
    """Validate uploaded sales CSV, save separately from synthetic data, and refresh uploaded forecast."""
    today_d = today if today is not None else date.today()
    yesterday_d = today_d - timedelta(days=1)
    required = {"date", "outlet_id", "menu_item_id", "demand_quantity"}
    df = _parse_csv_text(csv_text)
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"Missing required sales columns: {missing}")

    outlets, items, _ = _known_ids()
    # Validate dates (no future dates!)
    try:
        dt_parsed = pd.to_datetime(df["date"], errors="raise")
    except Exception as exc:
        raise ValueError(f"Invalid date values in sales CSV: {exc}") from exc
    max_dt = dt_parsed.dt.date.max()
    if max_dt > yesterday_d:
        raise ValueError(f"Future sales date detected ({max_dt}). Max allowed date is yesterday ({yesterday_d}).")
    df["date"] = dt_parsed.dt.strftime("%Y-%m-%d")

    df["outlet_id"] = df["outlet_id"].astype(str).str.strip()
    df["menu_item_id"] = df["menu_item_id"].astype(str).str.strip()
    bad_out = sorted(set(df["outlet_id"]) - outlets)
    if bad_out:
        raise ValueError(f"Unknown outlet_id(s): {bad_out}")
    bad_items = sorted(set(df["menu_item_id"]) - items)
    if bad_items:
        raise ValueError(f"Unknown menu_item_id(s): {bad_items}")

    qty = pd.to_numeric(df["demand_quantity"], errors="coerce")
    if qty.isna().any():
        raise ValueError("demand_quantity contains non-numeric or missing values.")
    if (qty < 0).any():
        raise ValueError("demand_quantity cannot be negative.")
    df["demand_quantity"] = qty.astype(float)

    dups = int(df.duplicated(subset=["date", "outlet_id", "menu_item_id"]).sum())
    if dups > 0:
        raise ValueError(f"Found {dups} duplicate (date, outlet_id, menu_item_id) rows.")

    out_path = Path(sales_out_path) if sales_out_path is not None else UPLOADED_SALES_CSV
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df[["date", "outlet_id", "menu_item_id", "demand_quantity"]].sort_values(
        ["date", "outlet_id", "menu_item_id"]
    ).to_csv(out_path, index=False)

    meta_out: dict[str, Any] | None = None
    if refresh_forecast and sales_out_path is None:
        _, meta_out = run_live_forecast(mode="uploaded", today=today_d, write_outputs=True)

    return {
        "status": "ok",
        "rows_saved": int(len(df)),
        "min_date": str(df["date"].min()),
        "max_date": str(df["date"].max()),
        "saved_to": out_path.name,
        "added_to_history": "raw_2024_2025 + uploaded_sales_csv (separate from synthetic)",
        "is_stale": bool(meta_out["is_stale"]) if meta_out else (max_dt < yesterday_d),
        "stale_message": meta_out["stale_message"] if meta_out else (f"data stale, upload sales till {yesterday_d.isoformat()}" if max_dt < yesterday_d else ""),
    }


def validate_and_save_stock_csv(
    csv_text: str,
    *,
    stock_out_path: Path | None = None,
) -> dict[str, Any]:
    """Validate uploaded current stock CSV and save to ``data/extended/uploaded/uploaded_stock.csv``."""
    required = {"outlet_id", "ingredient_id", "available_qty", "expiry_date"}
    df = _parse_csv_text(csv_text)
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"Missing required stock columns: {missing}")

    outlets, _, ingredients = _known_ids()
    df["outlet_id"] = df["outlet_id"].astype(str).str.strip()
    df["ingredient_id"] = df["ingredient_id"].astype(str).str.strip()
    bad_out = sorted(set(df["outlet_id"]) - outlets)
    if bad_out:
        raise ValueError(f"Unknown outlet_id(s): {bad_out}")
    bad_ing = sorted(set(df["ingredient_id"]) - ingredients)
    if bad_ing:
        raise ValueError(f"Unknown ingredient_id(s): {bad_ing}")

    qty = pd.to_numeric(df["available_qty"], errors="coerce")
    if qty.isna().any():
        bad_rows = [int(i) + 2 for i in df.index[qty.isna()].tolist()[:5]]
        raise ValueError(f"available_qty contains non-numeric or missing values on CSV line(s) {bad_rows}.")
    if (qty < 0).any():
        bad_rows = [int(i) + 2 for i in df.index[qty < 0].tolist()[:5]]
        raise ValueError(f"available_qty cannot be negative (CSV line(s) {bad_rows}).")
    df["available_qty"] = qty.astype(float)

    try:
        df["expiry_date"] = pd.to_datetime(df["expiry_date"], errors="raise").dt.strftime("%Y-%m-%d")
    except Exception as exc:
        raise ValueError(f"Invalid expiry_date values: {exc}") from exc

    has_batch_col = "batch_id" in df.columns
    if has_batch_col:
        df["batch_id"] = df["batch_id"].fillna("").astype(str).str.strip()
        non_empty = df.loc[df["batch_id"] != ""]
        dup_codes = non_empty.duplicated(subset=["outlet_id", "ingredient_id", "batch_id"], keep=False)
        if dup_codes.any():
            sample = non_empty.loc[dup_codes, ["outlet_id", "ingredient_id", "batch_id"]].drop_duplicates().head(3).to_dict("records")
            raise ValueError(f"Duplicate batch_id detected: {sample}.")
        empty_codes = df.loc[df["batch_id"] == ""]
        if not empty_codes.empty:
            dup_exact = empty_codes.duplicated(subset=["outlet_id", "ingredient_id", "available_qty", "expiry_date"], keep=False)
            if dup_exact.any():
                sample = empty_codes.loc[dup_exact, ["outlet_id", "ingredient_id", "available_qty", "expiry_date"]].drop_duplicates().head(3).to_dict("records")
                raise ValueError(f"Exact duplicate batch row detected (add a distinct batch_id or merge rows): {sample}.")
    else:
        dup_exact = df.duplicated(subset=["outlet_id", "ingredient_id", "available_qty", "expiry_date"], keep=False)
        if dup_exact.any():
            sample = df.loc[dup_exact, ["outlet_id", "ingredient_id", "available_qty", "expiry_date"]].drop_duplicates().head(3).to_dict("records")
            raise ValueError(f"Exact duplicate batch row detected (add a distinct batch_id or merge rows): {sample}.")

    out_cols = ["outlet_id", "ingredient_id", "available_qty", "expiry_date"] + (["batch_id"] if has_batch_col else [])
    out_path = Path(stock_out_path) if stock_out_path is not None else UPLOADED_STOCK_CSV
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df[out_cols].to_csv(out_path, index=False)
    return {
        "status": "ok",
        "rows_saved": int(len(df)),
        "outlets_covered": int(df["outlet_id"].nunique()),
        "ingredients_covered": int(df["ingredient_id"].nunique()),
        "multi_batch_ingredients": int((df.groupby(["outlet_id", "ingredient_id"]).size() > 1).sum()),
        "saved_to": out_path.name,
    }


def validate_and_save_calendar_csv(
    csv_text: str,
    *,
    calendar_out_path: Path | None = None,
    refresh_forecasts: bool = True,
) -> dict[str, Any]:
    """Validate optional upcoming festivals/events/promotions CSV and refresh live forecast(s)."""
    df = _parse_csv_text(csv_text)
    if "date" not in df.columns:
        raise ValueError("Missing required calendar column: ['date']")
    try:
        df["date"] = pd.to_datetime(df["date"], errors="raise").dt.strftime("%Y-%m-%d")
    except Exception as exc:
        raise ValueError(f"Invalid date values in calendar CSV: {exc}") from exc

    if "discount_pct" in df.columns:
        disc = pd.to_numeric(df["discount_pct"], errors="coerce").fillna(0.0)
        if ((disc < 0.0) | (disc > 25.0)).any():
            raise ValueError("discount_pct must be between 0 and 25 (matches max_promo_discount_pct policy).")
        df["discount_pct"] = disc

    out_path = Path(calendar_out_path) if calendar_out_path is not None else OPTIONAL_CALENDAR_CSV
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False)

    if refresh_forecasts and calendar_out_path is None:
        run_live_forecast(mode="synthetic", write_outputs=True)
        if UPLOADED_SALES_CSV.exists():
            run_live_forecast(mode="uploaded", write_outputs=True)

    return {
        "status": "ok",
        "rows_saved": int(len(df)),
        "saved_to": out_path.name,
        "dates": sorted(df["date"].unique().tolist()),
    }
