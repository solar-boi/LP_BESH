# LP BESH Hourly Pricing Skeleton

This project is a first-pass skeleton for calculating what a customer's hourly interval usage would have cost under ComEd hourly pricing.

The core workflow is:

1. Load customer hourly interval usage.
2. Load ComEd hourly price data.
3. Normalize both files to the same local hourly timestamp.
4. Join usage to price by hour.
5. Calculate hourly cost, total kWh, total cost, and effective price paid per kWh.

The load CSV parser now supports two layouts. The CLI defaults to `--load-format auto`.

Long customer usage CSV:

```csv
interval_start,kwh
2024-01-01 00:00,10.5
```

Daily-wide customer usage CSV:

```csv
date,0:00,1:00,2:00,...,23:00
2024-01-01,10.5,8.25,9.0,...,11.2
```

ComEd price CSV:

```csv
interval_start,price
2024-01-01 00:00,0.052
```

ComEd date/hour-ending price CSV:

```csv
date,hour_ending,price
2024-01-01,1,0.052
```

By default, `price` is interpreted as dollars per kWh. The CLI also supports `cents_per_kwh` and `dollars_per_mwh`.

## Run A Calculation

```bash
PYTHONPATH=src python3 -m lp_besh.cli calculate \
  --load examples/customer_interval_sample.csv \
  --prices examples/comed_hourly_price_sample.csv \
  --output out/hourly_costs.csv \
  --summary-output out/summary.json
```

For the daily-wide customer format, use the same command and leave `--load-format` unset, or pass `--load-format daily_wide`.

Daily-wide files can contain blank hourly cells. By default, blanks are skipped with `--blank-kwh-policy skip`; use `error` to fail on blanks or `zero` only when blanks truly mean zero measured usage.

The customer files from ComEdLP are hour-ending source data normalized to an interval-start join key. This follows the same convention used for PJM 5CP lookups: HE 1 maps to `00:00`, HE 24 maps to `23:00`. ComEd price files with `date` + `hour_ending` are normalized the same way before joining.

ComEd publishes both hourly feeds by "Time (Hour Ending)": its 9:00 price covers 8:00-9:00. The build and update scripts convert those labels, so `interval_start` in the root price CSVs is the true start of the hour. In the day-ahead file, `source_timestamp_text` keeps ComEd's original label.

If installed locally:

```bash
pip install -e .
lp-besh calculate --load customer.csv --prices prices.csv --output hourly_costs.csv
```

## Pricing Service

`src/lp_besh/api.py` is a small HTTP service that prices a customer usage CSV against the stored ComEd prices. It has no login, so keep it on localhost.

```bash
pip install -e ".[api]"
uvicorn lp_besh.api:app --port 8000
```

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness check |
| `GET /v1/prices` | First hour, last hour and row count for each price source |
| `POST /v1/calculate` | Cost of one usage CSV against one price source |

```bash
curl -F load_file=@examples/customer_daily_wide_sample.csv \
  -F price_source=day_ahead \
  http://localhost:8000/v1/calculate
```

`POST /v1/calculate` form fields:

- `load_file` (required): long or daily-wide usage CSV, up to 10 MB.
- `price_source` (required): `day_ahead` or `realtime`.
- `blank_kwh_policy`: `skip` (default), `error` or `zero`.
- `allow_missing_prices`: `false` by default, so usage hours without a price fail the request.
- `include_hourly`: `true` by default; `false` leaves out the hourly rows.

Decimal values are returned as strings. Rejected files return 422 with `detail.message`, plus `detail.missing_hours` when prices are missing. Invalid form fields return FastAPI's standard 422 error list. Oversized files return 413.

Prices are read once at startup from the folder in `LP_BESH_PRICE_DIR` (default: the current directory). The service won't start if either price CSV is missing or invalid. Restart it after refreshing prices.

To run it in a container, with prices copied in at build time:

```bash
docker build -t lp-besh .
docker run --rm -p 127.0.0.1:8000:8000 lp-besh
```

The dashboard doesn't use the service. It does its own floating-point math and skips hours with missing prices, so its totals can differ.

## Streamlit Dashboard

The Streamlit page lets you upload one or more customer interval files and compare estimated cost under the generated day-ahead and real-time ComEd price files:

```bash
streamlit run streamlit_app.py --server.fileWatcherType none
```

It uses `comed_day_ahead_hourly_pricing.csv` and `comed_realtime_hourly_pricing.csv` from the project root. When multiple files are uploaded, customer kWh is summed by hourly timestamp before pricing. The dashboard shows total cost, effective $/kWh, matched-price coverage, monthly cost, average hourly price shape, daily cost, and on-peak/off-peak pricing.

## Data Needed Next

To finish the adapters, the important details are:

- Customer interval file columns and a few sample rows.
- Customer timestamp timezone and how repeated fall-back DST hours are represented. For now, duplicate usage hours are rejected. Price files hold one row per local hour, so on fall-back days only one of the two 01:00 prices is kept, and the real-time price for 00:00 is estimated because ComEd's 5-minute feed omits it.
- Whether blank hourly cells mean skipped DST hours, missing meter data, or true zero usage.
- ComEd hourly pricing columns and a few sample rows.
- ComEd price unit: dollars/kWh, cents/kWh, or dollars/MWh.
- Whether the desired result is energy-only hourly price or should include additional ComEd hourly-pricing charges later.
