import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import update_comed_prices as updater

from lp_besh.comed_price_builder import (
    FiveMinuteRealTimePrice,
    aggregate_realtime_5min_to_hourly,
    read_realtime_hourly_csv,
    write_realtime_hourly_csv,
)

LAST_HOUR = datetime(2024, 1, 1, 22)
# ComEd source points for a 22:00 row are stamped 22:00-22:55 local (UTC-6).
SOURCE_START = datetime(2024, 1, 2, 4, tzinfo=timezone.utc)


def points(count: int, cents: str, *, hour_offset: int = 0) -> list[FiveMinuteRealTimePrice]:
    start = SOURCE_START + timedelta(hours=hour_offset)
    return [
        FiveMinuteRealTimePrice(start + timedelta(minutes=5 * i), Decimal(cents))
        for i in range(count)
    ]


def run_update(path: Path, monkeypatch: pytest.MonkeyPatch, *, existing, fetched):
    """Seed the CSV, run an update against a fake feed, return (rows, requested start)."""

    write_realtime_hourly_csv(path, aggregate_realtime_5min_to_hourly(existing))
    requested = []

    def fake_fetch(*, interval_start, interval_end, verify_ssl):
        requested.append(interval_start)
        return fetched

    monkeypatch.setattr(updater, "fetch_realtime_5min_prices_for_interval_range", fake_fetch)
    updater.update_realtime(path, date(2024, 1, 1), insecure=False, dry_run=False)
    return read_realtime_hourly_csv(path), requested[0]


def test_incomplete_last_hour_is_replaced_by_fuller_data(tmp_path, monkeypatch) -> None:
    rows, start = run_update(
        tmp_path / "rt.csv",
        monkeypatch,
        existing=points(8, "5"),
        fetched=points(12, "7") + points(12, "9", hour_offset=1),
    )

    assert start == LAST_HOUR
    assert rows[LAST_HOUR].raw_point_count == 12
    assert rows[LAST_HOUR].price_quality == "observed_full"
    assert rows[LAST_HOUR].price_cents_per_kwh == Decimal("7")
    assert rows[LAST_HOUR + timedelta(hours=1)].price_cents_per_kwh == Decimal("9")


@pytest.mark.parametrize("fetched_count", [0, 5, 8])
def test_incomplete_last_hour_is_kept_when_feed_has_no_more_points(
    tmp_path, monkeypatch, fetched_count
) -> None:
    rows, _ = run_update(
        tmp_path / "rt.csv", monkeypatch, existing=points(8, "5"), fetched=points(fetched_count, "7")
    )

    assert rows[LAST_HOUR].raw_point_count == 8
    assert rows[LAST_HOUR].price_cents_per_kwh == Decimal("5")


def test_complete_last_hour_is_not_fetched_again(tmp_path, monkeypatch) -> None:
    rows, start = run_update(
        tmp_path / "rt.csv", monkeypatch, existing=points(12, "5"), fetched=points(12, "9", hour_offset=1)
    )

    assert start == LAST_HOUR + timedelta(hours=1)
    assert rows[LAST_HOUR].price_cents_per_kwh == Decimal("5")


def test_earlier_incomplete_hours_are_left_alone(tmp_path, monkeypatch) -> None:
    rows, _ = run_update(
        tmp_path / "rt.csv",
        monkeypatch,
        existing=points(6, "3", hour_offset=-1) + points(8, "5"),
        fetched=points(12, "8", hour_offset=-1) + points(12, "7"),
    )

    earlier = rows[LAST_HOUR - timedelta(hours=1)]
    assert (earlier.raw_point_count, earlier.price_cents_per_kwh) == (6, Decimal("3"))


@pytest.mark.parametrize(
    ("last_hour", "expected_feed_dates"),
    [(22, [date(2024, 1, 2)]), (23, [])],
    ids=["last hour still missing", "day complete"],
)
def test_day_ahead_fetches_the_next_feed_day_for_the_final_hour(
    tmp_path, monkeypatch, last_hour, expected_feed_dates
) -> None:
    day_ahead = updater.day_ahead
    path = tmp_path / "da.csv"
    existing = day_ahead.DayAheadPrice(
        datetime(2024, 1, 1, last_hour) + timedelta(hours=1), Decimal("1")
    )
    day_ahead.write_rows(path, {existing.interval_start: day_ahead.row_for_price(existing)})
    requested = []

    def fake_feed(day, *, ssl_context=None):
        requested.append(day)
        midnight = datetime(day.year, day.month, day.day)
        return [day_ahead.DayAheadPrice(midnight + timedelta(hours=h), Decimal("7")) for h in range(24)]

    monkeypatch.setattr(day_ahead, "fetch_day_ahead_prices", fake_feed)
    updater.update_day_ahead(path, date(2024, 1, 1), insecure=False, dry_run=False)

    assert requested == expected_feed_dates
    assert max(day_ahead.read_existing_rows(path)) == datetime(2024, 1, 1, 23)
