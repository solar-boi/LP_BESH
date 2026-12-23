"""Load the ComEd hourly price CSVs the pricing service calculates against."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path

from lp_besh.models import HourlyPrice
from lp_besh.parsers import read_price_csv_auto_path


class PriceSource(str, Enum):
    """ComEd price feeds available to the service."""

    DAY_AHEAD = "day_ahead"
    REALTIME = "realtime"


PRICE_FILENAMES = {
    PriceSource.DAY_AHEAD: "comed_day_ahead_hourly_pricing.csv",
    PriceSource.REALTIME: "comed_realtime_hourly_pricing.csv",
}


class PriceStoreError(RuntimeError):
    """Raised when stored price data is missing or cannot be trusted."""


@dataclass(frozen=True)
class PriceSeries:
    """All stored hourly prices for one source."""

    rows: list[HourlyPrice]
    first_interval: datetime
    last_interval: datetime

    def coverage(self) -> dict[str, object]:
        return {
            "first_interval": self.first_interval.isoformat(),
            "last_interval": self.last_interval.isoformat(),
            "hours": len(self.rows),
        }


def load_price_store(price_dir: Path) -> Mapping[PriceSource, PriceSeries]:
    """Load and validate every price source found in `price_dir`."""

    return {
        source: _load_series(price_dir / filename) for source, filename in PRICE_FILENAMES.items()
    }


def _load_series(path: Path) -> PriceSeries:
    try:
        rows = read_price_csv_auto_path(path)
    except (OSError, ValueError) as exc:
        raise PriceStoreError(f"Could not load prices from {path}: {exc}") from exc

    if not rows:
        raise PriceStoreError(f"{path} does not contain any price rows")

    intervals = {row.interval_start for row in rows}
    if len(intervals) != len(rows):
        raise PriceStoreError(f"{path} contains duplicate price hours")

    return PriceSeries(rows=rows, first_interval=min(intervals), last_interval=max(intervals))
