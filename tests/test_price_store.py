from datetime import datetime
from pathlib import Path

import pytest

from lp_besh.price_store import PriceSource, PriceStoreError, load_price_store

ROOT = Path(__file__).resolve().parents[1]
HEADER = "interval_start,price\n"


def write_prices(folder: Path, *, day_ahead: str, realtime: str) -> None:
    (folder / "comed_day_ahead_hourly_pricing.csv").write_text(HEADER + day_ahead)
    (folder / "comed_realtime_hourly_pricing.csv").write_text(HEADER + realtime)


def test_root_price_files_load_through_the_strict_parser() -> None:
    store = load_price_store(ROOT)

    for source in PriceSource:
        assert store[source].first_interval.replace(tzinfo=None) == datetime(2022, 7, 2, 23)
        assert len(store[source].rows) > 36_000


def test_reports_coverage_even_when_rows_are_unsorted(tmp_path: Path) -> None:
    write_prices(
        tmp_path,
        day_ahead="2024-01-01 01:00,0.02\n2024-01-01 00:00,0.01\n",
        realtime="2024-01-01 00:00,0.03\n",
    )

    coverage = load_price_store(tmp_path)[PriceSource.DAY_AHEAD].coverage()

    assert coverage == {
        "first_interval": "2024-01-01T00:00:00-06:00",
        "last_interval": "2024-01-01T01:00:00-06:00",
        "hours": 2,
    }


def test_missing_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PriceStoreError, match="comed_day_ahead_hourly_pricing.csv"):
        load_price_store(tmp_path)


@pytest.mark.parametrize(
    "bad_rows",
    [
        "",
        "2024-01-01 00:01,0.01\n",
        "2024-01-01 00:00,0.01\n2024-01-01 00:00,0.02\n",
    ],
    ids=["empty", "off-hour", "duplicate"],
)
def test_invalid_file_is_rejected(tmp_path: Path, bad_rows: str) -> None:
    write_prices(tmp_path, day_ahead="2024-01-01 00:00,0.01\n", realtime=bad_rows)

    with pytest.raises(PriceStoreError, match="comed_realtime_hourly_pricing.csv"):
        load_price_store(tmp_path)
