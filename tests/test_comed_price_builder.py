from datetime import datetime, timezone
from decimal import Decimal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lp_besh.comed_price_builder import (
    FiveMinuteRealTimePrice,
    HourlyRealTimePrice,
    aggregate_realtime_5min_to_hourly,
    fetch_realtime_5min_prices,
    fetch_realtime_5min_prices_for_interval_range,
    fill_internal_missing_realtime_hours,
    merge_realtime_rows,
    parse_realtime_5min_payload,
    read_realtime_hourly_csv,
    write_realtime_hourly_csv,
)


class ComedPriceBuilderTests(unittest.TestCase):
    def test_aggregates_partial_5minute_bucket_instead_of_dropping_hour(self) -> None:
        points = [
            FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 0, tzinfo=timezone.utc), Decimal("2.0")),
            FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 5, tzinfo=timezone.utc), Decimal("4.0")),
            FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 10, tzinfo=timezone.utc), Decimal("6.0")),
        ]

        rows = aggregate_realtime_5min_to_hourly(points)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].interval_start.isoformat(), "2024-01-01T00:00:00")
        self.assertEqual(rows[0].hour_ending, 1)
        self.assertEqual(rows[0].raw_point_count, 3)
        self.assertEqual(rows[0].price_cents_per_kwh, Decimal("4.0"))
        self.assertEqual(rows[0].price_dollars_per_kwh, Decimal("0.04"))
        self.assertEqual(rows[0].price_quality, "observed_partial")

    def test_fills_internal_missing_hour_with_interpolation(self) -> None:
        rows = aggregate_realtime_5min_to_hourly(
            [
                FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 0, tzinfo=timezone.utc), Decimal("2.0")),
                FiveMinuteRealTimePrice(datetime(2024, 1, 1, 8, 0, tzinfo=timezone.utc), Decimal("6.0")),
            ]
        )

        filled = fill_internal_missing_realtime_hours(rows)

        self.assertEqual([row.interval_start.hour for row in filled], [0, 1, 2])
        self.assertEqual(filled[1].raw_point_count, 0)
        self.assertEqual(filled[1].price_quality, "imputed_missing_hour")
        self.assertEqual(filled[1].price_cents_per_kwh, Decimal("4.0"))

    def test_hour_ending_labels_become_interval_starts(self) -> None:
        import lp_besh.comed_price_builder as builder

        cases = {
            "ordinary hour": (datetime(2024, 1, 1, 9), datetime(2024, 1, 1, 8)),
            "midnight ends the previous day": (datetime(2024, 1, 1, 0), datetime(2023, 12, 31, 23)),
            "spring forward skips 02:00": (datetime(2024, 3, 10, 3), datetime(2024, 3, 10, 1)),
            "after spring forward": (datetime(2024, 3, 10, 4), datetime(2024, 3, 10, 3)),
            "before fall back": (datetime(2024, 11, 3, 1), datetime(2024, 11, 3, 0)),
            "after fall back": (datetime(2024, 11, 3, 2), datetime(2024, 11, 3, 1)),
        }
        for name, (label, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(builder.interval_start_from_hour_ending_label(label), expected)

    def test_fill_does_not_invent_the_skipped_spring_hour(self) -> None:
        rows = aggregate_realtime_5min_to_hourly(
            [
                FiveMinuteRealTimePrice(datetime(2024, 3, 10, 7, 0, tzinfo=timezone.utc), Decimal("2")),
                FiveMinuteRealTimePrice(datetime(2024, 3, 10, 8, 0, tzinfo=timezone.utc), Decimal("6")),
            ]
        )

        filled = fill_internal_missing_realtime_hours(rows)

        self.assertEqual([row.interval_start.hour for row in filled], [1, 3])

    def test_repeated_fall_hour_keeps_the_first_occurrence_unblended(self) -> None:
        rows = aggregate_realtime_5min_to_hourly(
            [
                FiveMinuteRealTimePrice(datetime(2024, 11, 3, 6, 0, tzinfo=timezone.utc), Decimal("2")),
                FiveMinuteRealTimePrice(datetime(2024, 11, 3, 7, 0, tzinfo=timezone.utc), Decimal("6")),
            ]
        )

        self.assertEqual([(row.interval_start.hour, row.price_cents_per_kwh) for row in rows], [(1, Decimal("2"))])

    def test_interval_range_requests_exactly_its_own_source_points(self) -> None:
        import lp_besh.comed_price_builder as builder

        with mock.patch.object(builder, "fetch_realtime_5min_prices", return_value=[]) as fetch:
            fetch_realtime_5min_prices_for_interval_range(
                interval_start=datetime(2024, 1, 1, 5), interval_end=datetime(2024, 1, 1, 7)
            )

        fetch.assert_called_once_with(
            source_start_local=datetime(2024, 1, 1, 5),
            source_end_local=datetime(2024, 1, 1, 6, 55),
            verify_ssl=True,
        )

    def test_parses_comed_json_payload(self) -> None:
        payload = [{"millisUTC": "1704096000000", "price": "2.5"}]

        points = parse_realtime_5min_payload(payload)

        self.assertEqual(len(points), 1)
        self.assertEqual(points[0].timestamp_utc.isoformat(), "2024-01-01T08:00:00+00:00")
        self.assertEqual(points[0].price_cents_per_kwh, Decimal("2.5"))

    def test_writes_partial_point_count_to_csv(self) -> None:
        rows = aggregate_realtime_5min_to_hourly(
            [
                FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 0, tzinfo=timezone.utc), Decimal("2.0")),
                FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 5, tzinfo=timezone.utc), Decimal("4.0")),
            ]
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            output = Path(tmpdir) / "realtime.csv"
            write_realtime_hourly_csv(output, rows)
            text = output.read_text(encoding="utf-8")

        self.assertIn("raw_point_count", text)
        self.assertIn(",2,", text)

    def test_read_realtime_hourly_csv_round_trips_write(self) -> None:
        rows = aggregate_realtime_5min_to_hourly(
            [
                FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 0, tzinfo=timezone.utc), Decimal("2.0")),
                FiveMinuteRealTimePrice(datetime(2024, 1, 1, 6, 5, tzinfo=timezone.utc), Decimal("4.0")),
            ]
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            output = Path(tmpdir) / "realtime.csv"
            write_realtime_hourly_csv(output, rows)
            read_back = read_realtime_hourly_csv(output)

        self.assertEqual(len(read_back), 1)
        row = read_back[rows[0].interval_start]
        self.assertEqual(row.interval_start, rows[0].interval_start)
        self.assertEqual(row.price_cents_per_kwh, rows[0].price_cents_per_kwh)
        self.assertEqual(row.raw_point_count, rows[0].raw_point_count)
        self.assertEqual(row.price_quality, rows[0].price_quality)
        self.assertEqual(row.source_bucket_start_local, rows[0].source_bucket_start_local)
        self.assertEqual(row.source_bucket_start_utc, rows[0].source_bucket_start_utc)

    def test_merge_realtime_rows_preserves_existing_and_fills_gap(self) -> None:
        kept = HourlyRealTimePrice(
            interval_start=datetime(2024, 1, 1, 0, 0),
            price_dollars_per_kwh=Decimal("0.01"),
            price_cents_per_kwh=Decimal("1.0"),
            raw_point_count=12,
            source_bucket_start_local=None,
            source_bucket_end_local=None,
            source_bucket_start_utc=None,
            source_bucket_end_utc=None,
            price_quality="observed_full",
            source="comed_5minutefeed",
        )
        stale_duplicate = HourlyRealTimePrice(
            interval_start=datetime(2024, 1, 1, 0, 0),
            price_dollars_per_kwh=Decimal("0.99"),
            price_cents_per_kwh=Decimal("99.0"),
            raw_point_count=12,
            source_bucket_start_local=None,
            source_bucket_end_local=None,
            source_bucket_start_utc=None,
            source_bucket_end_utc=None,
            price_quality="observed_full",
            source="comed_5minutefeed",
        )
        new_hour = HourlyRealTimePrice(
            interval_start=datetime(2024, 1, 1, 1, 0),
            price_dollars_per_kwh=Decimal("0.02"),
            price_cents_per_kwh=Decimal("2.0"),
            raw_point_count=12,
            source_bucket_start_local=None,
            source_bucket_end_local=None,
            source_bucket_start_utc=None,
            source_bucket_end_utc=None,
            price_quality="observed_full",
            source="comed_5minutefeed",
        )

        merged = merge_realtime_rows({kept.interval_start: kept}, [stale_duplicate, new_hour])

        self.assertEqual([row.interval_start for row in merged], [kept.interval_start, new_hour.interval_start])
        self.assertEqual(merged[0].price_cents_per_kwh, Decimal("1.0"))
        self.assertEqual(merged[1].price_cents_per_kwh, Decimal("2.0"))

    def test_empty_api_body_is_treated_as_no_points(self) -> None:
        class EmptyResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return b""

        def fake_urlopen(url, timeout, context):
            return EmptyResponse()

        import lp_besh.comed_price_builder as builder

        original_urlopen = builder.urlopen
        builder.urlopen = fake_urlopen
        try:
            points = fetch_realtime_5min_prices(
                source_start_local=datetime(2024, 1, 1, 0, 0),
                source_end_local=datetime(2024, 1, 1, 0, 55),
            )
        finally:
            builder.urlopen = original_urlopen

        self.assertEqual(points, [])


if __name__ == "__main__":
    unittest.main()
