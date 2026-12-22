"""Phase A tests: feature parity, stale detection, weather fallback, no-future-sales, API."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src import config
from src.api.main import create_app
from tests.auth_helpers import make_authenticated_client
from src.forecasting.features import build_feature_row_batch, load_model_feature_metadata
from src.forecasting.live_engine import _build_history_demand_dict, load_combined_sales_history, run_live_forecast
from src.forecasting.weather import fetch_nagpur_weather_forecast
from src.io_utils import read_csv_safe


def test_feature_builder_matches_saved_forecast_features_on_dec01() -> None:
    """Spot-check exact parity for key numeric/lag/rolling features on 2025-12-01 OUT01 M01."""
    raw = read_csv_safe(config.RAW_SALES_CSV)
    ff = read_csv_safe(config.PROCESSED_DATA_DIR / "forecast_features.csv")
    ref = ff.loc[(ff["date"] == "2025-12-01") & (ff["outlet_id"] == "OUT01") & (ff["menu_item_id"] == "M01")].iloc[0]

    _, pairs_df, _ = load_combined_sales_history(mode="synthetic")
    pairs_one = pairs_df.loc[(pairs_df["outlet_id"] == "OUT01") & (pairs_df["menu_item_id"] == "M01")]
    hist = _build_history_demand_dict(
        raw[["date", "outlet_id", "menu_item_id", "demand_quantity"]],
        cutoff_exclusive=pd.Timestamp("2025-12-01"),
    )
    meta = load_model_feature_metadata()
    X = build_feature_row_batch(
        target_date=pd.Timestamp("2025-12-01"),
        pairs_df=pairs_one,
        history_demand=hist,
        weather_day={
            "weather_condition": str(ref["weather_condition"]),
            "temperature_c": float(ref["temperature_c"]),
            "rainfall_mm": float(ref["rainfall_mm"]),
            "humidity_pct": float(ref["humidity_pct"]),
        },
        calendar_override=None,
        feature_meta=meta,
    ).iloc[0]

    assert list(X.index) == meta["features"]
    for col in ("time_index", "dow_sin", "dow_cos", "month_sin", "month_cos", "lag_1", "lag_7", "rolling_mean_7", "rolling_std_7", "demand_trend_7_28", "demand_ratio_7_28", "demand_cv_28", "recent_demand_change", "menu_age_days", "outlet_age_days", "menu_age_weeks"):
        assert float(X[col]) == pytest.approx(float(ref[col]), rel=1e-6, abs=1e-6), f"Mismatch on {col}"


def test_stale_data_never_silently_filled_and_reports_exact_message() -> None:
    """If today is set ahead of max_sales_date + 1, live_engine flags stale and refuses to fill."""
    _, meta = run_live_forecast(
        mode="synthetic",
        today=date(2026, 12, 25),  # max synthetic date is 2026-12-20 -> stale!
        force_weather_fallback=True,
        write_outputs=False,
    )
    assert meta["is_stale"] is True
    assert meta["stale_message"] == "data stale, upload sales till 2026-12-24"
    assert meta["weather"]["weather_source"] == "historical_monthly_fallback"
    assert meta["weather"]["is_live_weather"] is False


def test_weather_fallback_labelled_clearly() -> None:
    w_map, w_meta = fetch_nagpur_weather_forecast([date(2026, 12, 21)], force_fallback=True)
    assert "2026-12-21" in w_map
    assert w_meta["weather_source"] == "historical_monthly_fallback"
    assert w_meta["is_live_weather"] is False


def test_api_cafe_live_returns_no_stock_prompt_and_backtest_vs_lag7(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.api.main.UPLOADED_STOCK_CSV", tmp_path / "nonexistent_uploaded_stock.csv")
    client = make_authenticated_client(tmp_path, sqlite_path=tmp_path / "test_live.sqlite")
    r = client.get("/api/cafe/live?outlet_id=OUT01&mode=synthetic")
    assert r.status_code == 200
    body = r.json()
    assert len(body["today_dishes"]) == 25
    assert len(body["seven_day_series"]) == 8
    assert body["meta"]["source"]["is_synthetic"] is True
    assert body["ingredient_shortages"]["stock_available"] is False
    assert "upload" in body["ingredient_shortages"]["message"].lower()
    assert body["backtest_2026"]["winner_by_wape"] in ("LightGBM", "same_weekday_last_week")
    assert "same_weekday_last_week_lag7" in body["backtest_2026"]


def test_optional_calendar_override_applies_to_feature_row() -> None:
    raw = read_csv_safe(config.RAW_SALES_CSV)
    _, pairs_df, _ = load_combined_sales_history(mode="synthetic")
    pairs_one = pairs_df.loc[(pairs_df["outlet_id"] == "OUT01") & (pairs_df["menu_item_id"] == "M01")]
    hist = _build_history_demand_dict(raw[["date", "outlet_id", "menu_item_id", "demand_quantity"]], cutoff_exclusive=pd.Timestamp("2025-12-01"))
    meta = load_model_feature_metadata()
    X = build_feature_row_batch(
        target_date=pd.Timestamp("2025-12-01"),
        pairs_df=pairs_one,
        history_demand=hist,
        weather_day={"weather_condition": "Clear", "temperature_c": 28.0, "rainfall_mm": 0.0, "humidity_pct": 50.0},
        calendar_override={("ALL", "ALL"): {"festival_name": "Diwali", "event_type": "Corporate Event", "event_scale": "Large", "is_promotion": True, "promotion_type": "Festival Discount", "discount_pct": 15.0}},
        feature_meta=meta,
    ).iloc[0]
    assert X["festival_name"] == "Diwali"
    assert float(X["is_public_holiday"]) == 1.0
    assert float(X["is_promotion"]) == 1.0
    assert float(X["discount_pct"]) == 15.0
    assert float(X["selling_price"]) == pytest.approx(float(X["regular_price"]) * 0.85, abs=0.02)


def test_upload_validators_block_bad_inputs_and_accept_valid(tmp_path: Path) -> None:
    from src.forecasting.uploads import (
        validate_and_save_calendar_csv,
        validate_and_save_sales_csv,
        validate_and_save_stock_csv,
    )

    # Sales: reject future date, negative demand, duplicates, bad columns
    with pytest.raises(ValueError, match="Missing required"):
        validate_and_save_sales_csv("date,outlet_id\n2026-12-20,OUT01\n", today=date(2026, 12, 21), sales_out_path=tmp_path / "s.csv", refresh_forecast=False)
    with pytest.raises(ValueError, match="Future sales date"):
        validate_and_save_sales_csv("date,outlet_id,menu_item_id,demand_quantity\n2026-12-21,OUT01,M01,10\n", today=date(2026, 12, 21), sales_out_path=tmp_path / "s.csv", refresh_forecast=False)
    with pytest.raises(ValueError, match="negative"):
        validate_and_save_sales_csv("date,outlet_id,menu_item_id,demand_quantity\n2026-12-20,OUT01,M01,-5\n", today=date(2026, 12, 21), sales_out_path=tmp_path / "s.csv", refresh_forecast=False)
    with pytest.raises(ValueError, match="duplicate"):
        validate_and_save_sales_csv("date,outlet_id,menu_item_id,demand_quantity\n2026-12-20,OUT01,M01,5\n2026-12-20,OUT01,M01,6\n", today=date(2026, 12, 21), sales_out_path=tmp_path / "s.csv", refresh_forecast=False)

    ok_s = validate_and_save_sales_csv("date,outlet_id,menu_item_id,demand_quantity\n2026-12-20,OUT01,M01,12\n", today=date(2026, 12, 21), sales_out_path=tmp_path / "s.csv", refresh_forecast=False)
    assert ok_s["rows_saved"] == 1 and ok_s["is_stale"] is False

    # Stock: reject unknown ingredient, accept valid
    with pytest.raises(ValueError, match="Unknown ingredient_id"):
        validate_and_save_stock_csv("outlet_id,ingredient_id,available_qty,expiry_date\nOUT01,BAD999,10,2026-12-25\n", stock_out_path=tmp_path / "st.csv")
    ok_st = validate_and_save_stock_csv("outlet_id,ingredient_id,available_qty,expiry_date\nOUT01,ING017,5.5,2026-12-25\n", stock_out_path=tmp_path / "st.csv")
    assert ok_st["rows_saved"] == 1

    # Calendar: reject discount > 25%, accept valid
    with pytest.raises(ValueError, match="discount_pct"):
        validate_and_save_calendar_csv("date,is_promotion,discount_pct\n2026-12-22,True,40\n", calendar_out_path=tmp_path / "c.csv", refresh_forecasts=False)
    ok_c = validate_and_save_calendar_csv("date,festival_name,is_promotion,discount_pct\n2026-12-25,Christmas,True,15\n", calendar_out_path=tmp_path / "c.csv", refresh_forecasts=False)
    assert ok_c["rows_saved"] == 1


def test_anti_leakage_post_today_sales_never_affect_forecast() -> None:
    """Running live forecast for today=2026-12-10 strictly ignores synthetic sales on >= 2026-12-10."""
    f1, m1 = run_live_forecast(mode="synthetic", today=date(2026, 12, 10), force_weather_fallback=True, write_outputs=False)
    assert m1["max_sales_date"] == "2026-12-09"
    assert m1["is_stale"] is False
    assert f1["date"].min() == "2026-12-10"
