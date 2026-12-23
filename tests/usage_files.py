"""Builders for made-up customer files in the two real upload layouts."""

AI_COLUMNS = ["Service Agreement/Choice ID", "METER_NBR", "RECORDING_DT", "CHANNEL_NBR"] + [
    f"KW_INTERVAL_{number}" for number in range(1, 51)
]
DEMAND_HEADER = "Type,Meter,Date,Start Time,Demand,Demand Unit,Temperature,Temperature Unit"


def ai_row(meter: str, day: str, readings: list[object], *, channel: str = "1") -> str:
    cells = [str(value) for value in readings]
    return ",".join(["1000000001", meter, day, channel, *cells, *[" "] * (50 - len(cells))])


def ai_file(*rows: str) -> bytes:
    lines = [
        "INTERVAL USAGE DATA",
        "",
        "Service Agreement/Choice ID:,, 1000000001 ",
        '"Net Metering Indicator:",,,NO ',
        "",
        ",".join(AI_COLUMNS),
        *rows,
        "",
        '"The interval data will consist of 48 intervals (30 mins.) stated in Kilowatts for each day."',
        '"E.g. if a usage request is made on Feb 15th, 2013, the indicator is based on 2011 usage."  ',
    ]
    return "\n".join(lines).encode()


def demand_row(
    meter: str, day: str, start: str, kw: object, *, kind: str = "Electric Max Demand", unit: str = "kW"
) -> str:
    return f"{kind},{meter},{day},{start},{kw},{unit},55,F"


def demand_file(*rows: str) -> bytes:
    preamble = ["Name,Pat Example,,,,,,", "Address,,,,,,,", "Account Number,,,,,,,", ",,,,,,,"]
    return "\n".join([*preamble, DEMAND_HEADER, *rows]).encode()
