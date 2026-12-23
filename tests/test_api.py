from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lp_besh import api
from lp_besh.price_store import PriceStoreError

ROOT = Path(__file__).resolve().parents[1]
LONG_LOAD = "interval_start,kwh\n2024-01-01 00:00,10\n2024-01-01 01:00,20\n"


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


def calculate(client: TestClient, load: str | bytes = LONG_LOAD, **form: str):
    return client.post(
        "/v1/calculate",
        files={"load_file": ("load.csv", load, "text/csv")},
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
    body = calculate(
        client, "interval_start,kwh\n2024-01-01 00:00,10\n", price_source="realtime"
    ).json()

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


@pytest.mark.parametrize(
    ("policy", "status"), [("skip", 200), ("error", 422), ("zero", 422)]
)
def test_daily_wide_blank_cells_follow_the_policy(
    client: TestClient, policy: str, status: int
) -> None:
    # Only 00:00 and 01:00 have prices, so "zero" turns blanks into unpriced hours.
    hours = ",".join(f"{hour}:00" for hour in range(24))
    load = f"date,{hours}\n2024-01-01,10,20{',' * 22}\n"

    response = calculate(client, load, blank_kwh_policy=policy)

    assert response.status_code == status
    if policy == "skip":
        assert response.json()["summary"]["total_cost"] == "2.50"
    if policy == "zero":
        assert len(response.json()["detail"]["missing_hours"]) == 22


@pytest.mark.parametrize(
    "load",
    [
        "",
        "wrong,columns\n1,2\n",
        "interval_start,kwh\n",
        "interval_start,kwh\n2024-01-01 00:00,abc\n",
        "interval_start,kwh\n2024-01-01 00:00\n",
        "interval_start,kwh\n2024-01-01 00:00,1\n2024-01-01 00:00,2\n",
        b"interval_start,kwh\n\xff\xfe,1\n",
        "interval_start,kwh\n2024-01-01 00:00," + "1" * 200_000 + "\n",
    ],
    ids=[
        "empty",
        "columns",
        "no-rows",
        "bad-number",
        "short-row",
        "duplicate",
        "encoding",
        "huge-field",
    ],
)
def test_bad_load_files_are_rejected_with_a_message(client: TestClient, load: str | bytes) -> None:
    response = calculate(client, load)

    assert response.status_code == 422
    assert response.json()["detail"]["message"]


def test_unknown_price_source_is_rejected(client: TestClient) -> None:
    assert calculate(client, price_source="other").status_code == 422


def test_oversized_upload_is_rejected(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", len(LONG_LOAD))
    assert calculate(client).status_code == 200
    assert calculate(client, LONG_LOAD + " ").status_code == 413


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


@pytest.mark.parametrize(
    ("source", "cost"), [("day_ahead", "6.0978300000"), ("realtime", "6.7235250395")]
)
def test_sample_load_against_the_real_price_files(
    monkeypatch: pytest.MonkeyPatch, source: str, cost: str
) -> None:
    monkeypatch.setenv("LP_BESH_PRICE_DIR", str(ROOT))
    load = (ROOT / "examples" / "customer_daily_wide_sample.csv").read_bytes()
    with TestClient(api.app) as real_client:
        body = calculate(real_client, load, price_source=source).json()

    assert body["summary"]["total_cost"] == cost
