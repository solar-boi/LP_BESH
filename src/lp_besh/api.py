"""Optional FastAPI service for hourly-pricing calculations."""

from __future__ import annotations

import csv
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import StringIO
from pathlib import Path

from lp_besh.calculator import (
    CalculationError,
    MissingPriceDataError,
    calculate_hourly_costs,
)
from lp_besh.parsers import (
    BlankKwhPolicy,
    CsvDataError,
    DailyWideLoadCsvSchema,
    read_load_csv_auto,
)
from lp_besh.price_store import PriceSource, load_price_store

try:
    from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
except ImportError as exc:  # pragma: no cover - import guard for optional dependency
    raise RuntimeError(
        "FastAPI is optional. Install API dependencies with: pip install -e '.[api]'"
    ) from exc


PRICE_DIR_ENV = "LP_BESH_PRICE_DIR"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Load prices once; a missing or invalid price file stops startup."""

    app.state.prices = load_price_store(Path(os.environ.get(PRICE_DIR_ENV, ".")))
    yield


app = FastAPI(title="LP BESH Hourly Pricing", version="1", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/prices")
def prices(request: Request) -> dict[str, dict[str, object]]:
    """Return the hours covered by each stored price source."""

    return {source.value: series.coverage() for source, series in request.app.state.prices.items()}


# A plain `def` runs in FastAPI's threadpool, so a calculation doesn't block other requests.
@app.post("/v1/calculate")
def calculate(
    request: Request,
    load_file: UploadFile = File(...),
    price_source: PriceSource = Form(...),
    blank_kwh_policy: BlankKwhPolicy = Form(default=BlankKwhPolicy.SKIP),
    allow_missing_prices: bool = Form(default=False),
    include_hourly: bool = Form(default=True),
) -> dict[str, object]:
    """Price one customer usage CSV against a stored ComEd price source."""

    content = load_file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"message": f"load_file is larger than {MAX_UPLOAD_BYTES} bytes"},
        )

    try:
        load_rows = read_load_csv_auto(
            StringIO(content.decode("utf-8-sig"), newline=""),
            daily_wide_schema=DailyWideLoadCsvSchema(blank_kwh_policy=blank_kwh_policy),
        )
        if not load_rows:
            raise CsvDataError("load_file does not contain any hourly kWh rows")
        result = calculate_hourly_costs(
            load_rows,
            request.app.state.prices[price_source].rows,
            allow_missing_prices=allow_missing_prices,
        )
    except MissingPriceDataError as exc:
        detail = {
            "message": str(exc),
            "missing_hours": [hour.isoformat() for hour in exc.missing_hours],
        }
        raise HTTPException(status_code=422, detail=detail) from exc
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=422, detail={"message": "load_file must be UTF-8 text"}
        ) from exc
    except (CsvDataError, CalculationError, csv.Error) as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)}) from exc

    body: dict[str, object] = {
        "price_source": price_source.value,
        "summary": result.summary.to_dict(),
        "missing_hours": [hour.isoformat() for hour in result.missing_hours],
    }
    if include_hourly:
        body["hourly_rows"] = [row.to_dict() for row in result.hourly_rows]
    return body
