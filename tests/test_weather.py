"""
Tests du service météo avec cache Redis.

Ce service :
1. Reçoit une demande de prévision (lat, lng, date, hour)
2. Vérifie le cache Redis (clé weather:v2:{lat}:{lng}:{date}:{hour}, TTL 30min)
3. Si cache HIT → retourne les données sans appeler l'API externe
4. Si cache MISS → appelle le WeatherProvider, stocke en cache, retourne
"""

import json
from dataclasses import asdict
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.weather_types import UnavailableWeather, WeatherData
from app.services.weather import WEEK_CACHE_TTL_DEGRADED, WeatherService


SAMPLE_WEATHER = WeatherData(
    cloud_base=1200,
    humidity=82.0,
    wind_speed=12.0,
    temperature_2m=6.0,
    temperature_850hpa=3.0,
    temperature_925hpa=5.0,
    pressure=1013.0,
    cloud_cover_low=40.0,
    month=10,
)

WEEK_HOURS = (6, 8, 10, 12, 14, 16, 18, 20, 22)
SAMPLE_WEEK = {
    f"2026-10-{day:02d}": {hour: SAMPLE_WEATHER for hour in WEEK_HOURS} for day in range(12, 19)
}


@pytest.fixture
def mock_redis() -> MagicMock:
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)  # cache MISS par défaut
    redis.setex = AsyncMock(return_value=True)
    return redis


@pytest.fixture
def mock_provider() -> MagicMock:
    provider = MagicMock()
    provider.get_forecast = AsyncMock(return_value=SAMPLE_WEATHER)
    provider.get_week_forecast = AsyncMock(return_value=SAMPLE_WEEK)
    return provider


@pytest.fixture
def service(mock_redis: MagicMock, mock_provider: MagicMock) -> WeatherService:
    return WeatherService(redis=mock_redis, provider=mock_provider)


class TestCacheRedis:
    """
    Le cache Redis évite d'appeler l'API météo externe à chaque requête.
    Clé : weather:v2:{lat}:{lng}:{date}:{hour}  — TTL : 1 800 secondes (30 minutes)
    """

    @pytest.mark.asyncio
    async def test_cache_miss_appelle_le_provider(
        self, service: WeatherService, mock_provider: MagicMock, mock_redis: MagicMock
    ) -> None:
        """Pas de cache → appel au provider externe."""
        mock_redis.get = AsyncMock(return_value=None)
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)
        mock_provider.get_forecast.assert_called_once()

    @pytest.mark.asyncio
    async def test_cache_miss_stocke_en_cache(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        """Après un appel provider, le résultat est mis en cache avec TTL 1 800s."""
        mock_redis.get = AsyncMock(return_value=None)
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)
        mock_redis.setex.assert_called_once()
        call_args = mock_redis.setex.call_args
        assert call_args[0][1] == 1800

    @pytest.mark.asyncio
    async def test_cache_hit_n_appelle_pas_le_provider(
        self, service: WeatherService, mock_provider: MagicMock, mock_redis: MagicMock
    ) -> None:
        """Cache présent → provider non appelé."""
        mock_redis.get = AsyncMock(return_value=json.dumps(asdict(SAMPLE_WEATHER)).encode())
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)
        mock_provider.get_forecast.assert_not_called()

    @pytest.mark.asyncio
    async def test_cle_redis_format_correct(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        """La clé Redis doit suivre le format weather:v2:{lat}:{lng}:{date}:{hour}."""
        mock_redis.get = AsyncMock(return_value=None)
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=8)
        cache_key = mock_redis.get.call_args[0][0]
        assert cache_key.startswith("weather:v2:")
        assert "45.83" in cache_key
        assert "6.86" in cache_key
        assert "2026-10-15" in cache_key
        assert "8" in cache_key

    @pytest.mark.asyncio
    async def test_cles_differentes_pour_heures_differentes(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        """Deux heures différentes → deux clés cache distinctes."""
        mock_redis.get = AsyncMock(return_value=None)
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)
        key_h6 = mock_redis.get.call_args[0][0]

        mock_redis.get = AsyncMock(return_value=None)
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=9)
        key_h9 = mock_redis.get.call_args[0][0]

        assert key_h6 != key_h9

    @pytest.mark.asyncio
    async def test_retourne_weatherdata(self, service: WeatherService) -> None:
        """Le service retourne bien un objet WeatherData."""
        result = await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)
        assert isinstance(result, WeatherData)
        assert result.cloud_base == SAMPLE_WEATHER.cloud_base


class TestWeekCacheRedis:
    """Le cache hebdomadaire évite le fan-out de 63 appels provider."""

    @pytest.mark.asyncio
    async def test_week_cache_miss_calls_provider_once_and_stores_one_week(
        self,
        service: WeatherService,
        mock_provider: MagicMock,
        mock_redis: MagicMock,
    ) -> None:
        result = await service.get_week_forecast(45.83, 6.86, "2026-10-12", WEEK_HOURS)

        assert result == SAMPLE_WEEK
        mock_provider.get_week_forecast.assert_awaited_once_with(
            lat=45.83,
            lng=6.86,
            start_date="2026-10-12",
            hours=WEEK_HOURS,
        )
        mock_redis.setex.assert_awaited_once()
        assert mock_redis.setex.call_args.args[1] == 1800

    @pytest.mark.asyncio
    async def test_week_cache_hit_skips_provider(
        self,
        service: WeatherService,
        mock_provider: MagicMock,
        mock_redis: MagicMock,
    ) -> None:
        serialized_week = {
            date: {str(hour): asdict(weather) for hour, weather in by_hour.items()}
            for date, by_hour in SAMPLE_WEEK.items()
        }
        mock_redis.get = AsyncMock(return_value=json.dumps(serialized_week).encode())

        result = await service.get_week_forecast(45.83, 6.86, "2026-10-12", WEEK_HOURS)

        assert result["2026-10-12"][6] == SAMPLE_WEATHER
        mock_provider.get_week_forecast.assert_not_awaited()
        mock_redis.setex.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_week_cache_key_is_versioned_and_stable(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        await service.get_week_forecast(45.83, 6.86, "2026-10-12", WEEK_HOURS)

        assert mock_redis.get.call_args.args[0] == "weather:week:v2:45.83:6.86:2026-10-12"


class TestStory111Cache:
    """11.1 : clés v2 (aucune ancienne entrée avec 5000 relue) et cellules indisponibles."""

    @pytest.mark.asyncio
    async def test_single_cache_key_is_v2(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=8)

        assert mock_redis.get.call_args.args[0] == "weather:v2:45.83:6.86:2026-10-15:8"
        assert mock_redis.setex.call_args.args[0] == "weather:v2:45.83:6.86:2026-10-15:8"

    @pytest.mark.asyncio
    async def test_old_v1_entries_are_never_read(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        old_entry = json.dumps({**asdict(SAMPLE_WEATHER), "cloud_base": 5000}).encode()

        async def get(key: str) -> bytes | None:
            return old_entry if key == "weather:45.83:6.86:2026-10-15:8" else None

        mock_redis.get = AsyncMock(side_effect=get)

        result = await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=8)

        assert result.cloud_base == SAMPLE_WEATHER.cloud_base

    @pytest.mark.asyncio
    async def test_cloud_base_none_survives_the_cache_roundtrip(
        self, mock_redis: MagicMock, mock_provider: MagicMock
    ) -> None:
        clear = WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_base": None})
        mock_provider.get_forecast = AsyncMock(return_value=clear)
        service = WeatherService(redis=mock_redis, provider=mock_provider)
        await service.get_forecast(lat=1.0, lng=2.0, date="2026-10-15", hour=6)
        stored = mock_redis.setex.call_args.args[2]
        mock_redis.get = AsyncMock(return_value=stored.encode())

        result = await service.get_forecast(lat=1.0, lng=2.0, date="2026-10-15", hour=6)

        assert result.cloud_base is None
        mock_provider.get_forecast.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unavailable_cell_is_serialized_and_restored(
        self, mock_redis: MagicMock, mock_provider: MagicMock
    ) -> None:
        week = {
            "2026-10-12": {
                6: SAMPLE_WEATHER,
                8: UnavailableWeather(missing_field="cloud_cover_low"),
            }
        }
        mock_provider.get_week_forecast = AsyncMock(return_value=week)
        service = WeatherService(redis=mock_redis, provider=mock_provider)
        await service.get_week_forecast(45.83, 6.86, "2026-10-12", (6, 8))
        stored = mock_redis.setex.call_args.args[2]
        mock_redis.get = AsyncMock(return_value=stored.encode())

        restored = await service.get_week_forecast(45.83, 6.86, "2026-10-12", (6, 8))

        assert restored["2026-10-12"][6] == SAMPLE_WEATHER
        assert restored["2026-10-12"][8] == UnavailableWeather(missing_field="cloud_cover_low")

    @pytest.mark.asyncio
    async def test_complete_week_keeps_the_normal_ttl(
        self, service: WeatherService, mock_redis: MagicMock
    ) -> None:
        await service.get_week_forecast(45.83, 6.86, "2026-10-12", WEEK_HOURS)

        assert mock_redis.setex.call_args.args[1] == 1800

    @pytest.mark.asyncio
    async def test_week_with_an_unavailable_cell_uses_the_short_ttl(
        self, mock_redis: MagicMock, mock_provider: MagicMock
    ) -> None:
        week = {"2026-10-12": {6: SAMPLE_WEATHER, 8: UnavailableWeather(missing_field="time")}}
        mock_provider.get_week_forecast = AsyncMock(return_value=week)
        service = WeatherService(redis=mock_redis, provider=mock_provider)

        await service.get_week_forecast(45.83, 6.86, "2026-10-12", (6, 8))

        assert WEEK_CACHE_TTL_DEGRADED == 120
        assert mock_redis.setex.call_args.args[1] == 120
