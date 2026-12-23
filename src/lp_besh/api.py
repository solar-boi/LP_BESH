"""Optional FastAPI service for hourly-pricing calculations."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from lp_besh.calculator import (
    CalculationError,
    MissingPriceDataError,
    calculate_hourly_costs,
    summarize_meters,
)
from lp_besh.customer_usage import read_customer_usage
from lp_besh.parsers import CsvDataError
from lp_besh.price_store import PriceSource, load_price_store

try:
    from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
except ImportError as exc:  # pragma: no cover - import guard for optional dependency
    raise RuntimeError(
        "FastAPI is optional. Install API dependencies with: pip install -e '.[api]'"
    ) from exc


PRICE_DIR_ENV = "LP_BESH_PRICE_DIR"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # all files in one request together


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
    price_source: PriceSource = Form(...),
    load_files: list[UploadFile] = File(default=[]),
    allow_missing_prices: bool = Form(default=False),
    include_hourly: bool = Form(default=True),
) -> dict[str, object]:
    """Price a customer's uploaded usage files against a stored ComEd price source."""

    uploads: list[tuple[str, bytes]] = []
    remaining = MAX_UPLOAD_BYTES
    for number, upload in enumerate(load_files, start=1):
        content = upload.file.read(remaining + 1)
        remaining -= len(content)
        if remaining < 0:
            raise HTTPException(
                status_code=413,
                detail={"message": f"load_files are larger than {MAX_UPLOAD_BYTES} bytes together"},
            )
        uploads.append((upload.filename or f"file {number}", content))

    price_rows = request.app.state.prices[price_source].rows
    try:
        usage = read_customer_usage(uploads)
        result = calculate_hourly_costs(
            usage.combined, price_rows, allow_missing_prices=allow_missing_prices
        )
        meters = summarize_meters(
            usage.meters, price_rows, allow_missing_prices=allow_missing_prices
        )
    except MissingPriceDataError as exc:
        detail = {
            "message": str(exc),
            "missing_hours": [hour.isoformat() for hour in exc.missing_hours],
        }
        raise HTTPException(status_code=422, detail=detail) from exc
    except (CsvDataError, CalculationError) as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc)}) from exc

    body: dict[str, object] = {
        "price_source": price_source.value,
        "usage": usage.describe(),
        "summary": result.summary.to_dict(),
        "meters": meters,
        "missing_hours": [hour.isoformat() for hour in result.missing_hours],
    }
    if include_hourly:
        body["hourly_rows"] = [row.to_dict() for row in result.hourly_rows]
    return body
