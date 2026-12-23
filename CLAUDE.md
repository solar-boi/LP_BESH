# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

LP BESH calculates what a customer's interval usage would have cost under ComEd hourly
pricing. It joins customer load CSVs to ComEd hourly price CSVs by local hour and produces hourly
cost rows plus summary metrics (total kWh, total cost, effective $/kWh). Interfaces: a CLI
(console script `lp-besh`, `lp_besh.cli:main`), an optional FastAPI pricing service
(`lp_besh.api`), and a Streamlit comparison dashboard.

## Commands

```bash
# setup (Python 3.11+, src layout)
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"          # pandas/streamlit/altair/pytest; ".[api]" adds FastAPI/uvicorn

# tests
python -m pytest -q
python -m pytest tests/test_parsers.py -q

# CLI (works uninstalled via PYTHONPATH=src)
PYTHONPATH=src python3 -m lp_besh.cli calculate \
  --load examples/customer_ai_sample.csv \
  --prices comed_day_ahead_hourly_pricing.csv \
  --output out/hourly_costs.csv --summary-output out/summary.json

# dashboard / API
streamlit run streamlit_app.py --server.fileWatcherType none
uvicorn lp_besh.api:app --reload          # needs ".[api]"

# catch up both root price CSVs to today (fills in any missing days since the last run)
PYTHONPATH=src python3 scripts/update_comed_prices.py

# build a root ComEd price CSV from scratch / rebuild a specific range (lower-level, one feed at a time)
PYTHONPATH=src python3 scripts/build_comed_realtime_prices.py --start 2022-07-03T00:00 --end 2026-07-04T00:00
PYTHONPATH=src python3 scripts/build_comed_day_ahead_prices.py --start 2022-07-03 --end 2026-07-04
```

## Architecture

```
src/lp_besh/
  models.py               frozen dataclasses: HourlyLoad, HourlyPrice, JoinedUsageCost, CalculationSummary
  customer_usage.py       detects, checks and combines uploaded AI/DEMAND usage files (half-hour kW -> hourly kWh)
  parsers.py              ComEd price CSV reading/format detection, shared date/decimal parsing
  calculator.py           strict hourly join + cost math (calculate_hourly_costs)
  cli.py                  argparse entrypoint ("calculate" subcommand)
  price_store.py          loads/validates the stored day-ahead + real-time price CSVs for the API
  api.py                  optional FastAPI pricing service (import-guarded)
  comed_price_builder.py  ComEd real-time 5-min fetch -> hourly aggregation/interpolation
  dashboard_analysis.py   pandas scenario analysis for the dashboard (ScenarioResult)
  streamlit_app.py        dashboard UI
scripts/                  build/catch-up the two root price CSVs (real-time + day-ahead feeds)
  update_comed_prices.py  catch up both root CSVs to today in one command (fills missing days)
streamlit_app.py          root shim: inserts src/ into sys.path and calls lp_besh.streamlit_app.main
```

**Core stays stdlib-only.** `models`, `customer_usage`, `parsers`, `calculator`, `price_store`, `cli` have zero third-party
dependencies and all money math uses `Decimal` (never float). pandas/streamlit/altair belong only
in `dashboard_analysis`/`streamlit_app` (via the `app`/`dev` extras); FastAPI only in `api.py`
behind its import guard. Don't add pandas to the core calculation path.

## Conventions and invariants

- **Join key is local hour-beginning.** Hour-ending sources (ComEd `date` + `hour_ending`
  price files) are normalized so HE 1 -> `00:00` and HE 24 -> `23:00` — the same
  convention used for PJM 5CP lookups. Don't invent a second timestamp convention.
- **ComEd's hourly feeds are labelled by hour ending** (label 09:00 = 08:00-09:00), so convert with
  `interval_start_from_hour_ending_label`, never by using the label as `interval_start`. It subtracts
  in UTC to handle clock changes. A feed day runs 23:00-22:00, so a date's 23:00 row comes from the
  next feed day. Real-time 5-minute points stamped 08:00-08:55 make up the 08:00 row.
- **The join is intentionally strict.** Duplicate hourly timestamps raise
  `DuplicateTimestampError`; usage hours without prices raise `MissingPriceDataError`.
  `allow_missing_prices` is explicit opt-in. Preserve this — silent gaps bias effective $/kWh.
- **Prices normalize to dollars/kWh internally.** Input units: `dollars_per_kwh` (default),
  `cents_per_kwh`, `dollars_per_mwh` (`PriceUnit`). Convert at parse time only.
- **Customer files are AI or DEMAND only**, detected by contents, and `read_customer_usage` is the one
  entry point for the API, CLI and dashboard. If any AI file is present, DEMAND files are rejected
  (they hold the same usage). Unknown files stop everything. Repeated identical readings count once;
  conflicts raise `CsvDataError`. `-101` DEMAND channels are not usage. Blanks add nothing and are reported.
- **Clock changes in AI files:** in spring, slots 4-5 are blank and the 1:30 reading sits in slot 6; in
  autumn, 50 slots run in order of occurrence. Both autumn 1 AM hours are summed into one hourly row.
- **Price CSV formats:** `timestamp` and `date_hour_ending`, also auto-detected.
- **Real-time hourly prices are averages of ComEd 5-minute API points**
  (`https://hourlypricing.comed.com/api`, America/Chicago). `price_quality` is `observed_full`
  (12 points) or `observed_partial`; fully missing hours are linearly interpolated only when
  bounded by observed rows — leading/trailing gaps stay absent (`--no-fill-missing` to disable).
- **Dashboard reads the two root CSVs** (`comed_day_ahead_hourly_pricing.csv`,
  `comed_realtime_hourly_pricing.csv`) and compares scenarios. Dashboard math lives in `dashboard_analysis.py`,
  not in the Streamlit UI file.

- **The API owns its price data.** Callers upload usage only and name a `price_source`. Prices load
  once at startup from `LP_BESH_PRICE_DIR` (default: current directory), so restart after a
  refresh. It uses the strict `Decimal` core, not `dashboard_analysis`. It has no auth: localhost only.

## Data notes

- `examples/` holds one made-up sample per supported layout — keep them in sync with parser changes.
- **The repo is public: never commit real customer files.** `examples/CUSTOMER_SAMPLE_*` is ignored.
- Open data-contract questions (what `-101` channels measure, DST fall-back prices, whether results should include additional ComEd charges) are tracked in README "Data Needed
  Next" — resolve there before hardcoding assumptions.
