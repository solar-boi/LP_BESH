# LP BESH Hourly Pricing Skeleton

This project is a first-pass skeleton for calculating what a customer's hourly interval usage would have cost under ComEd hourly pricing.

The core workflow is:

1. Load customer hourly interval usage.
2. Load ComEd hourly price data.
3. Normalize both files to the same local hourly timestamp.
4. Join usage to price by hour.
5. Calculate hourly cost, total kWh, total cost, and effective price paid per kWh.

## Customer Usage Files

The dashboard, service and command line all accept the same two ComEd layouts, both in half-hourly kW. The format is detected from the file's contents, not its name.

| Format | Layout | Made-up sample |
|---|---|---|
| AI | "INTERVAL USAGE DATA" export: one row per meter per day, `KW_INTERVAL_1` to `KW_INTERVAL_50` | `examples/customer_ai_sample.csv` |
| DEMAND | One row per half hour: `Type,Meter,Date,Start Time,Demand,Demand Unit,...` | `examples/customer_demand_sample.csv` |

You can upload several files together:

- **AI with DEMAND:** the AI file is used and the DEMAND files are left out, with a notice naming them. Both can hold the same usage, so adding them would count it twice.
- **Several files of one format:** different meters are added together. Identical repeated readings count once, and conflicting ones stop with an error.
- **Any other file:** nothing is calculated until it's removed.
- **Blank readings:** they add no usage, and a notice says how many hours were incomplete. A meter with no readings at all is named.
- **DEMAND `-101` channels:** they aren't treated as usage. A notice appears if one has non-zero readings.

Half-hourly kW becomes hourly kWh by adding half of each reading. Costs are shown in total and per meter.

On clock-change days AI files list every half hour: the spring 1:30 reading sits under 2:30, and the 25-hour autumn day runs in order through intervals 49 and 50. In the files seen so far, that autumn day's 4:30 AM reading is a copy of 5:30 AM. DEMAND files omit up to an hour on those days. Both autumn 1 AM hours use the single stored 1 AM price.

**Never commit real customer files.** This repo is public. `examples/CUSTOMER_SAMPLE_*` is ignored by git.

## ComEd Price Files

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
  --load examples/customer_ai_sample.csv \
  --prices comed_day_ahead_hourly_pricing.csv \
  --output out/hourly_costs.csv \
  --summary-output out/summary.json
```

`--load` takes one or more files. The JSON summary lists the files used and rejected, the total, and each meter.

ComEd price files with `date` + `hour_ending` are normalized to interval start before joining: HE 1 maps to `00:00`, HE 24 maps to `23:00`.

ComEd publishes both hourly feeds by "Time (Hour Ending)": its 9:00 price covers 8:00-9:00. The build and update scripts convert those labels, so `interval_start` in the root price CSVs is the true start of the hour. In the day-ahead file, `source_timestamp_text` keeps ComEd's original label.

If installed locally:

```bash
pip install -e .
lp-besh calculate --load customer.csv --prices prices.csv --output hourly_costs.csv
```

## Pricing Service

`src/lp_besh/api.py` is a small HTTP service that prices customer usage files against the stored ComEd prices. It has no login, so keep it on localhost.

```bash
pip install -e ".[api]"
uvicorn lp_besh.api:app --port 8000
```

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness check |
| `GET /v1/prices` | First hour, last hour and row count for each price source |
| `POST /v1/calculate` | Cost of one or more usage files against one price source |

```bash
curl -F load_files=@examples/customer_ai_sample.csv \
  -F price_source=day_ahead \
  http://localhost:8000/v1/calculate
```

`POST /v1/calculate` form fields:

- `load_files` (required): AI or DEMAND files, up to 50 MB together. Repeat the field for each file.
- `price_source` (required): `day_ahead` or `realtime`.
- `allow_missing_prices`: `false` by default, so usage hours without a price fail the request.
- `include_hourly`: `true` by default; `false` leaves out the hourly rows.

The response has `usage` (files used, files rejected and notices), `summary`, `meters`, `missing_hours` and `hourly_rows`. Decimal values are returned as strings. Rejected files return 422 with `detail.message`, plus `detail.missing_hours` when prices are missing. Invalid form fields return FastAPI's standard 422 error list. Oversized files return 413.

Prices are read once at startup from the folder in `LP_BESH_PRICE_DIR` (default: the current directory). The service won't start if either price CSV is missing or invalid. Restart it after refreshing prices.

To run it in a container, with prices copied in at build time:

```bash
docker build -t lp-besh .
docker run --rm -p 127.0.0.1:8000:8000 lp-besh
```

The dashboard doesn't use the service. It does its own floating-point math and skips hours with missing prices, so its totals can differ.

## Streamlit Dashboard

The Streamlit page asks for one or more customer usage files and compares estimated cost under the generated day-ahead and real-time ComEd price files:

```bash
streamlit run streamlit_app.py --server.fileWatcherType none
```

It uses `comed_day_ahead_hourly_pricing.csv` and `comed_realtime_hourly_pricing.csv` from the project root. The dashboard shows total cost, cost by meter, effective $/kWh, matched-price coverage, monthly cost, average hourly price shape, daily cost, and on-peak/off-peak pricing.

## Data Needed Next

To finish the adapters, the important details are:

- What the DEMAND `-101` channels measure. They're all zero in the files seen so far.
- Price files hold one row per local hour, so on fall-back days only one of the two 01:00 prices is kept, and the real-time price for 00:00 is estimated because ComEd's 5-minute feed omits it.
- ComEd hourly pricing columns and a few sample rows.
- ComEd price unit: dollars/kWh, cents/kWh, or dollars/MWh.
- Whether the desired result is energy-only hourly price or should include additional ComEd hourly-pricing charges later.
