# Stage 0 — Baseline Inspection Report (`KitchenIQ`)

> **Scope & Status:** Read-only baseline inspection performed on `2026-12-21`. No existing project files were modified, deleted, or overwritten. All data in this repository is **synthetic** (`is_synthetic == True` for all 91,375 rows) and December 2025 figures are **historical retrospective backtests**, not live inventory or live predictions.

---

## 1. Environment, Project Tree, Notebooks, Saved Models, and Processed Files

### Git / Version Control
- **No `.git` repository** is initialized in the project root (`c:\Users\bchandak\.gemini\antigravity\scratch\KitchenIQ`). File integrity for Stage 0 is verified via SHA-256 hashes (Section 8).

### Virtual Environment & Python Version
- **Venv path:** `venv\` (only virtual environment in project)
- **Python version:** `3.15.2` (matches `models/versions.json` and `models/optimized/versions.json`)
- **`src/requirements.txt`:** `0` bytes (empty)
- **`models/requirements-model.txt` & `models/optimized/requirements-model.txt`:**
  ```
  lightgbm==4.7.0
  pandas==3.1.2
  numpy==2.5.5
  joblib==1.6.0
  scikit-learn==1.10.0
  ```

### Full Installed Package List (`venv\Scripts\python.exe -m pip list`)
| Package | Version | Package | Version |
|---|---|---|---|
| `anyio` | `4.16.0` | `MarkupSafe` | `3.0.4` |
| `argon2-cffi` | `25.1.0` | `matplotlib` | `3.11.2` |
| `argon2-cffi-bindings` | `26.2.0` | `matplotlib-inline` | `0.2.2` |
| `arrow` | `1.4.0` | `mistune` | `3.4.0` |
| `asttokens` | `3.0.2` | `narwhals` | `2.31.0` |
| `async-lru` | `2.5.0` | `nbclient` | `0.11.0` |
| `attrs` | `26.1.0` | `nbconvert` | `7.18.0` |
| `babel` | `2.19.0` | `nbformat` | `5.11.1` |
| `beautifulsoup4` | `4.15.0` | `nest-asyncio2` | `1.7.4` |
| `certifi` | `2026.11.20` | `notebook` | `7.7.0` |
| `cffi` | `2.1.1` | `notebook_shim` | `0.2.4` |
| `charset-normalizer` | `3.5.3` | `numpy` | `2.5.5` |
| `cloudpickle` | `3.1.3` | `packaging` | `26.4` |
| `colorama` | `0.4.6` | `pandas` | `3.1.2` |
| `comm` | `0.2.3` | `pandocfilters` | `1.5.1` |
| `contourpy` | `1.4.0` | `parso` | `0.8.8` |
| `cycler` | `1.2.1` | `pillow` | `13.0.0` |
| `debugpy` | `1.8.22` | `pip` | `26.2.2` |
| `defusedxml` | `0.7.1` | `platformdirs` | `4.16.0` |
| `executing` | `2.3.0` | `prometheus_client` | `0.27.0` |
| `fastjsonschema` | `2.22.3` | `prompt_toolkit` | `3.0.53` |
| `fonttools` | `4.69.1` | `psutil` | `7.2.2` |
| `fqdn` | `1.6.0` | `pure_eval` | `0.2.4` |
| `h11` | `0.16.0` | `pycparser` | `3.12` |
| `httpcore2` | `2.18.1` | `Pygments` | `2.21.0` |
| `httpx2` | `2.18.1` | `pyparsing` | `3.3.4` |
| `idna` | `3.22` | `python-dateutil` | `4.0.0` |
| `ipykernel` | `7.4.0` | `python-json-logger` | `4.2.0` |
| `ipython` | `9.19.1` | `pywinpty` | `3.1.2` |
| `ipython_pygments_lexers` | `1.2.0` | `PyYAML` | `6.0.5` |
| `ipywidgets` | `8.1.9` | `pyzmq` | `27.3.0` |
| `isoduration` | `20.11.0` | `referencing` | `0.37.0` |
| `jedi` | `0.20.2` | `requests` | `2.34.2` |
| `Jinja2` | `3.1.6` | `rfc3339-validator` | `0.1.4` |
| `joblib` | `1.6.0` | `rfc3986-validator` | `0.1.1` |
| `json5` | `0.17.3` | `rfc3987-syntax` | `1.1.0` |
| `jsonpointer` | `3.12` | `rpds-py` | `2026.9.1` |
| `jsonschema` | `4.26.0` | `scikit-learn` | `1.10.0` |
| `jsonschema-specifications` | `2025.9.1` | `scipy` | `1.18.1` |
| `jupyter` | `1.1.1` | `seaborn` | `0.13.2` |
| `jupyter_builder` | `1.4.0` | `Send2Trash` | `2.2.0` |
| `jupyter_client` | `8.10.0` | `six` | `1.17.0` |
| `jupyter-console` | `6.6.3` | `soupsieve` | `4.1.5` |
| `jupyter_core` | `5.9.1` | `stack-data` | `0.6.3` |
| `jupyter-events` | `0.12.1` | `terminado` | `0.19.0` |
| `jupyter-lsp` | `2.3.1` | `threadpoolctl` | `3.8.0` |
| `jupyter_server` | `2.21.2` | `tornado` | `6.6.2` |
| `jupyter_server_terminals` | `0.5.4` | `traitlets` | `5.16.1` |
| `jupyterlab` | `4.7.0` | `truststore` | `0.10.5` |
| `jupyterlab_pygments` | `0.3.0` | `turbohtml` | `1.17.4` |
| `jupyterlab_server` | `2.29.0` | `typing_extensions` | `4.16.0` |
| `jupyterlab_widgets` | `3.0.17` | `tzdata` | `2026.6` |
| `kiwisolver` | `1.5.1` | `uri-template` | `1.3.0` |
| `lark` | `1.3.1` | `urllib3` | `2.8.1` |
| `lightgbm` | `4.7.0` | `wcwidth` | `0.9.6` |
|  |  | `webcolors` | `25.10.0` |
|  |  | `websocket-client` | `1.9.2` |
|  |  | `widgetsnbextension` | `4.0.16` |

*(No LLM, orchestration, vector-store, FastAPI, Streamlit, pytest, or dotenv packages are installed yet.)*

### Project Tree (excluding `venv\`, `__pycache__\`, `.ipynb_checkpoints\`)
| Relative Path | Size (bytes) | Last Modified |
|---|---|---|
| `data\raw\restaurant_sales.csv` | 37,080,634 | 2026-12-18 15:03:43 |
| `data\processed\feature_metadata.json` | 6,330 | 2026-12-18 16:36:07 |
| `data\processed\forecast_features.csv` | 51,346,782 | 2026-12-18 16:36:07 |
| `data\processed\ingredient_demand_daily.csv` | 508,740 | 2026-12-21 10:55:26 |
| `data\processed\ingredient_demand_weekly.csv` | 16,759 | 2026-12-21 10:55:26 |
| `data\processed\ingredients.csv` | 616 | 2026-12-21 10:55:26 |
| `data\processed\recipe_planning.sqlite` | 507,904 | 2026-12-21 10:55:26 |
| `data\processed\recipes.csv` | 5,217 | 2026-12-21 10:55:26 |
| `data\processed\recursive_forecast_backtest.csv` | 383,281 | 2026-12-18 17:32:32 |
| `data\processed\recursive_forecast_metrics.csv` | 625 | 2026-12-18 17:32:32 |
| `models\feature_metadata.json` | 6,330 | 2026-12-18 16:36:07 |
| `models\interval_metrics.json` | 667 | 2026-12-18 16:48:55 |
| `models\lightgbm_p10.pkl` | 1,411,770 | 2026-12-18 16:48:55 |
| `models\lightgbm_p10.txt` | 1,398,527 | 2026-12-18 16:48:55 |
| `models\lightgbm_p50.pkl` | 645,804 | 2026-12-18 16:48:55 |
| `models\lightgbm_p50.txt` | 637,484 | 2026-12-18 16:48:55 |
| `models\lightgbm_p90.pkl` | 584,125 | 2026-12-18 16:48:55 |
| `models\lightgbm_p90.txt` | 576,166 | 2026-12-18 16:48:55 |
| `models\lightgbm_point.pkl` | 487,999 | 2026-12-18 16:48:55 |
| `models\lightgbm_point.txt` | 480,667 | 2026-12-18 16:48:55 |
| `models\requirements-model.txt` | 83 | 2026-12-18 16:48:55 |
| `models\test_all_active.csv` | 210 | 2026-12-18 16:48:55 |
| `models\test_baselines.csv` | 486 | 2026-12-18 16:48:55 |
| `models\test_predictions.csv` | 335,890 | 2026-12-18 16:48:55 |
| `models\validation_all_active.csv` | 207 | 2026-12-18 16:48:55 |
| `models\validation_baselines.csv` | 478 | 2026-12-18 16:48:55 |
| `models\versions.json` | 144 | 2026-12-18 16:48:55 |
| `models\optimized\calibration.json` | 511 | 2026-12-18 16:57:19 |
| `models\optimized\feature_importance.csv` | 2,358 | 2026-12-18 16:57:19 |
| `models\optimized\feature_metadata.json` | 6,330 | 2026-12-18 16:36:07 |
| `models\optimized\hyperparameter_search.csv` | 468 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_p10.pkl` | 1,142,526 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_p10.txt` | 1,124,140 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_p50.pkl` | 863,555 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_p50.txt` | 853,624 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_p90.pkl` | 584,328 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_p90.txt` | 576,166 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_point.pkl` | 483,633 | 2026-12-18 16:57:19 |
| `models\optimized\lightgbm_point.txt` | 473,303 | 2026-12-18 16:57:19 |
| `models\optimized\requirements-model.txt` | 83 | 2026-12-18 16:48:55 |
| `models\optimized\test_baselines.csv` | 485 | 2026-12-18 16:57:19 |
| `models\optimized\versions.json` | 144 | 2026-12-18 16:48:55 |
| `notebooks\01_eda.ipynb` | 2,799,749 | 2026-12-18 17:34:44 |
| `notebooks\02_feature_engineering.ipynb` | 51,720 | 2026-12-18 17:34:44 |
| `notebooks\03_model_training.ipynb` | 192,932 | 2026-12-18 16:51:47 |
| `notebooks\04_model_optimization.ipynb` | 78,186 | 2026-12-18 16:57:38 |
| `notebooks\05_forecasting_engine.ipynb` | 93,183 | 2026-12-18 17:34:41 |
| `notebooks\06_recipe_and_ingredient_demand.ipynb` | 9,135 | 2026-12-18 18:06:44 |
| `src\requirements.txt` | 0 | 2026-12-18 15:00:46 |

- **`src\` contains NO Python modules yet** — only an empty `src/requirements.txt`.
- **No `README.md`, `PROGRESS.md`, `configs/`, `tests/`, `.env.example`, or `reports/` existed prior to this Stage 0 report.**
- All notebooks `01`–`05` have saved execution counts and no error outputs; `06_recipe_and_ingredient_demand.ipynb` has `execution_count: null` and empty `outputs: []` on every cell, yet its generated outputs exist in `data\processed\` with timestamp `2026-12-21 10:55:26` (indicating it was executed externally without saving outputs back to the notebook).

---

## 2. Dataset & Processed File Schemas

### 2.1 `data/raw/restaurant_sales.csv`
- **Rows / Columns:** `91,375` rows × `54` columns (complete grid: `731` dates × `5` outlets × `25` menu items = `91,375`)
- **Date range:** `2024-01-01` to `2025-12-31` (`731` unique dates; 2024 is a leap year)
- **Primary key:** `(date, outlet_id, menu_item_id)` — `0` duplicates, `0` gaps > 1 day

| Column | Dtype (pandas) | Nulls | Unique | Meaning | Verification Status |
|---|---|---:|---:|---|---|
| `date` | `str` (YYYY-MM-DD) | 0 | 731 | Calendar date of observation | Verified |
| `outlet_id` | `str` | 0 | 5 | Outlet identifier (`OUT01`–`OUT05`) | Verified |
| `outlet_name` | `str` | 0 | 5 | Outlet name (`Zaika Junction - ...`) | Verified |
| `city` | `str` | 0 | 1 | Constant value `'Nagpur'` | Verified |
| `location` | `str` | 0 | 5 | Neighborhood name (`Dharampeth`, `Sitabuldi`, `Sadar`, `Manish Nagar`, `Hingna`) | Verified |
| `location_type` | `str` | 0 | 5 | Outlet catchment archetype (`Mixed-Use`, `Commercial`, `Shopping`, `Residential`, `Educational`) | Verified |
| `seating_capacity` | `int64` | 0 | 5 | Static seats per outlet (`64`–`110`) | Verified |
| `outlet_opening_date` | `str` (YYYY-MM-DD) | 0 | 5 | Outlet launch date (`OUT05` opened `2024-04-01`; others pre-2024) | Verified |
| `menu_item_id` | `str` | 0 | 25 | Menu item ID (`M01`–`M25`) | Verified |
| `menu_item_name` | `str` | 0 | 25 | Menu item name (1:1 unique with `menu_item_id`) | Verified |
| `category` | `str` | 0 | 6 | Menu category (e.g., `Starters`, `Indian Breads`) | Verified |
| `cuisine` | `str` | 0 | 7 | Cuisine label (e.g., `North Indian`, `South Indian`, `Indo-Chinese`) | Verified |
| `dietary_type` | `str` | 0 | 2 | `Veg` or `Non-Veg` | Verified |
| `meal_type` | `str` | 0 | 6 | Typical meal slot (`Starter`, `Lunch/Dinner`, `All Day`, `Breakfast`, `Dessert`, `Beverage`) | Verified |
| `ingredient_tags` | `str` | 0 | 25 | Semicolon-delimited illustrative ingredient labels per item (e.g., `paneer;curd;capsicum;onion;spices`) | Verified (note mismatch vs `recipes.csv` in §6) |
| `launch_date` | `str` (YYYY-MM-DD) | 0 | 8 | Item launch date (5 items launched during 2024–2025: `M15`, `M02`, `M03`, `M19`, `M07`) | Verified |
| `is_seasonal` | `bool` | 0 | 2 | `True` only for `M23` (Sweet Lassi) and `M25` (Cold Coffee) | Verified |
| `is_available` | `bool` | 0 | 2 | Item availability flag (`True`: 80,952; `False`: 10,423) | Verified |
| `availability_status` | `str` | 0 | 5 | Reason (`Available`, `Not Launched`, `Out of Season`, `Temporarily Unavailable`, `Discontinued`) | Verified |
| `day_of_week` | `str` | 0 | 7 | Weekday name (`Monday`–`Sunday`) | Verified |
| `is_weekend` | `bool` | 0 | 2 | Weekend indicator | Verified |
| `month` | `int64` | 0 | 12 | Calendar month (`1`–`12`) | Verified |
| `season` | `str` | 0 | 4 | Season (`Winter`, `Summer`, `Monsoon`, `Post-Monsoon`) | Verified |
| `is_public_holiday` | `bool` | 0 | 2 | Public holiday indicator (`3,375` rows True) | Verified |
| `festival_name` | `str` | 81,000 | 17 | Festival name when applicable (`10,375` non-null; includes non-holiday festival days) | Verified |
| `is_school_college_vacation` | `bool` | 0 | 2 | School/college vacation flag | Verified (semantics inferred from name) |
| `temperature_c` | `float64` | 0 | 233 | Daily temperature °C (`18.0`–`47.0`); identical across all 5 outlets on a given date | Verified |
| `rainfall_mm` | `float64` | 0 | 89 | Daily rainfall mm (`0.0`–`149.1`); identical across all 5 outlets on a given date | Verified |
| `humidity_pct` | `float64` | 0 | 417 | Daily humidity % (`21.1`–`100.0`); identical across all 5 outlets on a given date | Verified |
| `weather_condition` | `str` | 0 | 6 | Bucketed label (`Clear`, `Cloudy`, `Cold`, `Heavy Rain`, `Hot`, `Light Rain`); identical across outlets per day | Verified |
| `regular_price` | `float64` | 0 | 35 | Base list price (`30.0`–`360.0`; currency **inferred** as INR given Nagpur/items, no currency column in CSV) | Partly inferred (unit) |
| `selling_price` | `float64` | 0 | 112 | Net price (`regular_price * (1 - discount_pct / 100)`, max error `7.1e-15`) | Verified |
| `discount_pct` | `float64` | 0 | 6 | Discount percentage (`0.0`–`25.0`; > 0 iff `is_promotion == True`) | Verified |
| `is_promotion` | `bool` | 0 | 2 | Promotion active flag (`9,573` rows True) | Verified |
| `promotion_id` | `str` | 81,802 | 100 | Promotion campaign ID (non-null iff `is_promotion == True`) | Verified |
| `promotion_type` | `str` | 81,802 | 6 | Campaign category (`Seasonal Campaign`, `Festival Discount`, `Weekend Special`, `Limited-Time Offer`, `Outlet-Specific Discount`, `New Menu Launch Offer`) | Verified |
| `promotion_start_date` | `str` (YYYY-MM-DD) | 81,802 | 95 | Start date of active promotion (`<= date` on all active promo rows) | Verified |
| `promotion_end_date` | `str` (YYYY-MM-DD) | 81,802 | 93 | End date of active promotion (`>= date` on all active promo rows) | Verified |
| `is_limited_time_offer` | `bool` | 0 | 2 | `True` iff `promotion_type == 'Limited-Time Offer'` (`1,304` rows) | Verified |
| `is_local_event` | `bool` | 0 | 2 | Local event flag (`5,800` rows True) | Verified |
| `event_name` | `str` | 85,575 | 18 | Event title (e.g., `T20 Screening Weekend`, `Orange City Trade Expo`); non-null iff `is_local_event == True` | Verified |
| `event_type` | `str` | 85,575 | 6 | Event category (`Exhibition`, `Corporate Event`, `Cultural Celebration`, `Cricket Screening`, `College Festival`, `Shopping Festival`) | Verified |
| `event_scale` | `str` | 85,575 | 3 | Event magnitude (`Small`, `Medium`, `Large`) | Verified |
| `is_outlet_open` | `bool` | 0 | 2 | Whether outlet operated on `date` (`False`: 3,600 rows; `operating_hours == 0.0` when False) | Verified |
| `operating_hours` | `float64` | 0 | 17 | Daily hours open (`0.0` when closed; `4.5`–`13.5` when open) | Verified |
| `delivery_available` | `bool` | 0 | 2 | Delivery channel availability (`False` when closed; also some open days) | Verified |
| `dine_in_available` | `bool` | 0 | 2 | Dine-in channel availability (`False` when closed; also some open days) | Verified |
| `demand_quantity` | `int64` | 0 | 214 | Daily servings demanded (`0`–`256`, mean `32.96`, median `27.0`) | Verified (units = servings, inferred from NB06) |
| `quantity_sold` | `int64` | 0 | 214 | Daily servings sold; **identical to `demand_quantity` on every row** | Verified |
| `lost_sales_quantity` | `int64` | 0 | 1 | **Constant `0` on all 91,375 rows** | Verified |
| `stockout_flag` | `bool` | 0 | 1 | **Constant `False` on all 91,375 rows** | Verified |
| `revenue` | `float64` | 0 | 3,759 | `quantity_sold * selling_price` (max error `3.64e-12`) | Verified |
| `zero_type` | `str` | 0 | 3 | `Not Zero` (78,080), `Structural Zero` (13,259: closed/unavailable), `Genuine Zero Demand` (36: active & demand == 0) | Verified |
| `is_synthetic` | `bool` | 0 | 1 | **Constant `True` on all 91,375 rows** | Verified |

### 2.2 `data/processed/forecast_features.csv` & `data/processed/feature_metadata.json`
- **Rows / Columns:** `91,375` rows × `79` columns (`4` metadata/target columns + `75` model features: `13` categorical, `62` numeric)
- **Date range:** `2024-01-01` to `2025-12-31` (`731` dates)
- **Splits (`split` column):**
  - `train`: `2024-01-01` to `2025-09-30` (`639` days, `79,875` total / `67,729` active)
  - `validation`: `2025-10-01` to `2025-11-30` (`61` days, `7,625` total / `6,974` active)
  - `test`: `2025-12-01` to `2025-12-31` (`31` days, `3,875` total / `3,413` active)
- **Columns verified from `02_feature_engineering.ipynb` & `feature_metadata.json`:**
  - Meta/target (4): `date` (`str`), `split` (`str`), `is_active` (`bool`: `is_outlet_open & is_available`), `demand_quantity` (`int64`).
  - Categorical (13): `outlet_id`, `menu_item_id`, `location_type`, `category`, `cuisine`, `dietary_type`, `meal_type`, `season`, `festival_name`, `weather_condition`, `promotion_type`, `event_type`, `event_scale`. **Warning:** `'None'` is stored as literal text; default `pd.read_csv` converts it to `NaN` (81,000–85,575 fake nulls) unless `keep_default_na=False, na_values=['']` is passed.
  - Exogenous / static / calendar numeric (38): `seating_capacity`, `regular_price`, `selling_price`, `discount_pct`, `temperature_c`, `rainfall_mm`, `humidity_pct`, `operating_hours`, `is_weekend`, `is_public_holiday`, `is_school_college_vacation`, `is_promotion`, `is_local_event`, `is_limited_time_offer`, `is_seasonal`, `delivery_available`, `dine_in_available`, `day`, `day_of_week_num`, `week_of_year`, `month_num`, `quarter`, `day_of_year`, `is_month_start`, `is_month_end`, `time_index` (days since `2024-01-01`), `dow_sin`, `dow_cos`, `month_sin`, `month_cos`, `menu_age_days`, `outlet_age_days`, `menu_age_weeks`, `is_new_item` (`<30d`), `is_recently_launched` (`<90d`), `promo_days_elapsed`, `promo_days_remaining`, `promo_duration_days`. All stored as `float64`.
  - History-based numeric (24, computed from `historical_demand = demand_quantity.where(is_active)` shifted by `>=1` day): `lag_{1,2,3,7,14,21,28}` (nulls `13,371`–`16,332`), `rolling_{mean,std}_{7,14,28}` (min_periods=3, nulls `11,483`–`11,941`), `rolling_{min,max}_{7,28}` (nulls `11,483`–`11,941`), `history_count_{7,14,28}` (0 nulls), `demand_trend_7_28`, `demand_ratio_7_28`, `demand_cv_28`, `recent_demand_change`.
- **`feature_metadata.json`:** top-level keys `target`, `features` (75), `categorical_features` (13), `numeric_features` (62), `category_levels` (includes `'Unknown'` and `'None'` where applicable), `lags` (`[1,2,3,7,14,21,28]`), `windows` (`[7,14,28]`), `train_end` (`2025-09-30`), `validation_end` (`2025-11-30`), `forecast_protocol` (`rolling one-day-ahead`), `time_index_origin` (`2024-01-01`), `pandas_version` (`3.1.2`), `numpy_version` (`2.5.5`).

### 2.3 `data/processed/recursive_forecast_metrics.csv`
- **Rows / Columns:** `7` rows × `6` columns (active rows only, `sum(rows) = 3,077`), generated by `05_forecasting_engine.ipynb`.
- **Schema:** `horizon` (`int64`, 1–7), `rows` (`float64`, active rows per horizon: 405–454), `MAE` (`float64`, `7.27`–`8.55`), `WAPE_pct` (`float64`, `16.81%`–`20.01%`), `coverage_pct` (`float64`, `74.01%`–`79.74%`), `mean_width` (`float64`, `22.08`–`24.14`). All verified against notebook 05 source code.

### 2.4 `data/processed/ingredients.csv`
- **Rows / Columns:** `31` rows × `3` columns (`0` nulls).
- **Schema:** `ingredient_id` (`str`, `ING001`–`ING031`), `ingredient_name` (`str`, sorted unique recipe ingredients), `unit` (`str`: `kg` or `L`; liquids = `{Oil, Cream, Soy sauce, Milk, Water}`). Verified from NB06 cell 3.

### 2.5 `data/processed/recipes.csv`
- **Rows / Columns:** `125` rows × `6` columns (`0` nulls, `0` duplicate `[menu_item_id, ingredient_id]`, `0` values `<= 0`).
- **Schema:** `menu_item_name` (`str`, 25 unique), `ingredient_name` (`str`, 31 unique), `qty_per_serving` (`float64`, converted from g/mL ÷ 1000 into `kg`/`L`), `menu_item_id` (`str`, 25 unique), `ingredient_id` (`str`, 31 unique), `unit` (`str`: 98 `kg`, 27 `L`). Illustrative assumptions, verified from NB06 cell 3.

### 2.6 `data/processed/ingredient_demand_daily.csv`
- **Rows / Columns:** `4,340` rows × `10` columns (`0` nulls, `0` duplicates on `[origin, date, outlet_id, ingredient_id]`).
- **Origins / Dates:** `4` origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`); `date` `2025-12-01` to `2025-12-28` (`28` unique days; `28 × 5 outlets × 31 ingredients = 4,340`).
- **Schema:** `origin` (`str`), `date` (`str`), `outlet_id` (`str`), `ingredient_id` (`str`), `ingredient_name` (`str`), `unit` (`str`), `point_qty` (`float64`, 0–61.58), `low_qty` (`float64`, sum of `p10 × qty_per_serving`, 0–47.33), `central_qty` (`float64`, sum of `p50 × qty_per_serving`, 0–57.60), `high_qty` (`float64`, sum of `p90 × qty_per_serving`, 0–75.70). Verified from NB06 cell 5; spot-check on Paneer OUT01 `2025-12-22` matched exactly (`25.251980`, diff `0.00e+00`).

### 2.7 `data/processed/ingredient_demand_weekly.csv`
- **Rows / Columns:** `155` rows × `9` columns (`0` nulls, `0` duplicates on `[origin, outlet_id, ingredient_id]`).
- **Origin:** single latest origin `2025-12-21` (`5 outlets × 31 ingredients = 155`).
- **Schema:** `origin`, `outlet_id`, `ingredient_id`, `ingredient_name`, `unit`, `point_qty` (0–404.98), `low_qty` (0–305.40), `central_qty` (0–388.21), `high_qty` (0–496.09). Verified exact sum of `ingredient_demand_daily.csv` for `origin == '2025-12-21'` (max diff `0.0`).

### 2.8 `data/processed/recipe_planning.sqlite`
- **Tables (row counts match CSVs exactly):**
  - `menu_items` (`25` rows): `menu_item_id:TEXT`, `menu_item_name:TEXT`
  - `outlets` (`5` rows): `outlet_id:TEXT`, `outlet_name:TEXT`
  - `ingredients` (`31` rows): `ingredient_id:TEXT`, `ingredient_name:TEXT`, `unit:TEXT`
  - `recipes` (`125` rows): `menu_item_name:TEXT`, `ingredient_name:TEXT`, `qty_per_serving:REAL`, `menu_item_id:TEXT`, `ingredient_id:TEXT`, `unit:TEXT`
  - `ingredient_demand_daily` (`4,340` rows): `origin:TIMESTAMP`, `date:TIMESTAMP`, `outlet_id:TEXT`, `ingredient_id:TEXT`, `ingredient_name:TEXT`, `unit:TEXT`, `point_qty:REAL`, `low_qty:REAL`, `central_qty:REAL`, `high_qty:REAL`
  - `ingredient_demand_weekly` (`155` rows): `origin:TIMESTAMP`, `outlet_id:TEXT`, `ingredient_id:TEXT`, `ingredient_name:TEXT`, `unit:TEXT`, `point_qty:REAL`, `low_qty:REAL`, `central_qty:REAL`, `high_qty:REAL`

---

## 3. Exact Schema & Compatibility of `recursive_forecast_backtest.csv`

- **Shape:** `3,500` rows × `11` columns (`3,077` active, `423` inactive)
- **Origins:** `2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21` (4 non-overlapping 7-day windows)
- **Target dates:** `2025-12-01` to `2025-12-28` (`28` unique days; Dec 29–31 missing)
- **Duplicates:** `0` on `[origin, date, outlet_id, menu_item_id]`, `0` on `[date, outlet_id, menu_item_id]`
- **Nulls:** `0` across all 11 columns

| Column | Dtype | Meaning (verified from NB05 `forecast()` and replay cell) |
|---|---|---|
| `date` | `str` (YYYY-MM-DD) | Target forecast date (`origin + horizon days`) |
| `outlet_id` | `str` | Outlet ID (`OUT01`–`OUT05`) |
| `menu_item_id` | `str` | Menu item ID (`M01`–`M25`) |
| `is_active` | `bool` | Whether outlet was open & item available on `date` (`0.0` forecasts forced when `False`) |
| `point` | `float64` | Recursive LightGBM point forecast (`>= 0`, `min=0.0`, `max=154.389`) |
| `p10` | `float64` | Sorted, symmetrically padded (`-0.22929`), zero-clipped lower 10th-percentile forecast (`min=0.0`, `max=122.464`) |
| `p50` | `float64` | Sorted median forecast (`min=0.0`, `max=148.025`) |
| `p90` | `float64` | Sorted, symmetrically padded (`+0.22929`) upper 90th-percentile forecast (`min=0.0`, `max=180.061`) |
| `horizon` | `int64` | Forecast lead time in days (`1`–`7`; matches `(date - origin).days` on all 3,500 rows) |
| `origin` | `str` (YYYY-MM-DD) | Last historical date observed before recursive rollout began |
| `demand_quantity` | `int64` | Realized actual demand joined from `raw` for backtest evaluation (`0` mismatches vs `raw`) |

### Can `recursive_forecast_backtest.csv` feed `06_recipe_and_ingredient_demand.ipynb`?
- **YES.** It contains all 8 required columns with **exact matching names**: `origin`, `date`, `outlet_id`, `menu_item_id`, `point`, `p10`, `p50`, `p90`.
- **Column mappings needed:** **None.** (Extra columns `is_active`, `horizon`, `demand_quantity` are ignored by NB06. However, downstream live planning must never read `demand_quantity` from backtest files.)

---

## 4. Root Cause of `NameError: name 'pred' is not defined` in `06_recipe_and_ingredient_demand.ipynb`

### Cell Order on Disk
| Index | Cell ID | Type | `execution_count` | Outputs | Defines / Uses `pred` |
|---|---|---|---|---|---|
| 0 | `6fa98cd3` | Markdown | — | — | Title / disclaimer |
| 1 | `b5017d5e` | Code | `null` | `[]` | **DEFINES `pred`** (`pred = pd.read_csv(OUT/'recursive_forecast_backtest.csv', parse_dates=['date','origin'])`) and runs 4 assertions |
| 2 | `3e9cb9b6` | Markdown | — | — | `## Recipe master` |
| 3 | `a15a9ede` | Code | `null` | `[]` | Defines `recipes`, `liquids`, `names`, `ingredients`, `recipe` |
| 4 | `06784c65` | Markdown | — | — | `## Ingredient requirements` |
| 5 | `7dd8cb85` | Code | `null` | `[]` | **USES `pred`** (`detail,daily=ingredient_demand(pred,recipe)`) |
| 6 | `64841ba2` | Code | `null` | `[]` | Saves CSVs & `recipe_planning.sqlite` |
| 7 | `8a8a750f` | Markdown | — | — | `## Next steps` |

### Evidence & Root Cause
1. In the saved notebook on disk, `pred` **is** defined in Cell 1 (`b5017d5e`, line 30 of the `.ipynb` JSON) before Cell 5 (`7dd8cb85`, line 121) consumes it.
2. Executing Cells 1, 3, and 5 sequentially in-memory against the current `data/processed/recursive_forecast_backtest.csv` **succeeded with zero errors** (`pred in ns=True`, printed `Recipe and demand checks passed`).
3. All saved cells have `execution_count: null` and empty `outputs: []` — no traceback is stored in the file itself. Moreover, Cell 6's outputs already exist on disk dated `2026-12-21 10:55:26` and match Cell 5's calculations exactly (`0.00e+00` diff).
4. **Root cause:** `NameError: name 'pred' is not defined` cannot occur on a fresh top-to-bottom run of the current saved notebook. It happens when **Cell 5 (`7dd8cb85`) is executed out of order** (without first running Cell 1 `b5017d5e` in the active kernel, e.g., after kernel restart or running only from the middle of the notebook), or if an earlier version/run failed inside Cell 1 before line 30 executed.

---

## 5. Saved Model Load Check & Interface Mismatches

### Load Check Results (all passed)
| Directory | Artifact | Type | Features | Trees / `best_iteration_` | `.pkl` vs `.txt` Max Diff | Feature Names Match `feature_metadata.json` |
|---|---|---|---:|---:|---:|---|
| `models/` | `lightgbm_point.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 165 | `0.00e+00` | `True` |
| `models/` | `lightgbm_p10.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 474 | `0.00e+00` | `True` |
| `models/` | `lightgbm_p50.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 215 | `0.00e+00` | `True` |
| `models/` | `lightgbm_p90.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 196 | `0.00e+00` | `True` |
| `models/optimized/` | `lightgbm_point.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 312 | `0.00e+00` | `True` |
| `models/optimized/` | `lightgbm_p10.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 734 | `0.00e+00` | `True` |
| `models/optimized/` | `lightgbm_p50.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 289 | `0.00e+00` | `True` |
| `models/optimized/` | `lightgbm_p90.{pkl,txt}` | `LGBMRegressor` / `Booster` | 75 | 196 | `0.00e+00` | `True` |

*(Note: `lightgbm_p90.txt` is byte-for-byte identical between `models/` and `models/optimized/` because validation tuning did not beat the original P90 pinball loss: `1.7218` vs `1.7219`–`1.7277`.)*

### Module / Notebook Interface Mismatches & Risks
1. **No `src/` modules exist:** Feature engineering (`02`) is copy-pasted into `05_forecasting_engine.ipynb` (`build_features`), and model evaluation helpers are duplicated across `03` and `04`. (NB05 did verify parity on the last historical day.)
2. **`models/test_predictions.csv` vs `recursive_forecast_backtest.csv`:** `models/test_predictions.csv` (from NB03, unoptimized & uncalibrated) has columns `['date','outlet_id','menu_item_id','demand_quantity','point','p10','p50','p90']` (3,413 active rows, Dec 1–31) and **lacks `origin` and `horizon`**, so it cannot directly substitute for `recursive_forecast_backtest.csv` in NB06.
3. **Categorical dtype / `'None'` CSV trap:** Plain `pd.read_csv('data/processed/forecast_features.csv')` silently parses literal `'None'` as `NaN` in `festival_name`, `promotion_type`, `event_type`, and `event_scale`. Readers must pass `keep_default_na=False, na_values=['']` and restore `pd.Categorical` levels from `feature_metadata.json`.
4. **No `config.py` / centralized pathing:** Every notebook discovers `ROOT` independently using ad-hoc `Path.cwd()` heuristics (`06` searches for `data/raw/restaurant_sales.csv`, `03`/`04` check `data/processed`, `02`/`05` check `data/raw`).
5. **Unverified `.env` / LLM stack:** No API configuration, `.env.example`, or orchestration modules exist yet.

---

## 6. Confirmed Defects, Discrepancies, and Limitations

| # | Severity | Finding | Evidence (Counts / Examples) |
|---|---|---|---|
| D1 | **High (Requirement / Data Contradiction)** | **Zero historical stock-outs in raw dataset** (contradicts task description stating raw data contains stock-outs). | `stockout_flag == True`: `0 / 91,375`; `lost_sales_quantity > 0`: `0 / 91,375`; `demand_quantity != quantity_sold`: `0 / 91,375`. Downstream stock-out risk estimation cannot be trained or calibrated from historical stock-outs in this CSV and must use synthetic opening stock / simulation clearly labelled as synthetic. |
| D2 | **High (Forecast Realism / Exogenous Leakage Proxy)** | **Realized future weather is used as an exogenous input** during backtesting and recursive forecasting (`05_forecasting_engine.ipynb` cell 7 passes `raw` future weather rows). | `forecast_features.csv` `temperature_c` and `rainfall_mm` match `raw` realized values exactly (`allclose == True`). NB05 comments note this is a proxy for weather forecasts; true operational forecasts would degrade in accuracy under weather forecast error. |
| D3 | **Medium (Calibration / Under-Coverage & Negative Bias)** | **Symmetric 1-step conformal padding (`+0.22929`) under-covers the upper tail in December 2025**, especially in multi-horizon recursive replay. | `calibration.json`: val 1-step coverage `80.01%` (below `9.41%`, above `10.58%`), Dec 1-step coverage `78.32%` (below `8.26%`, above `13.42%`, `point` bias `-1.56`, `p50` bias `-2.14`). Recursive multi-horizon active rows (`n=3,077`): coverage `77.12%` (below `7.93%`, above **`14.95%`**), horizon 4 drops to `74.01%`. Horizon-specific / asymmetric calibration was not applied. |
| D4 | **Medium (Missing Tail Dates & Overlap Semantics)** | **`recursive_forecast_backtest.csv` omits Dec 29–31, 2025** and uses 4 fixed weekly origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`). | `375` Dec 29–31 rows (`336` active) present in `raw` are absent from `recursive_forecast_backtest.csv` (`3,500` vs `3,875` Dec rows). |
| D5 | **Medium (Data Portability)** | **Literal `'None'` strings in `forecast_features.csv` become `NaN`** if read with default `pd.read_csv`. | `festival_name`: `81,000` `'None'` → `NaN`; `promotion_type`: `81,802`; `event_type`: `85,575`; `event_scale`: `85,575`. Safe read with `keep_default_na=False, na_values=['']` yields `0` nulls. |
| D6 | **Medium (Probabilistic Aggregation Assumption)** | **Ingredient `low_qty`/`high_qty` are naive sums of marginal item P10/P90 quantiles**, not calibrated joint aggregate quantiles (documented inside NB06 markdown). | Summing marginal quantiles ignores cross-item correlation and error propagation across horizons. Stock-out probability must NOT treat `low_qty`/`high_qty` directly as true P10/P90 ingredient quantiles. |
| D7 | **Low–Medium (Recipe vs `ingredient_tags` Mismatch)** | **Illustrative recipes in `recipes.csv` do not match `raw.ingredient_tags` 1:1.** | Examples: `M02 Malai Paneer Tikka` has `cashew` in `raw_tags` (omitted in `recipes.csv`); `M04 Tandoori Chicken` has `ginger_garlic` (omitted); `M06 Paneer Butter Masala` lacks `onion` in `raw_tags` but includes `Onion` (50g) in `recipes.csv`. |
| D8 | **Low (Reproducibility / Empty `src/`)** | **No Python package in `src/`, empty `src/requirements.txt`, no `.git`, and NB06 saved without outputs.** | `src/` contains only 0-byte `requirements.txt`. NB06 has `execution_count: null` on all cells while its output artifacts exist on disk from `2026-12-21 10:55:26`. |

### Checks Passed with **Zero** Defects Found
- **Temporal leakage in lag/rolling features:** `0` violations (`lag_{1,7,28}` match `g.shift(lag)` and `rolling_mean_7` matches `shift(1).rolling(7, min_periods=3).mean()`). Target/ex-post columns (`quantity_sold`, `revenue`, `lost_sales_quantity`, `stockout_flag`, `zero_type`, `historical_demand`) are excluded from model features.
- **Duplicate keys:** `0` in `raw` (`[date, outlet_id, menu_item_id]`), `0` in `forecast_features.csv`, `0` in `recursive_forecast_backtest.csv` (`[origin, date, outlet_id, menu_item_id]` and `[date, outlet_id, menu_item_id]`), `0` in `recipes.csv`, `0` in `ingredient_demand_daily.csv`, `0` in `ingredient_demand_weekly.csv`.
- **Quantile crossing:** `0` in `recursive_forecast_backtest.csv` (`p10 > p50`: 0, `p50 > p90`: 0), `0` in `models/test_predictions.csv`, `0` in `ingredient_demand_daily.csv` / `weekly.csv` (`low_qty > central_qty`: 0, `central_qty > high_qty`: 0).
- **Negative forecasts / quantities:** `0` in `recursive_forecast_backtest.csv`, `0` in `models/test_predictions.csv`, `0` in `ingredient_demand_daily.csv` / `weekly.csv`, `0` in `recipes.csv` (`qty_per_serving <= 0`: 0).
- **Promotion / event date consistency:** `0` rows where `is_promotion == True` falls outside `[promotion_start_date, promotion_end_date]`, `0` rows with `discount_pct == 0` during promo, `0` rows with `discount_pct > 0` outside promo, `0` `promo_days_elapsed < 0` or `promo_days_remaining < 0`.
- **NB06 unit & math check:** Spot-check on `OUT01`, `2025-12-22`, `Paneer`: `25.251980 kg` (`0.00e+00` diff vs file). Weekly totals equal exact sums of `origin == '2025-12-21'` daily rows (`0.0` diff). SQLite tables match CSV row counts exactly.

---

## 7. Dataset Identity Check

- **Intended dataset?** **YES.**
  - **Outlets:** `5` (`OUT01`–`OUT05`: Dharampeth, Sitabuldi, Sadar, Manish Nagar, Hingna — all in Nagpur).
  - **Menu items:** `25` (`M01`–`M25`: Paneers, chicken dishes, dals, biryanis, rice/noodles, dosas/idli, breads, dessert, beverages).
  - **Rows:** `91,375` (`731` dates × `5` outlets × `25` menu items; `2024-01-01` to `2025-12-31`).
  - **Caveat:** As noted in D1, `stockout_flag` is `False` and `lost_sales_quantity` is `0` across the entire file.

---

## 8. File Integrity Manifest (SHA-256 Baseline Before Writing This Report)

No `.git` repository exists. Below is the complete SHA-256 manifest of all 49 pre-existing project files (excluding `venv\`). A post-write verification confirmed **0 pre-existing files modified or deleted**; only `reports\00_baseline.md` was added.

```text
095F27976360F1CA3032E98E63CB2390689BB779F5BBD23701F882DACE9EE33A  data\processed\feature_metadata.json
C903E8539373DB3EC988905512DBED2F9CC743616280EC38D146F01E0E2884C9  data\processed\forecast_features.csv
F4A41672049080CFB8A9968648C371BA0DE3C601987FD9859061513FE930804C  data\processed\ingredient_demand_daily.csv
6FD4799170106C22EFC5FA5476DF03206867D3A415D4B86FFEB40E8D82FDF2A7  data\processed\ingredient_demand_weekly.csv
B02EFCFBCF09026000F32CCEB6A34D1A91B4641EF5A3BC69A0DCBCB24B0F305B  data\processed\ingredients.csv
7DFCFC9FA96B39C6871979DFE2098D9F5984C977E94656E05BF923DD54194083  data\processed\recipe_planning.sqlite
880B1184617BAF13B01453802DCCF4C855F6B651F54832A42AC5C0CDABE65320  data\processed\recipes.csv
E8D91F771D888338CEFEB536C665FD5E8261F3B5CE287ABB567F93B16C00E787  data\processed\recursive_forecast_backtest.csv
122238AE69A05123EF01D0BE4105EEEE6FF872511F93B75A66275AE33774CDF3  data\processed\recursive_forecast_metrics.csv
C9E290E6EF4C5625ECC9ED55546FC15BD2FA20CBDBA766A7BAD68DAA098C91C8  data\raw\restaurant_sales.csv
095F27976360F1CA3032E98E63CB2390689BB779F5BBD23701F882DACE9EE33A  models\feature_metadata.json
9F0FC338BA518A2C27AF1A9D98DE18A80C700CEF6883230E981DAE90DC1B2BBF  models\interval_metrics.json
B0D5B03A789D5A6E5091B1947D832C076B8CC56D760FA260B562FB7B833DD4EB  models\lightgbm_p10.pkl
C75632D3B04B6C2A94C8B070CC9D03851BC570E298DE2E2065499A4F551B1EC1  models\lightgbm_p10.txt
AFF44BE3E7839B367E561DA10DB6612E71F57BFA3DD62D31C0D0308934AE16EC  models\lightgbm_p50.pkl
09AED204AB3FF8068F1357F7693C80B0A11D067EB3A87EE87ED3E38ED35F7CB5  models\lightgbm_p50.txt
CC0B59B503BE354DBBBD083FCB80106B0ED0F1A72E0568E4B8E44FAE1E7FF182  models\lightgbm_p90.pkl
1D3FE8277110D2EB00021B7C66A2B498AD8FC4B348076B5970F7E44B5B1DF8B6  models\lightgbm_p90.txt
2AF51B0DE41ECAD1DECA9B349EBDE7E424CF03E47688D2C9EF3034D566CEDBDB  models\lightgbm_point.pkl
8887BD1C8AC760173CA7C18B37AF6F65C8D538C7CCBF0AAF46C48C6D9BB0897B  models\lightgbm_point.txt
6EFD2A47FF30CD81D4755EB2A63D92D4D26810854601D58745457E9E0D0CD335  models\optimized\calibration.json
239ED55E07529085C725819134A53657D81CD86E534AFAFF8B323EBE758D0D82  models\optimized\feature_importance.csv
095F27976360F1CA3032E98E63CB2390689BB779F5BBD23701F882DACE9EE33A  models\optimized\feature_metadata.json
121903833EE33D5CEC62A706D92587A825CAE0B5E2C5D4F143AC3AD9DCA51E40  models\optimized\hyperparameter_search.csv
10CC79A35CBB63FBC1F8BF4A87AEE774226F9AEFAF4BC351C3980DEE9B5E5E2B  models\optimized\lightgbm_p10.pkl
B65242E672399C6EF35EF8021E257738349DCCAE1F59B1A8F2EE6003EEA6038D  models\optimized\lightgbm_p10.txt
133CF98F72B96F391C45332290BBC6B1FC84D92C67051349FF71585BA67CAA95  models\optimized\lightgbm_p50.pkl
7AA9BD2980AF10911606DBD25C95949E9BBA43CEC9DCC49660914E6807662C32  models\optimized\lightgbm_p50.txt
639A7E6CD277F5417035A34D2F3EE200D0915A980C8C6135B6AB151EE518AA49  models\optimized\lightgbm_p90.pkl
1D3FE8277110D2EB00021B7C66A2B498AD8FC4B348076B5970F7E44B5B1DF8B6  models\optimized\lightgbm_p90.txt
E3CD2A315E4FAD5E63138FDD902DBB337F059FDC7A85DB0905D514836635C2E7  models\optimized\lightgbm_point.pkl
4F5367ACF16663BC2FC346243BBF443CCC19AA03AD48487970A80F7886A98950  models\optimized\lightgbm_point.txt
CEACA27D6EF58F50C405DBCE29942589B3C8B378462E0635668C2777EE608226  models\optimized\requirements-model.txt
BFD2BAB4EDFD0056CF80CD0C6041529945CFDCE138B92108B3F2330C15634074  models\optimized\test_baselines.csv
B1ED3B126D89845E9582636FDAD8F698C6CD55E889AFFC094A51676673655CC3  models\optimized\versions.json
CEACA27D6EF58F50C405DBCE29942589B3C8B378462E0635668C2777EE608226  models\requirements-model.txt
2B475CA7EFBFFCBA19703761E65FC75B23C309F2CF1E45DCB09CE800BBE7B936  models\test_all_active.csv
60FA87999E789B66A0800A12F7C0123E3C15B4451C3BBC2DA8217F9265FB460B  models\test_baselines.csv
B10E33EBD82064D1C49E5BD6A077819A703C590C0EE4113D2CF2F1ADEA43F32B  models\test_predictions.csv
5E522090F13443FA4464EDDF11180F7DF0D12DDC473C1FE29D78CEEF46CC533B  models\validation_all_active.csv
6C5FB61E3AC6E54E0D4C40895068C91067F988038122690A18A090B2C430B072  models\validation_baselines.csv
B1ED3B126D89845E9582636FDAD8F698C6CD55E889AFFC094A51676673655CC3  models\versions.json
CF816CEDD2CF16CF98F78530A9E3D93765B75C1FD763F47EA3B96504DDDAEB95  notebooks\01_eda.ipynb
2F8FF4248C9D33C5C7A39A223F88FEE5E983302B7FF2C11ADC450562629C7833  notebooks\02_feature_engineering.ipynb
0A6F4FB36F6BD0A0EB5099ABF6E0F8E11E233EE2BFF6422D9D7F7BD0C70B7744  notebooks\03_model_training.ipynb
2159345149A94E58DF9D57BE4BF408CE3E2C444573726986DFCA7C7F0DDDA45F  notebooks\04_model_optimization.ipynb
77CFF68016EAEDD407E20681FE2F3AC0D01E840A534A7AAEDDC73566DEBECFB9  notebooks\05_forecasting_engine.ipynb
BFD025C6B68F176285DDF7E209194F3B960599E8F0E841924DD33CE4CF802B81  notebooks\06_recipe_and_ingredient_demand.ipynb
E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855  src\requirements.txt
```
