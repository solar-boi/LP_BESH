"""Command-line entrypoint for hourly-pricing calculations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lp_besh.calculator import CalculationError, calculate_hourly_costs, summarize_meters
from lp_besh.customer_usage import read_customer_usage
from lp_besh.models import PriceUnit
from lp_besh.parsers import (
    DateHourEndingPriceCsvSchema,
    PriceCsvFormat,
    PriceCsvSchema,
    read_price_csv_auto_path,
    write_joined_costs_csv_path,
)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "calculate":
        return _run_calculate(args)

    parser.print_help()
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lp-besh",
        description="Calculate ComEd hourly-pricing costs from customer interval data.",
    )
    subparsers = parser.add_subparsers(dest="command")

    calculate = subparsers.add_parser("calculate", help="Join hourly load to hourly prices.")
    calculate.add_argument(
        "--load",
        required=True,
        nargs="+",
        action="extend",
        type=Path,
        help="One or more ComEd AI or DEMAND usage CSVs. DEMAND files are left out if an AI file is given.",
    )
    calculate.add_argument("--prices", required=True, type=Path, help="ComEd hourly price CSV path.")
    calculate.add_argument("--output", required=True, type=Path, help="Joined hourly output CSV path.")
    calculate.add_argument("--summary-output", type=Path, help="Optional JSON summary output path.")
    calculate.add_argument("--price-time-column", default="interval_start")
    calculate.add_argument(
        "--price-format",
        choices=[price_format.value for price_format in PriceCsvFormat],
        default=PriceCsvFormat.AUTO.value,
        help="ComEd price CSV format. Auto detects timestamp and date/hour-ending layouts.",
    )
    calculate.add_argument(
        "--price-time-convention",
        choices=["interval_start", "hour_ending"],
        default="interval_start",
        help="For timestamp price files, whether timestamps are interval starts or hour endings.",
    )
    calculate.add_argument("--price-date-column", default="date")
    calculate.add_argument("--price-hour-ending-column", default="hour_ending")
    calculate.add_argument("--price-column", default="price")
    calculate.add_argument(
        "--price-unit",
        choices=[unit.value for unit in PriceUnit],
        default=PriceUnit.DOLLARS_PER_KWH.value,
    )
    calculate.add_argument(
        "--allow-missing-prices",
        action="store_true",
        help="Skip unmatched usage hours instead of failing the calculation.",
    )
    return parser


def _run_calculate(args: argparse.Namespace) -> int:
    price_schema = PriceCsvSchema(
        timestamp_column=args.price_time_column,
        price_column=args.price_column,
        price_unit=PriceUnit(args.price_unit),
        time_convention=args.price_time_convention,
    )
    date_hour_ending_price_schema = DateHourEndingPriceCsvSchema(
        date_column=args.price_date_column,
        hour_ending_column=args.price_hour_ending_column,
        price_column=args.price_column,
        price_unit=PriceUnit(args.price_unit),
    )

    try:
        usage = read_customer_usage((path.name, path.read_bytes()) for path in args.load)
        price_rows = read_price_csv_auto_path(
            args.prices,
            price_format=PriceCsvFormat(args.price_format),
            timestamp_schema=price_schema,
            date_hour_ending_schema=date_hour_ending_price_schema,
        )
        result = calculate_hourly_costs(
            usage.combined,
            price_rows,
            allow_missing_prices=args.allow_missing_prices,
        )
        write_joined_costs_csv_path(args.output, result.hourly_rows)

        summary_payload = {
            "usage": usage.describe(),
            "summary": result.summary.to_dict(),
            "meters": summarize_meters(
                usage.meters, price_rows, allow_missing_prices=args.allow_missing_prices
            ),
        }
        if args.summary_output:
            args.summary_output.parent.mkdir(parents=True, exist_ok=True)
            args.summary_output.write_text(
                json.dumps(summary_payload, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )

        print(json.dumps(summary_payload, indent=2, sort_keys=True))
        return 0
    except (CalculationError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
