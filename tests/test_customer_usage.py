from decimal import Decimal
from pathlib import Path

import pytest

from lp_besh.customer_usage import CustomerUsage, UsageFormat, read_customer_usage
from lp_besh.parsers import CsvDataError
from usage_files import ai_file, ai_row, demand_file, demand_row

ROOT = Path(__file__).resolve().parents[1]
FULL_DAY = [2] * 48


def hourly(usage: CustomerUsage, meter: str | None = None) -> dict[str, Decimal]:
    rows = usage.meters[meter] if meter else usage.combined
    return {f"{row.interval_start:%Y-%m-%d %H:%M}": row.kwh for row in rows}


def test_ai_file_half_hour_kw_become_hourly_kwh() -> None:
    usage = read_customer_usage([("x.csv", ai_file(ai_row("111", "01/02/2024", [10, 20, *[4] * 46])))])

    assert usage.format is UsageFormat.AI
    assert len(usage.combined) == 24
    assert hourly(usage)["2024-01-02 00:00"] == Decimal("15")
    assert hourly(usage)["2024-01-02 23:00"] == Decimal("4")
    assert usage.combined[0].interval_start.isoformat() == "2024-01-02T00:00:00-06:00"
    assert usage.notices == []


def test_demand_file_half_hour_kw_become_hourly_kwh() -> None:
    content = demand_file(
        demand_row("G111-1", "2024-01-02", "0:00", 10), demand_row("G111-1", "2024-01-02", "0:30", 20)
    )
    usage = read_customer_usage([("x.csv", content)])

    assert usage.format is UsageFormat.DEMAND
    assert hourly(usage, "111") == {"2024-01-02 00:00": Decimal("15")}


def test_format_comes_from_the_contents_not_the_file_name() -> None:
    usage = read_customer_usage([("DEMAND.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY)))])

    assert usage.format is UsageFormat.AI


def test_meters_are_kept_apart_and_added_together() -> None:
    usage = read_customer_usage(
        [("x.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY), ai_row("222", "01/02/2024", [6] * 48)))]
    )

    assert hourly(usage, "111")["2024-01-02 05:00"] == Decimal("2")
    assert hourly(usage, "222")["2024-01-02 05:00"] == Decimal("6")
    assert hourly(usage)["2024-01-02 05:00"] == Decimal("8")


@pytest.mark.parametrize("ai_first", [True, False])
def test_ai_file_wins_over_demand_files(ai_first: bool) -> None:
    files = [
        ("ai.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY))),
        ("demand.csv", demand_file(demand_row("G111-1", "2024-01-02", "0:00", 99))),
    ]
    usage = read_customer_usage(files if ai_first else files[::-1])

    assert usage.format is UsageFormat.AI
    assert usage.used_files == ["ai.csv"]
    assert [file.name for file in usage.rejected_files] == ["demand.csv"]
    assert hourly(usage)["2024-01-02 00:00"] == Decimal("2")


def test_rejected_demand_file_with_another_meter_says_so() -> None:
    usage = read_customer_usage(
        [
            ("ai.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY))),
            ("demand.csv", demand_file(demand_row("G999-1", "2024-01-02", "0:00", 1))),
        ]
    )

    assert "999" in usage.rejected_files[0].reason


def test_a_broken_demand_file_is_still_rejected_quietly_next_to_an_ai_file() -> None:
    broken = demand_file("Electric Max Demand", demand_row("G111-1", "nonsense", "x", "y"))
    usage = read_customer_usage(
        [("ai.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY))), ("demand.csv", broken)]
    )

    assert [file.name for file in usage.rejected_files] == ["demand.csv"]


@pytest.mark.parametrize("layout", ["ai", "demand"])
def test_repeated_readings_across_files_count_once(layout: str) -> None:
    if layout == "ai":
        content = ai_file(ai_row("111", "01/02/2024", FULL_DAY))
    else:
        content = demand_file(
            demand_row("G111-1", "2024-01-02", "0:00", 2), demand_row("G111-1", "2024-01-02", "0:30", 2)
        )
    usage = read_customer_usage([("a.csv", content), ("b.csv", content)])

    assert hourly(usage)["2024-01-02 00:00"] == Decimal("2")
    assert any("counted once" in notice for notice in usage.notices)


def test_conflicting_readings_stop_and_name_both_files() -> None:
    first = demand_file(demand_row("G111-1", "2024-01-02", "0:00", 2))
    second = demand_file(demand_row("G111-1", "2024-01-02", "0:00", 3))

    with pytest.raises(CsvDataError, match=r"111.*2024-01-02 00:00.*a\.csv.*b\.csv"):
        read_customer_usage([("a.csv", first), ("b.csv", second)])


def test_files_for_different_periods_join_up() -> None:
    usage = read_customer_usage(
        [
            ("b.csv", ai_file(ai_row("111", "01/03/2024", FULL_DAY))),
            ("a.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY))),
        ]
    )

    assert len(usage.combined) == 48
    assert list(hourly(usage)) == sorted(hourly(usage))
    assert usage.notices == []


def test_unknown_file_stops_everything_and_is_named() -> None:
    files = [
        ("ai.csv", ai_file(ai_row("111", "01/02/2024", FULL_DAY))),
        ("prices.csv", b"interval_start,price\n2024-01-01 00:00,1\n"),
    ]
    with pytest.raises(CsvDataError, match=r"prices\.csv"):
        read_customer_usage(files)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"interval_start,kwh\n2024-01-01 00:00,1\n",
        ("date," + ",".join(f"{h}:00" for h in range(24)) + "\n2024-01-01" + ",1" * 24).encode(),
        b"PK\x03\x04\x00\x00\xff\xfe",
        b"a," + b"1" * 200_000,
    ],
    ids=["empty", "old-long", "old-daily", "spreadsheet", "huge-field"],
)
def test_unsupported_files_are_rejected(content: bytes) -> None:
    with pytest.raises(CsvDataError, match=r"x\.csv"):
        read_customer_usage([("x.csv", content)])


def test_no_files_asks_for_an_upload() -> None:
    with pytest.raises(CsvDataError, match="Upload"):
        read_customer_usage([])


def test_non_ascii_customer_details_do_not_matter() -> None:
    content = demand_file(demand_row("G111-1", "2024-01-02", "0:00", 2)).replace(b"Pat", b"Jos\xe9")

    assert len(read_customer_usage([("x.csv", content)]).combined) == 1


def test_zero_101_channel_is_left_out_silently_and_nonzero_warns() -> None:
    def read(kw: int) -> CustomerUsage:
        return read_customer_usage(
            [
                (
                    "x.csv",
                    demand_file(
                        demand_row("G111-1", "2024-01-02", "0:00", 2),
                        demand_row("G111-1", "2024-01-02", "0:30", 2),
                        demand_row("G111-101", "2024-01-02", "0:00", kw),
                    ),
                )
            ]
        )

    assert read(0).notices == []
    warned = read(5)
    assert hourly(warned)["2024-01-02 00:00"] == Decimal("2")
    assert any("G111-101" in notice for notice in warned.notices)


@pytest.mark.parametrize(
    "content",
    [
        demand_file(demand_row("G111-7", "2024-01-02", "0:00", 2)),
        ai_file(ai_row("111", "01/02/2024", FULL_DAY, channel="2")),
        demand_file(demand_row("G111-1", "2024-01-02", "0:00", 2, unit="kWh")),
        demand_file(demand_row("G111-1", "2024-01-02", "0:00", 2, kind="Gas Usage")),
        demand_file(demand_row("G111-1", "2024-01-02", "0:15", 2)),
        demand_file(demand_row("G111-1", "2024-01-02", "0:00", -2)),
        demand_file(demand_row("G111-1", "2024-01-02", "0:00", "NaN")),
        demand_file(demand_row("G111-1", "2024-13-02", "0:00", 2)),
        demand_file(demand_row("G111-1", "2024-03-10", "2:00", 2)),
        demand_file("Electric Max Demand,G111-1,2024-01-02"),
        ai_file("1000000001,111,01/02/2024,1,5,5"),
        ai_file(ai_row("111", "01/02/2024", ["abc", *[2] * 47])),
        ai_file(ai_row("111", "01/02/2024", [2] * 50)),
        ai_file(),
        demand_file(),
        ai_file(ai_row("111", "01/02/2024", [])),
    ],
    ids=[
        "demand-channel", "ai-channel", "unit", "type", "quarter-hour", "negative", "nan", "date",
        "nonexistent-hour", "short-demand", "short-ai", "text", "50-on-normal-day", "no-ai-rows",
        "no-demand-rows", "all-blank",
    ],
)
def test_bad_contents_are_rejected_naming_the_file(content: bytes) -> None:
    with pytest.raises(CsvDataError, match=r"x\.csv"):
        read_customer_usage([("x.csv", content)])


def test_blank_readings_add_nothing_and_are_reported() -> None:
    row = ai_row("111", "01/02/2024", [2, " ", " ", " ", *[2] * 44])
    usage = read_customer_usage([("x.csv", ai_file(row))])

    assert hourly(usage)["2024-01-02 00:00"] == Decimal("1")
    assert "2024-01-02 01:00" not in hourly(usage)
    assert any("2 hours" in notice for notice in usage.notices)


def test_a_missing_day_between_files_is_reported() -> None:
    rows = ai_row("111", "01/02/2024", FULL_DAY), ai_row("111", "01/04/2024", FULL_DAY)
    usage = read_customer_usage([("x.csv", ai_file(*rows))])

    assert any("24 hours" in notice for notice in usage.notices)


def test_spring_clock_change_uses_all_46_readings() -> None:
    # ComEd blanks slots 4 and 5, so the 1:30 reading sits in the slot labelled 2:30.
    row = ai_row("111", "03/10/2024", [2, 2, 2, " ", " ", 8, *[2] * 42])
    usage = read_customer_usage([("x.csv", ai_file(row))])

    assert len(usage.combined) == 23
    assert hourly(usage)["2024-03-10 01:00"] == Decimal("5")
    assert "2024-03-10 02:00" not in hourly(usage)
    assert usage.notices == []


def test_autumn_clock_change_adds_both_1am_hours() -> None:
    row = ai_row("111", "11/03/2024", [2, 2, 4, 4, 6, 6, 8, 8, *[2] * 42])
    usage = read_customer_usage([("x.csv", ai_file(row))])

    assert len(usage.combined) == 24
    assert hourly(usage)["2024-11-03 01:00"] == Decimal("10")
    assert hourly(usage)["2024-11-03 02:00"] == Decimal("8")
    assert hourly(usage)["2024-11-03 23:00"] == Decimal("2")


def test_demand_file_listing_1am_twice_in_autumn_keeps_both() -> None:
    rows = [demand_row("G111-1", "2024-11-03", start, kw) for kw in (4, 6) for start in ("1:00", "1:30")]
    usage = read_customer_usage([("x.csv", demand_file(*rows))])

    assert hourly(usage)["2024-11-03 01:00"] == Decimal("10")


def test_example_files_agree_with_each_other() -> None:
    ai, demand = (
        read_customer_usage([(name, (ROOT / "examples" / name).read_bytes())])
        for name in ("customer_ai_sample.csv", "customer_demand_sample.csv")
    )

    assert (ai.format, demand.format) == (UsageFormat.AI, UsageFormat.DEMAND)
    assert sorted(ai.meters) == ["100000001", "100000002"]
    assert ai.meters == demand.meters
