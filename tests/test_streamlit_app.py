from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from usage_files import ai_file, ai_row, demand_file, demand_row

ROOT = Path(__file__).resolve().parents[1]
AI = ai_file(ai_row("111", "01/02/2024", [4] * 48), ai_row("222", "01/02/2024", [2] * 48))
DEMAND = demand_file(demand_row("G111-1", "2024-01-02", "0:00", 4))


def run(*files: tuple[str, bytes]) -> AppTest:
    app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=30).run()
    assert not app.exception
    if files:
        app.file_uploader[0].set_value([(name, data, "text/csv") for name, data in files]).run()
        assert not app.exception
    return app


def test_page_prompts_for_an_upload() -> None:
    app = run()

    assert "Upload" in app.file_uploader[0].label
    assert not app.metric


def test_ai_file_wins_and_the_rejected_file_is_named() -> None:
    app = run(("usage.csv", AI), ("half-hours.csv", DEMAND))

    assert any("half-hours.csv" in warning.value for warning in app.warning)
    assert {metric.label: metric.value for metric in app.metric}["Uploaded kWh"] == "144"
    tables = [table.value for table in app.dataframe]
    assert any("Meter" in table.columns and set(table["Meter"]) == {"111", "222"} for table in tables)


@pytest.mark.parametrize("bad", [b"a,b\n1,2\n", b""])
def test_unknown_file_stops_with_its_name(bad: bytes) -> None:
    app = run(("usage.csv", AI), ("other.csv", bad))

    assert any("other.csv" in error.value for error in app.error)
    assert not app.metric
