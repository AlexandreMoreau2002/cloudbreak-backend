"""
Flux complet story 12.6 : affichage selon l'horizon.

Vrai OpenMeteoProvider (httpx mocké) + vrai WeatherService (Redis factice) + vrais endpoints.
  - /score/week : même météo chaque jour => même verdict chaque jour (règle D1), mais les jours
    au-delà de J+2 (calendrier Paris) sont marqués `trend`, les autres `full`.
  - Le champ est additif : toutes les clés lues par l'app 1.0.2 restent présentes.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from unittest.mock import patch

from app.main import app
from app.domain.forecast_horizon import FULL_RELIABILITY_MAX_DAYS, horizon_days
from tests.features.test_feature_score_incomplete_weather_flow import (  # noqa: F401
    WEEK_START,
    _service_for,
    _week_hourly,
    api_context,
)

# Clés du contrat score que l'app 1.0.2 lit déjà : aucune ne doit disparaître.
LEGACY_KEYS = {
    "available",
    "score",
    "verdict",
    "label_code",
    "context_code",
    "context_params",
    "cloud_base",
    "peak_slug",
    "prediction_id",
    "optimal_window_start",
    "optimal_window_end",
    "sunrise",
    "stability_hours",
    "conditions",
    "cloud_layer_viz",
    "peak_name",
    "peak_altitude",
    "peak_region",
}


@pytest.mark.asyncio
@pytest.mark.usefixtures("api_context")
async def test_week_keeps_verdicts_and_flags_far_days_as_trend() -> None:
    with patch("app.api.v1.endpoints.score.weather_service", _service_for(_week_hourly())):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/api/v1/score/week",
                params={"peak_id": "peak-1", "start_date": WEEK_START.isoformat()},
            )

    assert response.status_code == 200
    by_date = response.json()["by_date"]
    now = datetime.now(UTC)
    verdicts_at_noon = set()
    for day_iso, by_hour in by_date.items():
        expected = horizon_days(date.fromisoformat(day_iso), now)
        for cell in by_hour.values():
            assert LEGACY_KEYS <= set(cell)
            assert cell["horizon_days"] == expected
            if expected <= FULL_RELIABILITY_MAX_DAYS:
                assert cell["forecast_reliability"] == "full"
            else:
                assert cell["forecast_reliability"] == "trend"
        verdicts_at_noon.add(by_hour["12"]["verdict"])

    assert len(verdicts_at_noon) == 1  # la tendance ne change pas le verdict
    last_day = (WEEK_START + timedelta(days=6)).isoformat()
    assert by_date[last_day]["12"]["forecast_reliability"] == "trend"
