from datetime import datetime
import unittest

import pandas as pd

from lp_besh.customer_usage import read_customer_usage
from lp_besh.dashboard_analysis import (
    DashboardDataError,
    calculate_scenario,
    classify_on_peak,
    combine_missing_pairs,
    load_price_dataframe,
    load_rows_to_dataframe,
    meter_cost_frame,
)
from usage_files import demand_file, demand_row


class DashboardAnalysisTests(unittest.TestCase):
    def test_on_peak_uses_weekday_he_7_to_23_and_holidays_off_peak(self) -> None:
        timestamps = pd.Series(
            [
                datetime(2024, 1, 2, 5),  # HE 6
                datetime(2024, 1, 2, 6),  # HE 7
                datetime(2024, 1, 2, 22),  # HE 23
                datetime(2024, 1, 2, 23),  # HE 24
                datetime(2024, 1, 1, 12),  # New Years Day
                datetime(2024, 1, 6, 12),  # Saturday
            ]
        )

        self.assertEqual(
            classify_on_peak(timestamps).tolist(),
            [False, True, True, False, False, False],
        )

    def test_calculate_scenario_skips_and_reports_missing_prices(self) -> None:
        load_df = pd.DataFrame(
            {
                "interval_start": pd.to_datetime(["2024-01-02 06:00", "2024-01-02 07:00"]),
                "kwh": [10.0, 20.0],
            }
        )
        price_df = pd.DataFrame(
            {
                "interval_start": pd.to_datetime(["2024-01-02 06:00"]),
                "price": [0.05],
                "price_cents_per_kwh": [5.0],
            }
        )

        result = calculate_scenario(label="Day-ahead", load_df=load_df, price_df=price_df)

        self.assertEqual(result.summary["matched_hours"], 1)
        self.assertEqual(result.summary["missing_price_hours"], 1)
        self.assertEqual(result.summary["coverage_pct"], 50.0)
        self.assertEqual(result.summary["on_peak_matched_hours"], 1)
        self.assertEqual(result.summary["off_peak_matched_hours"], 0)
        self.assertEqual(result.summary["total_cost"], 0.5)
        self.assertEqual(len(result.missing_pairs), 1)
        self.assertEqual(result.missing_pairs.iloc[0]["interval_start"], pd.Timestamp("2024-01-02 07:00"))

        missing = combine_missing_pairs([result])
        self.assertEqual(missing.iloc[0]["scenario"], "Day-ahead")
        self.assertEqual(missing.iloc[0]["period"], "On-peak")

    def test_calculate_scenario_summarizes_fully_matched_cost(self) -> None:
        load_df = pd.DataFrame(
            {
                "interval_start": pd.to_datetime(["2024-01-02 06:00", "2024-01-02 07:00"]),
                "kwh": [10.0, 20.0],
            }
        )
        price_df = pd.DataFrame(
            {
                "interval_start": pd.to_datetime(["2024-01-02 06:00", "2024-01-02 07:00"]),
                "price": [0.05, 0.10],
                "price_cents_per_kwh": [5.0, 10.0],
            }
        )

        result = calculate_scenario(label="Day-ahead", load_df=load_df, price_df=price_df)

        self.assertEqual(result.summary["matched_hours"], 2)
        self.assertEqual(result.summary["missing_price_hours"], 0)
        self.assertEqual(result.summary["on_peak_matched_hours"], 2)
        self.assertEqual(result.summary["off_peak_matched_hours"], 0)
        self.assertEqual(result.summary["total_cost"], 2.5)
        self.assertEqual(result.summary["effective_price_per_kwh"], 2.5 / 30.0)
        self.assertTrue(result.missing_pairs.empty)

    def test_load_rows_become_a_wall_clock_frame(self) -> None:
        usage = read_customer_usage([("x.csv", demand_file(demand_row("G1-1", "2024-01-02", "6:00", 10)))])

        frame = load_rows_to_dataframe(usage.combined)

        self.assertEqual(frame["interval_start"].tolist(), [pd.Timestamp("2024-01-02 06:00")])
        self.assertEqual(frame["kwh"].tolist(), [5.0])

    def test_meter_cost_frame_breaks_each_scenario_down_by_meter(self) -> None:
        rows = [demand_row(f"G{meter}-1", "2024-01-02", "6:00", kw) for meter, kw in ((1, 10), (2, 30))]
        usage = read_customer_usage([("x.csv", demand_file(*rows))])
        prices = pd.DataFrame({"interval_start": pd.to_datetime(["2024-01-02 06:00"]), "price": [0.1]})

        frame = meter_cost_frame(usage.meters, {"Day-ahead": prices})

        self.assertEqual(frame["meter"].tolist(), ["1", "2"])
        self.assertEqual(frame["kwh"].tolist(), [5.0, 15.0])
        self.assertEqual(frame["cost"].tolist(), [0.5, 1.5])
        self.assertEqual(frame["missing_price_hours"].tolist(), [0, 0])
        self.assertEqual(frame["scenario"].tolist(), ["Day-ahead", "Day-ahead"])

    def test_load_price_dataframe_fails_on_duplicate_price_hours(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "prices.csv"
            path.write_text(
                "interval_start,price\n"
                "2024-01-02 06:00,0.05\n"
                "2024-01-02 06:00,0.06\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(DashboardDataError, "duplicate price interval_start"):
                load_price_dataframe(path)

    def test_load_price_dataframe_fails_on_invalid_price_values(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "prices.csv"
            path.write_text("interval_start,price\n2024-01-02 06:00,not-a-price\n", encoding="utf-8")

            with self.assertRaisesRegex(DashboardDataError, "invalid price"):
                load_price_dataframe(path)

    def test_load_price_dataframe_fails_on_non_integer_raw_point_count(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "prices.csv"
            path.write_text(
                "interval_start,price,raw_point_count\n"
                "2024-01-02 06:00,0.05,1.5\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(DashboardDataError, "invalid raw_point_count integer"):
                load_price_dataframe(path)


if __name__ == "__main__":
    unittest.main()
