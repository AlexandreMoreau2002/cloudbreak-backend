"""
Tests de l'endpoint GET /api/v1/score

Flux testé :
  JWT valide → peak trouvé en DB → météo (cache ou provider) → algo score → réponse JSON

On mocke :
- L'authentification JWT (get_current_user)
- La DB (peak lookup)
- Le service météo (WeatherService)
Pour tester uniquement la logique de l'endpoint lui-même.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, patch, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from tests.weather_helpers import zone_of
from app.domain.score_context import PARIS_TZ
from app.core.dependencies import get_current_user, get_redis
from app.db.session import get_db
from app.services.quota import RELEASE_SCRIPT
from app.domain.forecast_horizon import forecast_reliability, horizon_days
from app.domain.weather_types import (
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
)


MOCK_USER = {"id": "user-123", "email": "alex@test.com"}

MOCK_PEAK = MagicMock()
MOCK_PEAK.id = "peak-1"
MOCK_PEAK.name = "Mont Blanc"
MOCK_PEAK.slug = "mont-blanc"
MOCK_PEAK.lat = 45.83
MOCK_PEAK.lng = 6.86
MOCK_PEAK.altitude = 1500
MOCK_PEAK.region = "Massif du Mont-Blanc"

MOCK_WEATHER = WeatherData(
    cloud_base=800,
    humidity=85.0,
    wind_speed=8.0,
    temperature_2m=4.0,
    temperature_850hpa=9.0,
    temperature_925hpa=5.0,
    pressure=1015.0,
    pressure_msl=1015.0,
    dew_point_2m=2.0,
    cloud_cover_low=55.0,
    month=10,
    pressure_levels=[
        PressureLevelData(
            pressure_hpa=925,
            altitude_m=800,
            temperature_c=5.0,
            relative_humidity=90.0,
            dew_point_spread=1.0,
        ),
        PressureLevelData(
            pressure_hpa=900,
            altitude_m=1000,
            temperature_c=7.0,
            relative_humidity=70.0,
            dew_point_spread=4.0,
        ),
        PressureLevelData(
            pressure_hpa=850,
            altitude_m=1500,
            temperature_c=9.0,
            relative_humidity=80.0,
            dew_point_spread=2.0,
        ),
    ],
)


MOCK_ZONE = zone_of(MOCK_WEATHER)
WEEK_HOURS = (6, 8, 10, 12, 14, 16, 18, 20, 22)
WEEK_START_DATE = datetime.now(UTC).date()
MOCK_WEEK = {
    (WEEK_START_DATE + timedelta(days=offset)).isoformat(): {hour: MOCK_ZONE for hour in WEEK_HOURS}
    for offset in range(7)
}


@pytest.fixture
def auth_override():
    from app.core.dependencies import get_current_user

    # Mock Redis (quota check)
    mock_redis = AsyncMock()
    mock_redis.eval.return_value = 1

    async def mock_get_redis_impl():
        return mock_redis

    app.dependency_overrides[get_current_user] = lambda: MOCK_USER
    app.dependency_overrides[get_redis] = mock_get_redis_impl

    # Patch get_user_subscription au niveau module (appel direct, pas Depends)
    with patch(
        "app.core.dependencies.get_user_subscription",
        new_callable=AsyncMock,
        return_value=None,
    ):
        yield mock_redis

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_score_retourne_200_avec_jwt_valide(auth_override: None) -> None:
    """Un JWT valide + peak existant → réponse 200 avec tous les champs."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_ZONE,
    )
    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
            )
    assert response.status_code == 200
    data = response.json()
    assert "score" in data
    assert "verdict" in data
    assert "label_code" in data
    assert "context_code" in data
    assert "context_params" in data
    assert "cloud_base" in data
    assert "peak_slug" in data
    assert "peak_region" in data
    assert "optimal_window_start" in data
    assert "optimal_window_end" in data
    assert "sunrise" in data
    assert "stability_hours" in data
    assert "conditions" in data
    assert "cloud_layer_viz" in data
    assert data["verdict"] in ("none", "high", "medium", "low")
    assert 0 <= data["score"] <= 100
    assert data["label_code"]
    assert data["context_code"]
    assert data["peak_slug"] == "mont-blanc"
    assert data["peak_region"] == "Massif du Mont-Blanc"
    assert data["label_code"] == "score.label.high"
    assert data["context_code"] == "score.context.high.summit_emerges"
    assert data["context_params"] == {"layer_top_m": 1000, "margin_m": 500}
    assert data["optimal_window_start"]
    assert data["optimal_window_end"]
    assert data["sunrise"]
    assert isinstance(data["stability_hours"], int)
    assert data["conditions"]["cloud_base_m"] == 800
    assert data["conditions"]["layer_top_m"] == 1000
    assert data["conditions"]["valley_inversion_c"] == 5.0
    assert data["conditions"]["humidity_pct"] == 85.0
    assert data["conditions"]["wind_speed_kmh"] == 8.0
    assert data["conditions"]["pressure_hpa"] == 1015.0
    assert data["conditions"]["cloud_cover_low_pct"] == 55.0
    assert data["cloud_layer_viz"]["summit_altitude"] == 1500
    assert data["cloud_layer_viz"]["cloud_base"] == 800
    assert len(data["cloud_layer_viz"]["pressure_levels"]) == 3


@pytest.mark.asyncio
async def test_score_sans_jwt_retourne_401() -> None:
    """Sans header Authorization → 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/score",
            params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
        )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_score_peak_introuvable_retourne_404(auth_override: None) -> None:
    """Peak inexistant → 404 avec code PEAK_NOT_FOUND."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=None,
    )
    with patch_peak:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "inexistant", "date": "2026-10-15", "hour": 7},
            )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "PEAK_NOT_FOUND"


@pytest.mark.asyncio
async def test_score_meteo_indisponible_retourne_503(auth_override: None) -> None:
    """Provider météo down → 503 avec code WEATHER_UNAVAILABLE."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        side_effect=Exception("timeout"),
    )
    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
            )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "WEATHER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_score_param_date_manquant_retourne_422(auth_override: None) -> None:
    """Paramètre date absent → 422 Unprocessable Entity."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/score",
            params={"peak_id": "peak-1", "hour": 7},
        )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_get_peak_by_id_retourne_peak() -> None:
    """get_peak_by_id retourne le peak si trouvé."""
    from app.api.v1.endpoints.score import get_peak_by_id

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = MOCK_PEAK
    mock_db.execute = AsyncMock(return_value=mock_result)

    result = await get_peak_by_id("peak-1", mock_db)
    assert result == MOCK_PEAK


@pytest.mark.asyncio
async def test_get_peak_by_id_retourne_none_si_absent() -> None:
    """get_peak_by_id retourne None si le peak n'existe pas."""
    from app.api.v1.endpoints.score import get_peak_by_id

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_db.execute = AsyncMock(return_value=mock_result)

    result = await get_peak_by_id("inexistant", mock_db)
    assert result is None


@pytest.mark.asyncio
async def test_get_score_appelle_track_score_calculated(auth_override: None) -> None:
    """L'endpoint appelle track('score_calculated', ...) avec les bonnes propriétés."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_ZONE,
    )
    patch_track = patch("app.api.v1.endpoints.score.track")
    with patch_peak, patch_weather, patch_track as mock_track:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 6},
            )

    assert response.status_code == 200
    mock_track.assert_called_once()
    call_args = mock_track.call_args
    assert call_args[0][0] == "score_calculated"
    assert call_args[0][1] == MOCK_USER["id"]
    properties = call_args[0][2]
    assert properties["peak_id"] == "peak-1"
    assert "verdict" in properties
    assert "score" in properties
    assert properties["plan"] == "free"


@pytest.mark.asyncio
async def test_get_score_persiste_une_prediction_et_expose_son_id(auth_override: None) -> None:
    """GET /api/v1/score écrit une ligne Prediction et renvoie prediction_id."""
    from app.db.session import get_db

    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock(side_effect=lambda pred: setattr(pred, "id", "pred-uuid-1"))

    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_ZONE,
    )

    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        with patch_peak, patch_weather:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/v1/score", params={"peak_id": "peak-1", "date": "2026-07-24", "hour": 6}
                )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    body = response.json()
    assert body["prediction_id"] == "pred-uuid-1"
    assert mock_db.add.called
    assert mock_db.commit.await_count >= 1


@pytest.mark.asyncio
async def test_score_week_returns_seven_days_and_nine_hours(auth_override: AsyncMock) -> None:
    mock_db = AsyncMock()
    mock_db.add_all = MagicMock()
    mock_db.commit = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_WEEK,
    )

    try:
        with patch_peak, patch_weather:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/v1/score/week",
                    params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
                )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    by_date = response.json()["by_date"]
    assert len(by_date) == 7
    assert set(by_date[WEEK_START_DATE.isoformat()]) == {str(hour) for hour in WEEK_HOURS}
    assert auth_override.eval.await_count == 2
    persisted_ids = {str(prediction.id) for prediction in mock_db.add_all.call_args.args[0]}
    response_ids = {
        score["prediction_id"] for by_hour in by_date.values() for score in by_hour.values()
    }
    assert response_ids == persisted_ids


@pytest.mark.asyncio
async def test_score_week_rejects_malformed_start_date(auth_override: AsyncMock) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/score/week",
            params={"peak_id": "peak-1", "start_date": "not-a-date"},
        )

    assert response.status_code == 422
    auth_override.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_score_week_rejects_start_date_outside_ui_window_without_redis(
    auth_override: AsyncMock,
) -> None:
    outside_ui_window = (datetime.now(UTC).date() + timedelta(days=2)).isoformat()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/score/week",
            params={"peak_id": "peak-1", "start_date": outside_ui_window},
        )

    assert response.status_code == 422
    auth_override.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_score_week_returns_peak_not_found(auth_override: AsyncMock) -> None:
    with patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=None,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "missing", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "PEAK_NOT_FOUND"
    auth_override.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_score_week_returns_weather_unavailable(auth_override: AsyncMock) -> None:
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        side_effect=Exception("timeout"),
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "WEATHER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_score_week_returns_generated_prediction_ids_if_persistence_fails(
    auth_override: AsyncMock,
) -> None:
    mock_db = AsyncMock()
    mock_db.add_all = MagicMock()
    mock_db.commit = AsyncMock(side_effect=Exception("database unavailable"))
    mock_db.rollback = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_WEEK,
    )

    try:
        with patch_peak, patch_weather:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/v1/score/week",
                    params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
                )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert mock_db.add_all.call_count == 1
    assert mock_db.commit.await_count == 1
    assert mock_db.rollback.await_count == 1
    prediction_ids = [
        score["prediction_id"]
        for by_hour in response.json()["by_date"].values()
        for score in by_hour.values()
    ]
    assert len(prediction_ids) == 63
    assert len(set(prediction_ids)) == 63


@pytest.mark.asyncio
async def test_score_week_preserves_quota_exceeded_code(auth_override: AsyncMock) -> None:
    auth_override.eval.side_effect = [1, -1]

    with patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "QUOTA_EXCEEDED"
    assert auth_override.eval.await_count == 2


@pytest.mark.asyncio
async def test_score_week_rate_limit_preserves_error_code(auth_override: AsyncMock) -> None:
    auth_override.eval.return_value = 13

    with patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 429
    assert response.json()["code"] == "RATE_LIMIT_EXCEEDED"
    auth_override.eval.assert_awaited_once()


@pytest.mark.asyncio
async def test_score_week_preserves_rate_limit_exceeded_code() -> None:
    anonymous_user = {"id": "guest-123", "email": None, "is_anonymous": True}
    mock_redis = AsyncMock()
    mock_redis.eval.return_value = 61

    async def get_mock_redis() -> AsyncMock:
        return mock_redis

    app.dependency_overrides[get_current_user] = lambda: anonymous_user
    app.dependency_overrides[get_redis] = get_mock_redis
    try:
        with patch(
            "app.api.v1.endpoints.score.get_peak_by_id",
            new_callable=AsyncMock,
            return_value=MOCK_PEAK,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/v1/score/week",
                    params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
                    headers={
                        "X-Cloudbreak-Installation-Id": "550e8400-e29b-41d4-a716-446655440000"
                    },
                )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 429
    assert response.json()["code"] == "RATE_LIMIT_EXCEEDED"
    mock_redis.eval.assert_awaited_once()


@pytest.mark.asyncio
async def test_score_week_rate_limit_also_applies_to_premium_user() -> None:
    premium_user = {"id": "premium-123", "email": "premium@test.com"}
    subscription = MagicMock(
        plan="premium",
        status="active",
        expires_at=datetime(2099, 1, 1, tzinfo=UTC),
    )
    mock_redis = AsyncMock()
    mock_redis.eval.return_value = 13

    async def get_mock_redis() -> AsyncMock:
        return mock_redis

    app.dependency_overrides[get_current_user] = lambda: premium_user
    app.dependency_overrides[get_redis] = get_mock_redis
    try:
        with (
            patch(
                "app.api.v1.endpoints.score.get_peak_by_id",
                new_callable=AsyncMock,
                return_value=MOCK_PEAK,
            ),
            patch(
                "app.core.dependencies.get_user_subscription",
                new_callable=AsyncMock,
                return_value=subscription,
            ),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/v1/score/week",
                    params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
                )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 429
    assert response.json()["code"] == "RATE_LIMIT_EXCEEDED"
    mock_redis.eval.assert_awaited_once()


# ── Story 11.1 : cloud_base nullable, 503 sur donnée critique, cellule indisponible ──


@pytest.mark.asyncio
async def test_score_cloud_base_none_est_expose_en_null(auth_override: None) -> None:
    clear = replace(MOCK_WEATHER, cloud_base=None, cloud_cover_low=0.0, pressure_levels=[])
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        return_value=zone_of(clear),
    )
    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score", params={"peak_id": "peak-1", "date": "2026-12-06", "hour": 12}
            )

    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["cloud_base"] is None
    assert body["conditions"]["cloud_base_m"] is None
    assert body["cloud_layer_viz"]["cloud_base"] is None
    assert body["verdict"] == "none"
    assert body["context_code"] == "score.context.none.clear_sky"
    persisted = mock_db.add.call_args.args[0]
    assert persisted.cloud_base is None


@pytest.mark.asyncio
async def test_score_donnee_critique_manquante_renvoie_503(auth_override: None) -> None:
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        side_effect=WeatherDataIncompleteError("cloud_cover_low"),
    )
    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score", params={"peak_id": "peak-1", "date": "2026-12-06", "hour": 12}
            )

    assert response.status_code == 503
    assert response.json()["detail"] == {
        "detail": "Données météo indisponibles",
        "code": "WEATHER_UNAVAILABLE",
    }


@pytest.mark.asyncio
async def test_score_week_marque_seule_la_cellule_incomplete_indisponible(
    auth_override: AsyncMock,
) -> None:
    broken_date = (WEEK_START_DATE + timedelta(days=2)).isoformat()
    week = {day: dict(by_hour) for day, by_hour in MOCK_WEEK.items()}
    week[broken_date][12] = UnavailableWeather(missing_field="cloud_cover_low")
    mock_db = AsyncMock()
    mock_db.add_all = MagicMock()
    mock_db.commit = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        return_value=week,
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 200
    by_date = response.json()["by_date"]
    assert by_date[broken_date]["12"] == {
        "available": False,
        "score": None,
        "reason_code": "score.unavailable.weather_incomplete",
        "missing_field": "cloud_cover_low",
    }
    cells = [cell for by_hour in by_date.values() for cell in by_hour.values()]
    assert len(cells) == 63
    assert [cell["available"] for cell in cells].count(False) == 1
    assert all(cell["score"] is not None for cell in cells if cell["available"])
    persisted = mock_db.add_all.call_args.args[0]
    assert len(persisted) == 62
    available_ids = {cell["prediction_id"] for cell in cells if cell["available"]}
    assert {str(prediction.id) for prediction in persisted} == available_ids


@pytest.mark.asyncio
async def test_score_week_toute_la_semaine_indisponible_ne_persiste_rien(
    auth_override: AsyncMock,
) -> None:
    week = {
        day: {hour: UnavailableWeather(missing_field="wind_speed_10m") for hour in WEEK_HOURS}
        for day in MOCK_WEEK
    }
    mock_db = AsyncMock()
    mock_db.add_all = MagicMock()
    mock_db.commit = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        return_value=week,
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 200
    cells = [cell for by_hour in response.json()["by_date"].values() for cell in by_hour.values()]
    assert all(cell["available"] is False for cell in cells)
    mock_db.add_all.assert_not_called()


# ── Quota rendu quand le score échoue (PR 67) ──


def _today_user_quota_key() -> str:
    """Clé quota du jour de MOCK_USER, telle que check_quota la remplit."""
    return f"quota:{MOCK_USER['id']}:{datetime.now(UTC).strftime('%Y-%m-%d')}"


def _release_calls(redis: AsyncMock) -> list[tuple[object, ...]]:
    """Appels `eval` du script qui rend un sommet (les autres sont la vérification du quota)."""
    return [c.args for c in redis.eval.await_args_list if c.args and c.args[0] == RELEASE_SCRIPT]


def _assert_released_today(redis: AsyncMock, peak_id: str) -> None:
    key = _today_user_quota_key()
    assert _release_calls(redis) == [(RELEASE_SCRIPT, 2, key, f"{key}:shared", peak_id)]


@pytest.mark.asyncio
async def test_score_weather_unavailable_refunds_the_peak_just_unlocked(
    auth_override: AsyncMock,
) -> None:
    """Un 503 météo sur /score rend le sommet que la requête venait d'ouvrir."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        side_effect=Exception("timeout"),
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
            )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "WEATHER_UNAVAILABLE"
    _assert_released_today(auth_override, "peak-1")


@pytest.mark.asyncio
async def test_score_weather_unavailable_keeps_a_peak_unlocked_earlier(
    auth_override: AsyncMock,
) -> None:
    """Un sommet déjà ouvert plus tôt dans la journée reste ouvert après un 503."""
    auth_override.eval.return_value = 0
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        side_effect=Exception("timeout"),
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
            )

    assert response.status_code == 503
    assert _release_calls(auth_override) == []


@pytest.mark.asyncio
async def test_score_week_weather_unavailable_refunds_the_peak_just_unlocked(
    auth_override: AsyncMock,
) -> None:
    """Un 503 météo sur /score/week rend aussi le sommet ouvert par la requête."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        side_effect=Exception("timeout"),
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
            )

    assert response.status_code == 503
    _assert_released_today(auth_override, "peak-1")


@pytest.mark.asyncio
async def test_score_success_keeps_the_quota_consumed(auth_override: AsyncMock) -> None:
    """Une réponse 200 ne rend rien : le sommet reste consommé pour la journée."""
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        return_value=zone_of(MOCK_WEATHER),
    )

    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
            )

    assert response.status_code == 200
    assert _release_calls(auth_override) == []


@pytest.mark.asyncio
async def test_score_unknown_peak_refunds_the_peak_just_unlocked(
    auth_override: AsyncMock,
) -> None:
    """Un sommet introuvable (404) ne coûte pas le check du jour."""
    with patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=None,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": "2026-10-15", "hour": 7},
            )

    assert response.status_code == 404
    _assert_released_today(auth_override, "peak-1")


# ── Horizon de prévision (story 12.6) ──


def _paris_today() -> date:
    return datetime.now(UTC).astimezone(PARIS_TZ).date()


async def _get_score_for(day: date) -> dict:
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_ZONE,
    )
    with patch_peak, patch_weather:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score",
                params={"peak_id": "peak-1", "date": day.isoformat(), "hour": 7},
            )
    assert response.status_code == 200
    return dict(response.json())


@pytest.mark.asyncio
async def test_score_today_is_full_reliability(auth_override: AsyncMock) -> None:
    data = await _get_score_for(_paris_today())

    assert data["horizon_days"] == 0
    assert data["forecast_reliability"] == "full"


@pytest.mark.asyncio
async def test_score_at_the_limit_stays_full(auth_override: AsyncMock) -> None:
    data = await _get_score_for(_paris_today() + timedelta(days=2))

    assert data["horizon_days"] == 2
    assert data["forecast_reliability"] == "full"


@pytest.mark.asyncio
async def test_score_beyond_the_limit_is_a_trend_with_the_same_verdict(
    auth_override: AsyncMock,
) -> None:
    """J+3 : marqué tendance, mais le verdict reste celui de la formule (règle D1)."""
    near = await _get_score_for(_paris_today())
    far = await _get_score_for(_paris_today() + timedelta(days=3))

    assert far["horizon_days"] == 3
    assert far["forecast_reliability"] == "trend"
    assert far["verdict"] == near["verdict"]
    assert far["score"] == near["score"]


@pytest.mark.asyncio
async def test_score_impossible_date_returns_422_and_refunds(auth_override: AsyncMock) -> None:
    """2026-02-30 respecte le motif mais n'existe pas : 422, et le check du jour est rendu."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/score",
            params={"peak_id": "peak-1", "date": "2026-02-30", "hour": 7},
        )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"
    _assert_released_today(auth_override, "peak-1")


@pytest.mark.asyncio
async def test_score_week_marks_each_day_with_its_horizon(auth_override: AsyncMock) -> None:
    mock_db = AsyncMock()
    mock_db.add_all = MagicMock()
    mock_db.commit = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    patch_peak = patch(
        "app.api.v1.endpoints.score.get_peak_by_id",
        new_callable=AsyncMock,
        return_value=MOCK_PEAK,
    )
    patch_weather = patch(
        "app.api.v1.endpoints.score.weather_service.get_week_forecast_area",
        new_callable=AsyncMock,
        return_value=MOCK_WEEK,
    )
    try:
        with patch_peak, patch_weather:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/v1/score/week",
                    params={"peak_id": "peak-1", "start_date": WEEK_START_DATE.isoformat()},
                )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    now = datetime.now(UTC)
    for day_iso, by_hour in response.json()["by_date"].items():
        expected = horizon_days(date.fromisoformat(day_iso), now)
        for cell in by_hour.values():
            assert cell["horizon_days"] == expected
            assert cell["forecast_reliability"] == forecast_reliability(expected)
    reliabilities = {
        cell["forecast_reliability"]
        for by_hour in response.json()["by_date"].values()
        for cell in by_hour.values()
    }
    assert reliabilities == {"full", "trend"}
