import json
from pathlib import Path

import pytest

from lp_besh.cli import main
from usage_files import ai_file, ai_row, demand_file, demand_row


def test_calculate_accepts_several_files_and_reports_rejections(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "ai.csv").write_bytes(ai_file(ai_row("111", "01/01/2024", [10, 10, *[" "] * 46])))
    (tmp_path / "demand.csv").write_bytes(demand_file(demand_row("G111-1", "2024-01-01", "0:00", 9)))
    (tmp_path / "prices.csv").write_text("interval_start,price\n2024-01-01 00:00,0.05\n")

    status = main(
        [
            "calculate",
            "--load", str(tmp_path / "demand.csv"), str(tmp_path / "ai.csv"),
            "--prices", str(tmp_path / "prices.csv"),
            "--output", str(tmp_path / "out.csv"),
        ]
    )

    assert status == 0
    body = json.loads(capsys.readouterr().out)
    assert body["summary"]["total_cost"] == "0.50"
    assert body["usage"]["files_used"] == ["ai.csv"]
    assert body["usage"]["files_rejected"][0]["name"] == "demand.csv"
    assert body["meters"][0]["meter"] == "111"
    assert (tmp_path / "out.csv").read_text().startswith("interval_start,kwh,price_per_kwh,cost,")


def test_calculate_fails_on_an_old_format_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "old.csv"
    path.write_text("interval_start,kwh\n2024-01-01 00:00,1\n")

    assert main(["calculate", "--load", str(path), "--prices", "x", "--output", "y"]) == 1
    assert "old.csv" in capsys.readouterr().err
