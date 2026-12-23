from decimal import Decimal
from io import StringIO
import unittest

from lp_besh.models import PriceUnit
from lp_besh.parsers import (
    CsvDataError,
    PriceCsvSchema,
    read_price_csv_auto,
    read_price_csv,
)


class CsvParserTests(unittest.TestCase):
    def test_normalizes_cents_per_kwh_prices(self) -> None:
        csv_text = "interval_start,price\n2024-01-01 00:00,5.2\n"

        rows = read_price_csv(
            StringIO(csv_text),
            PriceCsvSchema(price_unit=PriceUnit.CENTS_PER_KWH),
        )

        self.assertEqual(rows[0].price_per_kwh, Decimal("0.052"))

    def test_normalizes_dollars_per_mwh_prices(self) -> None:
        csv_text = "interval_start,price\n2024-01-01 00:00,52\n"

        rows = read_price_csv(
            StringIO(csv_text),
            PriceCsvSchema(price_unit=PriceUnit.DOLLARS_PER_MWH),
        )

        self.assertEqual(rows[0].price_per_kwh, Decimal("0.052"))

    def test_auto_detects_date_hour_ending_price_csv(self) -> None:
        csv_text = "date,hour_ending,price\n2024-01-01,1,0.052\n2024-01-01,24,0.061\n"

        rows = read_price_csv_auto(StringIO(csv_text))

        self.assertEqual(rows[0].interval_start.isoformat(), "2024-01-01T00:00:00-06:00")
        self.assertEqual(rows[1].interval_start.isoformat(), "2024-01-01T23:00:00-06:00")

    def test_price_auto_detection_prefers_interval_start_when_available(self) -> None:
        csv_text = (
            "interval_start,date,hour_ending,price\n"
            "2024-01-01 00:00,2024-01-01,1,0.052\n"
        )

        rows = read_price_csv_auto(StringIO(csv_text))

        self.assertEqual(rows[0].interval_start.isoformat(), "2024-01-01T00:00:00-06:00")

    def test_timestamp_price_csv_can_shift_hour_ending_to_interval_start(self) -> None:
        csv_text = "interval_start,price\n2024-01-01 01:00,0.052\n"

        rows = read_price_csv(
            StringIO(csv_text),
            PriceCsvSchema(time_convention="hour_ending"),
        )

        self.assertEqual(rows[0].interval_start.isoformat(), "2024-01-01T00:00:00-06:00")

    def test_row_with_missing_cells_is_a_csv_data_error(self) -> None:
        with self.assertRaises(CsvDataError):
            read_price_csv(StringIO("interval_start,price\n2024-01-01 00:00\n"))

    def test_non_finite_numbers_are_csv_data_errors(self) -> None:
        for value in ("NaN", "Infinity"):
            with self.subTest(value=value), self.assertRaises(CsvDataError):
                read_price_csv(StringIO(f"interval_start,price\n2024-01-01 00:00,{value}\n"))


if __name__ == "__main__":
    unittest.main()
