from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lp_besh import api
from lp_besh.price_store import PriceStoreError
from usage_files import ai_file, ai_row, demand_file, demand_row

ROOT = Path(__file__).resolve().parents[1]
LOAD = demand_file(
    *(
        demand_row("G111-1", "2024-01-01", start, kw)
        for start, kw in (("0:00", 10), ("0:30", 10), ("1:00", 20), ("1:30", 20))
    )
)
FIRST_HOUR = demand_file(
    demand_row("G111-1", "2024-01-01", "0:00", 10), demand_row("G111-1", "2024-01-01", "0:30", 10)
)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    header = "interval_start,price\n"
    (tmp_path / "comed_day_ahead_hourly_pricing.csv").write_text(
        header + "2024-01-01 00:00,0.05\n2024-01-01 01:00,0.10\n"
    )
    (tmp_path / "comed_realtime_hourly_pricing.csv").write_text(header + "2024-01-01 00:00,0.03\n")
    monkeypatch.setenv("LP_BESH_PRICE_DIR", str(tmp_path))
    with TestClient(api.app, raise_server_exceptions=False) as test_client:
        yield test_client


def calculate(client: TestClient, *loads: bytes, **form: str):
    return client.post(
        "/v1/calculate",
        files=[
            ("load_files", (f"load{number}.csv", load, "text/csv"))
            for number, load in enumerate(loads or (LOAD,), start=1)
        ],
        data={"price_source": "day_ahead", **form},
    )


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_prices_reports_coverage_per_source(client: TestClient) -> None:
    body = client.get("/v1/prices").json()

    assert body["day_ahead"]["hours"] == 2
    assert body["realtime"] == {
        "first_interval": "2024-01-01T00:00:00-06:00",
        "last_interval": "2024-01-01T00:00:00-06:00",
        "hours": 1,
    }


def test_calculate_returns_exact_decimal_strings(client: TestClient) -> None:
    response = calculate(client)

    assert response.status_code == 200
    body = response.json()
    assert body["price_source"] == "day_ahead"
    assert body["summary"]["total_kwh"] == "30"
    assert body["summary"]["total_cost"] == "2.50"
    assert body["missing_hours"] == []
    assert [row["cost"] for row in body["hourly_rows"]] == ["0.50", "2.00"]


def test_calculate_uses_the_requested_price_source(client: TestClient) -> None:
    body = calculate(client, FIRST_HOUR, price_source="realtime").json()

    assert body["summary"]["total_cost"] == "0.30"


def test_hourly_rows_can_be_left_out(client: TestClient) -> None:
    body = calculate(client, include_hourly="false").json()

    assert "hourly_rows" not in body
    assert body["summary"]["total_cost"] == "2.50"


def test_missing_prices_fail_and_are_listed(client: TestClient) -> None:
    response = calculate(client, price_source="realtime")

    assert response.status_code == 422
    assert response.json()["detail"]["missing_hours"] == ["2024-01-01T01:00:00-06:00"]


def test_missing_prices_can_be_allowed(client: TestClient) -> None:
    response = calculate(client, price_source="realtime", allow_missing_prices="true")

    assert response.status_code == 200
    body = response.json()
    assert body["missing_hours"] == ["2024-01-01T01:00:00-06:00"]
    assert body["summary"]["matched_hours"] == 1


def test_costs_are_broken_down_by_meter(client: TestClient) -> None:
    other = FIRST_HOUR.replace(b"G111", b"G222")
    body = calculate(client, LOAD, other).json()

    assert body["usage"] == {
        "format": "demand",
        "files_used": ["load1.csv", "load2.csv"],
        "files_rejected": [],
        "notices": [],
    }
    assert body["summary"]["total_cost"] == "3.00"
    assert [(meter["meter"], meter["summary"]["total_cost"]) for meter in body["meters"]] == [
        ("111", "2.50"),
        ("222", "0.50"),
    ]


def test_demand_file_is_rejected_when_an_ai_file_is_uploaded(client: TestClient) -> None:
    ai = ai_file(ai_row("111", "01/01/2024", [4] * 4 + [" "] * 44))
    body = calculate(client, LOAD, ai).json()

    assert body["usage"]["format"] == "ai"
    assert body["usage"]["files_used"] == ["load2.csv"]
    assert body["usage"]["files_rejected"][0]["name"] == "load1.csv"
    assert "counted twice" in body["usage"]["files_rejected"][0]["reason"]
    assert body["summary"]["total_kwh"] == "8"


def test_calling_without_a_file_asks_for_one(client: TestClient) -> None:
    response = client.post("/v1/calculate", data={"price_source": "day_ahead"})

    assert response.status_code == 422
    assert "Upload" in response.json()["detail"]["message"]


@pytest.mark.parametrize(
    "load",
    [b"", b"interval_start,kwh\n2024-01-01 00:00,1\n", demand_file()],
    ids=["empty", "old-format", "no-rows"],
)
def test_bad_load_files_are_rejected_with_a_message(client: TestClient, load: bytes) -> None:
    response = calculate(client, LOAD, load)

    assert response.status_code == 422
    assert "load2.csv" in response.json()["detail"]["message"]


def test_unknown_price_source_is_rejected(client: TestClient) -> None:
    assert calculate(client, price_source="other").status_code == 422


def test_oversized_upload_is_rejected(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 2 * len(LOAD))
    assert calculate(client, LOAD, LOAD).status_code == 200
    assert calculate(client, LOAD, LOAD + b" ").status_code == 413


def test_unexpected_errors_do_not_leak_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(api, "calculate_hourly_costs", explode)
    response = calculate(client)

    assert response.status_code == 500
    assert "secret detail" not in response.text


def test_service_refuses_to_start_without_prices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LP_BESH_PRICE_DIR", str(tmp_path))
    with pytest.raises(PriceStoreError), TestClient(api.app):
        pass


@pytest.mark.parametrize("source", ["day_ahead", "realtime"])
def test_both_samples_cost_the_same_against_the_real_price_files(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    monkeypatch.setenv("LP_BESH_PRICE_DIR", str(ROOT))
    ai, demand = (
        (ROOT / "examples" / f"customer_{name}_sample.csv").read_bytes() for name in ("ai", "demand")
    )
    with TestClient(api.app) as real_client:
        first, second = (
            calculate(real_client, load, price_source=source).json() for load in (ai, demand)
        )

    assert first["summary"]["matched_hours"] == 48
    assert first["summary"] == second["summary"]
    assert first["meters"] == second["meters"]
