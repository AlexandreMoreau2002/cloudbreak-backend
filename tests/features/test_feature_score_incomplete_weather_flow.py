"""
Flux complet story 11.1 : donnée météo incomplète chez Open-Meteo.

Vrai OpenMeteoProvider (httpx mocké) + vrai WeatherService (Redis factice) + vrais endpoints.
  - /score/week : une heure sans cloud_cover_low => 200, une seule cellule indisponible,
    les 62 autres calculées, aucune ligne predictions pour la cellule indisponible.
  - /score : donnée critique manquante => 503 WEATHER_UNAVAILABLE.
  - Le 6/12 au Moucherotte : 95 / high, la couche de vallée est lue (story 11.4).
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.db.session import get_db
from app.services.weather import WeatherService
from app.core.dependencies import get_current_user, get_redis
from app.services.weather_providers.open_meteo import OpenMeteoProvider

MOCK_USER = {"id": "user-123", "email": "alex@test.com"}
FIXTURE = Path(__file__).parents[1] / "fixtures" / "open_meteo_2026-12-06_moucherotte.json"
WEEK_START = datetime.now(UTC).date()

PEAK = MagicMock()
PEAK.id = "peak-1"
PEAK.name = "Moucherotte"
PEAK.slug = "moucherotte"
PEAK.lat = 45.147603
PEAK.lng = 5.639453
PEAK.altitude = 1901
PEAK.region = "Vercors"


def _week_hourly() -> dict:
    start = datetime(WEEK_START.year, WEEK_START.month, WEEK_START.day)
    times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(7 * 24)]
    size = len(times)
    hourly: dict = {
        "time": times,
        "relative_humidity_2m": [88.0] * size,
        "wind_speed_10m": [6.0] * size,
        "surface_pressure": [1018.0] * size,
        "temperature_2m": [4.0] * size,
        "cloud_cover_low": [80.0] * size,
        "cloud_cover": [85.0] * size,
        "pressure_msl": [1030.0] * size,
    }
    for pressure, temp, geo in (
        (1000, 8.0, 100),
        (975, 7.0, 330),
        (950, 6.0, 560),
        (925, 5.0, 800),
        (900, 7.0, 1130),
        (850, 9.0, 1500),
        (800, 6.0, 1950),
        (700, 1.0, 3000),
    ):
        hourly[f"temperature_{pressure}hPa"] = [temp] * size
        hourly[f"relative_humidity_{pressure}hPa"] = [92.0 if pressure == 925 else 50.0] * size
        hourly[f"geopotential_height_{pressure}hPa"] = [float(geo)] * size
    return hourly


def _service_for(hourly: dict, elevation: float = 600.0) -> WeatherService:
    """Même prévision sur les 9 mailles de la zone (le sommet, puis l'anneau à `elevation`)."""
    cells = [{"hourly": hourly, "elevation": 1862.0}]
    cells += [{"hourly": hourly, "elevation": elevation} for _ in range(8)]
    return _service_for_cells(cells)


def _service_for_cells(cells: list[dict]) -> WeatherService:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = cells
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(return_value=response)
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    redis.setex = AsyncMock(return_value=True)
    return WeatherService(redis=redis, provider=OpenMeteoProvider(client=client))


@pytest.fixture
def api_context():
    quota_redis = AsyncMock()
    quota_redis.eval.return_value = 1
    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    mock_db.add_all = MagicMock()
    mock_db.commit = AsyncMock()

    async def redis_dependency():
        return quota_redis

    app.dependency_overrides[get_current_user] = lambda: MOCK_USER
    app.dependency_overrides[get_redis] = redis_dependency
    app.dependency_overrides[get_db] = lambda: mock_db
    with (
        patch(
            "app.core.dependencies.get_user_subscription", new_callable=AsyncMock, return_value=None
        ),
        patch(
            "app.api.v1.endpoints.score.get_peak_by_id", new_callable=AsyncMock, return_value=PEAK
        ),
    ):
        yield mock_db
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_week_with_one_incomplete_hour_marks_only_that_cell(api_context: AsyncMock) -> None:
    hourly = _week_hourly()
    broken_index = 3 * 24 + 14  # jour 4, 14 h
    hourly["cloud_cover_low"][broken_index] = None
    broken_day = (WEEK_START + timedelta(days=3)).isoformat()

    with (
        patch("app.api.v1.endpoints.score.weather_service", _service_for(hourly)),
        patch("app.api.v1.endpoints.score.track") as mock_track,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START.isoformat()},
            )

    assert response.status_code == 200
    week_event = mock_track.call_args.args
    assert week_event[0] == "score_week_calculated"
    assert week_event[2]["cell_count"] == 62
    assert week_event[2]["unavailable_count"] == 1
    by_date = response.json()["by_date"]
    cells = {
        (day, hour): cell for day, by_hour in by_date.items() for hour, cell in by_hour.items()
    }
    assert len(cells) == 63
    unavailable = [key for key, cell in cells.items() if cell["available"] is False]
    assert unavailable == [(broken_day, "14")]
    broken = cells[(broken_day, "14")]
    assert broken["score"] is None
    assert broken["missing_field"] == "cloud_cover_low"
    assert "verdict" not in broken and "context_code" not in broken
    available = [cell for cell in cells.values() if cell["available"]]
    assert len(available) == 62
    assert all(isinstance(cell["score"], int) and cell["verdict"] for cell in available)
    persisted = api_context.add_all.call_args.args[0]
    assert len(persisted) == 62
    assert {str(p.id) for p in persisted} == {cell["prediction_id"] for cell in available}
    assert all(not (p.date == broken_day and p.hour == 14) for p in persisted)


@pytest.mark.asyncio
async def test_single_score_with_missing_critical_field_returns_503(api_context: AsyncMock) -> None:
    hourly = _week_hourly()
    del hourly["surface_pressure"]
    date = WEEK_START.isoformat()

    with patch("app.api.v1.endpoints.score.weather_service", _service_for(hourly)):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score", params={"peak_id": "peak-1", "date": date, "hour": 12}
            )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "WEATHER_UNAVAILABLE"
    api_context.add.assert_not_called()


@pytest.mark.asyncio
async def test_moucherotte_6_december_is_high_since_the_summit_emerges(
    api_context: AsyncMock,
) -> None:
    """Story 11.4 : le 6/12 à 12 h (mer de nuage confirmée) vaut désormais 95 / high.

    Avant la 11.4 le score lisait le sommet seul et valait 0 / none.clear_sky ; la couche de
    vallée (294 à 925 m) est maintenant lue sur la maille la plus basse de la zone.
    """
    raw = json.loads(FIXTURE.read_text())
    service = _service_for_cells(raw["response"])

    with patch("app.api.v1.endpoints.score.weather_service", service):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score", params={"peak_id": "peak-1", "date": "2026-12-06", "hour": 12}
            )

    body = response.json()
    assert response.status_code == 200
    assert body["score"] == 95
    assert body["verdict"] == "high"
    assert body["context_code"] == "score.context.high.summit_emerges"
    assert body["context_params"] == {"layer_top_m": 804, "margin_m": 1097}
    assert body["conditions"]["layer_top_m"] == 804
