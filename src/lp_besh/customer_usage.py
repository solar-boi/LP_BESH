"""Reads the customer usage files ComEd customers actually have, and combines them safely.

Two half-hourly kW layouts are recognised by their contents, never by file name:

- AI: ComEd's "INTERVAL USAGE DATA" export, one row per meter per day.
- DEMAND: one row per meter channel per half hour.

Both can hold the same usage, so an AI file always wins and DEMAND files are left out.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from io import StringIO
from zoneinfo import ZoneInfo

from lp_besh.models import HourlyLoad
from lp_besh.parsers import CsvDataError, parse_date, parse_decimal

LOCAL_ZONE = ZoneInfo("America/Chicago")
HALF_HOUR = timedelta(minutes=30)
HOUR = timedelta(hours=1)
HEADER_SEARCH_ROWS = 50
EARLIEST_YEAR = 2000

AI_ID_COLUMNS = ("METER_NBR", "RECORDING_DT", "CHANNEL_NBR")
AI_SLOTS = tuple(f"KW_INTERVAL_{number}" for number in range(1, 49))
AI_EXTRA_SLOTS = ("KW_INTERVAL_49", "KW_INTERVAL_50")  # filled only on the 25-hour autumn day
DEMAND_COLUMNS = ("Type", "Meter", "Date", "Start Time", "Demand", "Demand Unit")
USAGE_CHANNEL = "1"
IGNORED_DEMAND_CHANNEL = "101"

UPLOAD_HINT = "Upload an AI interval usage CSV or DEMAND CSV from ComEd."


class UsageFormat(str, Enum):
    """Supported customer usage layouts."""

    AI = "ai"
    DEMAND = "demand"


@dataclass(frozen=True)
class RejectedFile:
    """A recognised upload that was deliberately left out."""

    name: str
    reason: str


@dataclass(frozen=True)
class CustomerUsage:
    """Hourly usage from one set of uploads, per meter and combined."""

    format: UsageFormat
    used_files: list[str]
    rejected_files: list[RejectedFile]
    meters: dict[str, list[HourlyLoad]]
    combined: list[HourlyLoad]
    notices: list[str]

    def describe(self) -> dict[str, object]:
        """What was used, what was left out and why, for JSON output."""

        return {
            "format": self.format.value,
            "files_used": self.used_files,
            "files_rejected": [
                {"name": file.name, "reason": file.reason} for file in self.rejected_files
            ],
            "notices": self.notices,
        }


@dataclass(frozen=True)
class _Table:
    name: str
    format: UsageFormat
    columns: dict[str, int]
    rows: list[tuple[int, list[str]]]


# Local wall-clock start of a half hour, plus fold=1 for the repeated autumn hour.
_Slot = tuple[datetime, int]
_Reading = tuple[str, _Slot, Decimal | None]  # None for a listed half hour left blank


def read_customer_usage(files: Iterable[tuple[str, bytes]]) -> CustomerUsage:
    """Detect, check and combine uploaded files given as (name, contents)."""

    uploads = list(files)
    if not uploads:
        raise CsvDataError(f"No usage file was uploaded. {UPLOAD_HINT}")

    tables: list[_Table] = []
    unknown: list[str] = []
    for name, content in uploads:
        table = _read_table(name, content)
        if table is None:
            unknown.append(name)
        else:
            tables.append(table)
    if unknown:
        raise CsvDataError(
            f"Not a recognised customer usage file: {', '.join(unknown)}. Remove it and try again. {UPLOAD_HINT}"
        )

    usage_format = (
        UsageFormat.AI
        if any(table.format is UsageFormat.AI for table in tables)
        else UsageFormat.DEMAND
    )
    used = [table for table in tables if table.format is usage_format]
    rejected = [table for table in tables if table.format is not usage_format]

    notices: list[str] = []
    readings, blanks = _merge_readings(used, notices)
    meters = {meter: _hourly_loads(slots) for meter, slots in sorted(readings.items())}
    for meter, slots in sorted(readings.items()):
        incomplete = _incomplete_hours(slots, blanks.get(meter, set()))
        if incomplete:
            hours = "1 hour" if incomplete == 1 else f"{incomplete:,} hours"
            notices.append(
                f"Meter {meter}: {hours} had missing readings. Only measured usage is counted, "
                "so the total may be low."
            )
    for meter in sorted(blanks.keys() - readings.keys()):
        notices.append(f"Meter {meter} is listed but has no readings, so it's not in the cost.")

    return CustomerUsage(
        format=usage_format,
        used_files=[table.name for table in used],
        rejected_files=[RejectedFile(table.name, _rejection_reason(table, set(meters))) for table in rejected],
        meters=meters,
        combined=_combine(meters.values()),
        notices=notices,
    )


def _read_table(name: str, content: bytes) -> _Table | None:
    """Find the header row and return the rows below it, or None for an unknown layout."""

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")  # only names and addresses can be non-ASCII

    reader = csv.reader(StringIO(text, newline=""))
    layout: tuple[UsageFormat, dict[str, int]] | None = None
    rows: list[tuple[int, list[str]]] = []
    try:
        for index, row in enumerate(reader):
            if layout is not None:
                rows.append((reader.line_num, row))
                continue
            if index >= HEADER_SEARCH_ROWS:
                return None
            columns = {cell.strip(): position for position, cell in enumerate(row)}
            if columns.keys() >= {*AI_ID_COLUMNS, *AI_SLOTS}:
                layout = UsageFormat.AI, columns
            elif columns.keys() >= set(DEMAND_COLUMNS):
                layout = UsageFormat.DEMAND, columns
    except csv.Error as exc:
        if layout is None:
            return None
        raise CsvDataError(f"{name}: line {reader.line_num}: {exc}") from exc
    return None if layout is None else _Table(name, *layout, rows)


def _merge_readings(
    tables: list[_Table], notices: list[str]
) -> tuple[dict[str, dict[_Slot, Decimal]], dict[str, set[_Slot]]]:
    """Return each meter's readings, and the half hours files list but leave blank."""

    merged: dict[str, dict[_Slot, tuple[Decimal, str]]] = {}
    blanks: dict[str, set[_Slot]] = {}
    repeated = 0
    for table in tables:
        parse = _ai_readings if table.format is UsageFormat.AI else _demand_readings
        found = False
        try:
            for meter, slot, kw in parse(table, notices):
                if kw is None:
                    blanks.setdefault(meter, set()).add(slot)
                    continue
                found = True
                slots = merged.setdefault(meter, {})
                if slot not in slots:
                    slots[slot] = (kw, table.name)
                    continue
                earlier_kw, earlier_file = slots[slot]
                if earlier_kw != kw:
                    raise CsvDataError(
                        f"meter {meter} has two different readings for {slot[0]:%Y-%m-%d %H:%M}: "
                        f"{earlier_kw} kW in {earlier_file} and {kw} kW in {table.name}"
                    )
                repeated += 1
        except CsvDataError as exc:
            raise CsvDataError(f"{table.name}: {exc}") from exc
        if not found:
            raise CsvDataError(f"{table.name}: no usage readings found")
    if repeated:
        notices.append(f"{repeated:,} repeated readings were counted once.")
    readings = {
        meter: {slot: kw for slot, (kw, _) in slots.items()} for meter, slots in merged.items()
    }
    return readings, blanks


def _ai_readings(table: _Table, notices: list[str]) -> Iterator[_Reading]:
    for line, row in table.rows:
        # ComEd's footnotes are sentences in the first cell. Spreadsheets pad them with blanks.
        filled = [cell for cell in row if cell.strip()]
        if not filled or (filled == row[:1] and not filled[0].strip().isdigit()):
            continue
        meter = _cell(table, row, line, "METER_NBR")
        channel = _cell(table, row, line, "CHANNEL_NBR")
        if not meter:
            raise CsvDataError(f"row {line}: METER_NBR is blank")
        if channel != USAGE_CHANNEL:
            raise CsvDataError(f"row {line}: unsupported channel {channel!r} for meter {meter}")
        day = _usage_date(_cell(table, row, line, "RECORDING_DT"), line, "RECORDING_DT")
        values = [_cell(table, row, line, column) for column in AI_SLOTS]
        extra = [
            row[table.columns[column]].strip()
            if column in table.columns and table.columns[column] < len(row)
            else ""
            for column in AI_EXTRA_SLOTS
        ]
        for slot, raw, column in _ai_day(day, values, extra, line):
            yield meter, slot, _kw(raw, line, column) if raw else None


def _ai_day(
    day: date, values: list[str], extra: list[str], line: int
) -> Iterator[tuple[_Slot, str, str]]:
    """Pair one day's cells with local half hours, allowing for clock changes."""

    midnight = datetime(day.year, day.month, day.day)
    slots: list[_Slot] = [(midnight + HALF_HOUR * index, 0) for index in range(48)]
    if _occurrences(midnight + HOUR) == 2:
        # The 25-hour day lists its half hours in the order they happened, even if cut short.
        slots = [
            slot
            for hour in range(24)
            for fold in range(_occurrences(midnight + HOUR * hour))
            for slot in (
                (midnight + HOUR * hour, fold),
                (midnight + HOUR * hour + HALF_HOUR, fold),
            )
        ]
        values = values + extra
    elif any(extra):
        raise CsvDataError(f"row {line}: {day} has readings for more than 24 hours")
    elif _occurrences(midnight + 2 * HOUR) == 0 and not any(values[3:5]) and values[5]:
        # ComEd blanks 1:30 and 2:00 on the 23-hour day, leaving the 1:30 reading under 2:30.
        values = [*values[:3], values[5], "", "", *values[6:]]

    columns = (*AI_SLOTS, *AI_EXTRA_SLOTS)
    for index, (slot, raw) in enumerate(zip(slots, values, strict=True)):
        if _occurrences(slot[0]) == 0:
            if raw:
                raise CsvDataError(
                    f"row {line}: {slot[0]:%Y-%m-%d %H:%M} was skipped by the clock change"
                )
            continue
        yield slot, raw, columns[index]


def _demand_readings(table: _Table, notices: list[str]) -> Iterator[_Reading]:
    ignored: dict[str, int] = {}
    autumn_seen: set[tuple[str, datetime]] = set()
    autumn_repeats: list[tuple[str, datetime, Decimal]] = []
    days_listed_twice: set[tuple[str, date]] = set()
    for line, row in table.rows:
        if not any(cell.strip() for cell in row):
            continue
        kind, name, day, start, raw, unit = (
            _cell(table, row, line, column) for column in DEMAND_COLUMNS
        )
        if kind != "Electric Max Demand" or unit != "kW":
            raise CsvDataError(
                f"row {line}: expected 'Electric Max Demand' in kW, found {kind!r} in {unit!r}"
            )
        meter, channel = _split_meter(name)
        if not meter:
            raise CsvDataError(f"row {line}: Meter is blank")
        if channel not in (USAGE_CHANNEL, IGNORED_DEMAND_CHANNEL):
            raise CsvDataError(f"row {line}: unsupported meter channel {name!r}")
        if channel == IGNORED_DEMAND_CHANNEL:
            if raw and parse_decimal(raw, row_number=line, column="Demand"):
                ignored[name] = ignored.get(name, 0) + 1
            continue
        kw = _kw(raw, line, "Demand") if raw else None

        moment = _demand_start(day, start, line)
        if _occurrences(moment) == 0:
            raise CsvDataError(f"row {line}: {day} {start} was skipped by the clock change")
        if kw is not None and _occurrences(moment.replace(hour=1, minute=0)) == 2:
            if (meter, moment) in autumn_seen:
                if _occurrences(moment) == 2:
                    autumn_repeats.append((meter, moment, kw))
                    continue
                days_listed_twice.add((meter, moment.date()))
            autumn_seen.add((meter, moment))
        yield meter, (moment, 0), kw

    # A second 1 AM row is the repeated clock hour, unless the file simply lists the day twice.
    for meter, moment, kw in autumn_repeats:
        yield meter, (moment, int((meter, moment.date()) not in days_listed_twice)), kw

    for name, count in sorted(ignored.items()):
        notices.append(
            f"{table.name}: channel {name} has {count:,} non-zero readings. "
            "It isn't treated as usage, so it's not in the cost."
        )


def _demand_start(day: str, start: str, line: int) -> datetime:
    parsed = _usage_date(day, line, "Date")
    try:
        hour, minute = (int(part) for part in start.split(":"))
        moment = datetime(parsed.year, parsed.month, parsed.day, hour, minute)
    except ValueError as exc:
        raise CsvDataError(f"row {line}: cannot parse Start Time {start!r}") from exc
    if minute not in (0, 30):
        raise CsvDataError(f"row {line}: Start Time must be on the hour or half hour, got {start!r}")
    return moment


def _usage_date(raw: str, line: int, column: str) -> date:
    """Parse a date, refusing typos and placeholders that usage could never have."""

    day = parse_date(raw, row_number=line, column=column)
    if day.year < EARLIEST_YEAR or day > date.today() + timedelta(days=1):
        raise CsvDataError(f"row {line}: {column} {raw!r} is not a plausible usage date")
    return day


def _split_meter(name: str) -> tuple[str, str]:
    """Split 'G230-1' into the meter number AI files use and its channel."""

    meter, _, channel = name.rpartition("-")
    if not meter:
        return name.removeprefix("G"), USAGE_CHANNEL
    return meter.removeprefix("G"), channel


def _cell(table: _Table, row: list[str], line: int, column: str) -> str:
    position = table.columns[column]
    if position >= len(row):
        raise CsvDataError(f"row {line}: row ends before the {column} column")
    return row[position].strip()


def _kw(raw: str, line: int, column: str) -> Decimal:
    kw = parse_decimal(raw, row_number=line, column=column)
    if kw < 0:
        raise CsvDataError(f"row {line}: {column} cannot be negative")
    return kw


@lru_cache(maxsize=100_000)
def _occurrences(moment: datetime) -> int:
    """How often a local wall-clock time happens: 0 in spring's gap, 2 in autumn's repeat."""

    aware = moment.replace(tzinfo=LOCAL_ZONE)
    if aware.astimezone(timezone.utc).astimezone(LOCAL_ZONE).replace(tzinfo=None, fold=0) != moment:
        return 0
    return 1 if aware.utcoffset() == aware.replace(fold=1).utcoffset() else 2


def _hourly_loads(slots: dict[_Slot, Decimal]) -> list[HourlyLoad]:
    """Average kW over a half hour is half that many kWh. Both 1 AM hours in autumn share a row."""

    kwh: dict[datetime, Decimal] = {}
    for (moment, _), kw in slots.items():
        hour = moment.replace(minute=0)
        kwh[hour] = kwh.get(hour, Decimal(0)) + kw / 2
    return [HourlyLoad(hour.replace(tzinfo=LOCAL_ZONE), kwh[hour]) for hour in sorted(kwh)]


def _incomplete_hours(slots: dict[_Slot, Decimal], blanks: set[_Slot]) -> int:
    """Hours lacking any half-hour reading, across every half hour a meter's files list."""

    counts: dict[datetime, int] = {}
    for moment, _ in slots:
        hour = moment.replace(minute=0)
        counts[hour] = counts.get(hour, 0) + 1
    listed = [moment.replace(minute=0) for moment, _ in (*slots, *blanks)]
    hour, last, incomplete = min(listed), max(listed), 0
    while hour <= last:
        incomplete += counts.get(hour, 0) < 2 * _occurrences(hour)
        hour += HOUR
    return incomplete


def _combine(meters: Iterable[list[HourlyLoad]]) -> list[HourlyLoad]:
    kwh: dict[datetime, Decimal] = {}
    for rows in meters:
        for row in rows:
            kwh[row.interval_start] = kwh.get(row.interval_start, Decimal(0)) + row.kwh
    return [HourlyLoad(hour, kwh[hour]) for hour in sorted(kwh)]


def _rejection_reason(table: _Table, used_meters: set[str]) -> str:
    reason = "DEMAND files are left out when an AI file is uploaded, so usage isn't counted twice."
    position = table.columns["Meter"]
    meters = {_split_meter(row[position].strip())[0] for _, row in table.rows if position < len(row)}
    extra = sorted(meters - used_meters - {""})
    if extra:
        reason += f" It includes meter(s) not in the AI file: {', '.join(extra)}."
    return reason
