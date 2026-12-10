"""
Tests du service météo avec cache Redis.

Ce service :
1. Reçoit une demande de prévision (lat, lng, date, hour)
2. Vérifie le cache Redis (clé weather:v3:{lat}:{lng}:{date}:{hour}, TTL 30min)
3. Si cache HIT → retourne les données sans appeler l'API externe
4. Si cache MISS → appelle le WeatherProvider, stocke en cache, retourne
"""

import json
from dataclasses import asdict
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.domain.weather_types import (
    AreaPoint,
    ForecastArea,
    PressureLevelData,
    UnavailableWeather,
    ValleyCache,
    WeatherData,
    WeatherDataIncompleteError,
    WeekForecastArea,
    ZoneForecast,
)
from app.services.weather import (
    VALLEY_CACHE_TTL,
    WEEK_CACHE_TTL_DEGRADED,
    WeatherService,
    _valley_cache_from_area,
    _zone_from_area,
    _zone_from_cached_area,
)


SAMPLE_WEATHER = WeatherData(
    cloud_base=1200,
    humidity=82.0,
    wind_speed=12.0,
    temperature_2m=6.0,
    temperature_850hpa=3.0,
    temperature_925hpa=5.0,
    pressure=1013.0,
    pressure_msl=1013.0,
    dew_point_2m=3.5,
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


# ── Story 11.3 : zone (sommet + anneau), vallée = maille la plus basse ────────

SUMMIT_POINT = AreaPoint(lat=45.1476, lng=5.6395, elevation_m=1862.0)
RING_ELEVATIONS = [511.0, 213.0, 228.0, 251.0, 508.0, 989.0, 1084.0, 1186.0]
RING_POINTS = [
    AreaPoint(lat=45.2 + i / 100, lng=5.6 + i / 100, elevation_m=e)
    for i, e in enumerate(RING_ELEVATIONS)
]
AREA_POINTS = [SUMMIT_POINT, *RING_POINTS]
VALLEY_INDEX = 2  # 213 m
VALLEY_WEATHER = WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 100.0})


def _area_weather(
    overrides: dict[int, WeatherData | UnavailableWeather] | None = None,
) -> list[WeatherData | UnavailableWeather]:
    cells: list[WeatherData | UnavailableWeather] = [SAMPLE_WEATHER] * len(AREA_POINTS)
    cells[VALLEY_INDEX] = VALLEY_WEATHER
    for index, weather in (overrides or {}).items():
        cells[index] = weather
    return cells


def _area_service(
    mock_redis: MagicMock,
    overrides: dict[int, WeatherData | UnavailableWeather] | None = None,
) -> tuple[WeatherService, MagicMock]:
    provider = MagicMock()
    provider.get_forecast_area = AsyncMock(
        return_value=ForecastArea(points=AREA_POINTS, weather=_area_weather(overrides))
    )
    week_cells = {
        f"2026-10-{day:02d}": {hour: _area_weather(overrides) for hour in (6, 12)}
        for day in range(12, 19)
    }
    provider.get_week_forecast_area = AsyncMock(
        return_value=WeekForecastArea(points=AREA_POINTS, cells=week_cells)
    )
    return WeatherService(redis=mock_redis, provider=provider), provider


def _stored(redis: MagicMock) -> dict[str, tuple[int, str]]:
    """Ce qui a été écrit dans Redis : clé -> (ttl, valeur)."""
    return {call.args[0]: (call.args[1], call.args[2]) for call in redis.setex.call_args_list}


def _read_keys(redis: MagicMock) -> list[str]:
    return [call.args[0] for call in redis.get.call_args_list]


class TestZoneFromArea:
    def test_vallee_effective_garde_le_profil_de_la_plus_basse(self) -> None:
        weather = _area_weather(
            {
                1: WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 80.0}),
                2: WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 100.0}),
                3: WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 20.0}),
            }
        )

        result = _zone_from_area(AREA_POINTS, weather)

        assert isinstance(result, ZoneForecast)
        assert result.valley_point == AREA_POINTS[2]
        assert result.valley.cloud_cover_low == 100.0

    def test_maille_basse_indisponible_est_ignoree(self) -> None:
        unavailable = UnavailableWeather("cloud_cover_low")
        weather = _area_weather({VALLEY_INDEX: unavailable, 3: SAMPLE_WEATHER})

        result = _zone_from_area(AREA_POINTS, weather)

        assert isinstance(result, ZoneForecast)
        assert result.valley_point == AREA_POINTS[3]

    def test_sommet_indisponible_est_renvoye(self) -> None:
        unavailable = UnavailableWeather("cloud_cover_low")
        result = _zone_from_area(
            AREA_POINTS, [unavailable, SAMPLE_WEATHER, SAMPLE_WEATHER, SAMPLE_WEATHER]
        )
        assert result == unavailable

    def test_vallee_indisponible_est_renvoyee(self) -> None:
        unavailable = UnavailableWeather("pressure_msl")
        weather = _area_weather({index: unavailable for index in range(1, len(AREA_POINTS))})
        result = _zone_from_area(AREA_POINTS, weather)
        assert result == unavailable

    def test_vallee_effective_et_point_de_vallee(self) -> None:
        weather = _area_weather(
            {
                1: WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 0.0}),
                2: WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 80.0}),
                3: WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": 100.0}),
            }
        )
        result = _zone_from_area(AREA_POINTS, weather)
        assert isinstance(result, ZoneForecast)
        assert result.valley_point == AREA_POINTS[2]
        assert result.valley.cloud_cover_low == 80.0
        assert result.valley == WeatherData(
            **{**asdict(weather[2]), "cloud_cover_low": 80.0}  # type: ignore[arg-type]
        )


class TestForecastAreaCache:
    @pytest.mark.asyncio
    async def test_retourne_le_sommet_et_la_vallee_la_plus_basse(
        self, mock_redis: MagicMock
    ) -> None:
        service, provider = _area_service(mock_redis)

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert isinstance(zone, ZoneForecast)
        assert zone.summit_point == SUMMIT_POINT
        assert zone.valley_point == AREA_POINTS[VALLEY_INDEX]
        assert zone.summit == SAMPLE_WEATHER
        assert zone.valley == VALLEY_WEATHER
        provider.get_forecast_area.assert_awaited_once_with(
            lat=45.1476, lng=5.6395, date="2026-10-15", hour=12, valley=None
        )

    @pytest.mark.asyncio
    async def test_cle_et_ttl(self, mock_redis: MagicMock) -> None:
        service, _ = _area_service(mock_redis)

        await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        key = "weather:v3:area:45.1476:5.6395:2026-10-15:12"
        assert _read_keys(mock_redis)[0] == key
        assert _stored(mock_redis)[key][0] == 1800

    @pytest.mark.asyncio
    async def test_cache_hit_saute_le_provider_et_restitue_la_zone(
        self, mock_redis: MagicMock
    ) -> None:
        service, provider = _area_service(mock_redis)
        first = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)
        stored = _stored(mock_redis)["weather:v3:area:45.1476:5.6395:2026-10-15:12"][1]
        mock_redis.get = AsyncMock(return_value=stored.encode())

        second = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert second == first
        provider.get_forecast_area.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_les_niveaux_de_pression_survivent_au_cache(self, mock_redis: MagicMock) -> None:
        level = PressureLevelData(
            pressure_hpa=950,
            altitude_m=707,
            temperature_c=0.8,
            relative_humidity=99.0,
            dew_point_spread=0.1,
        )
        valley = WeatherData(**{**asdict(VALLEY_WEATHER), "pressure_levels": [level]})
        service, _ = _area_service(mock_redis, {VALLEY_INDEX: valley})
        await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)
        stored = _stored(mock_redis)["weather:v3:area:45.1476:5.6395:2026-10-15:12"][1]
        mock_redis.get = AsyncMock(return_value=stored.encode())

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert zone.valley.pressure_levels == [level]

    @pytest.mark.asyncio
    async def test_entree_de_cache_illisible_est_un_miss(self, mock_redis: MagicMock) -> None:
        service, provider = _area_service(mock_redis)
        mock_redis.get = AsyncMock(return_value=b'{"summit_point": {"lat": 1}}')

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert zone.valley == VALLEY_WEATHER
        provider.get_forecast_area.assert_awaited_once()
        assert "weather:v3:area:45.1476:5.6395:2026-10-15:12" in _stored(mock_redis)

    @pytest.mark.asyncio
    async def test_sommet_incomplet_leve_weather_data_incomplete_sans_cache(
        self, mock_redis: MagicMock
    ) -> None:
        service, _ = _area_service(
            mock_redis, {0: UnavailableWeather(missing_field="surface_pressure")}
        )

        with pytest.raises(WeatherDataIncompleteError) as error:
            await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert error.value.field == "surface_pressure"
        assert not any(":area:" in key for key in _stored(mock_redis))

    @pytest.mark.asyncio
    async def test_vallee_incomplete_leve_weather_data_incomplete(
        self, mock_redis: MagicMock
    ) -> None:
        service, _ = _area_service(
            mock_redis, {VALLEY_INDEX: UnavailableWeather(missing_field="cloud_cover_low")}
        )

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert zone.valley_point == AREA_POINTS[3]

    @pytest.mark.asyncio
    async def test_maille_incomplete_hors_vallee_est_ignoree(self, mock_redis: MagicMock) -> None:
        service, _ = _area_service(mock_redis, {5: UnavailableWeather(missing_field="time")})

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert zone.valley == VALLEY_WEATHER

    @pytest.mark.asyncio
    async def test_sommet_plus_bas_que_l_anneau_est_sa_propre_vallee(
        self, mock_redis: MagicMock
    ) -> None:
        low_summit = AreaPoint(lat=45.1, lng=5.6, elevation_m=100.0)
        provider = MagicMock()
        provider.get_forecast_area = AsyncMock(
            return_value=ForecastArea(
                points=[low_summit, *RING_POINTS], weather=[SAMPLE_WEATHER] * 9
            )
        )
        service = WeatherService(redis=mock_redis, provider=provider)

        zone = await service.get_forecast_area(45.1, 5.6, "2026-10-15", 6)

        assert zone.valley_point == zone.summit_point == low_summit
        assert not provider.get_low_cloud_cover.called

    @pytest.mark.asyncio
    async def test_couverture_basse_indisponible_est_ignoree(self) -> None:
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        service, provider = _pair_service(redis)
        provider.get_low_cloud_cover.return_value = {
            "2026-10-15": {
                12: [UnavailableWeather("cloud_cover_low")] + [40.0] * (len(RING_POINTS) - 2)
            }
        }

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert isinstance(zone, ZoneForecast)
        assert zone.valley_point == VALLEY_POINT


class TestWeekForecastAreaCache:
    @pytest.mark.asyncio
    async def test_semaine_une_vallee_pour_toutes_les_cellules(self, mock_redis: MagicMock) -> None:
        service, provider = _area_service(mock_redis)

        week = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        assert sum(len(by_hour) for by_hour in week.values()) == 14
        cell = week["2026-10-14"][12]
        assert isinstance(cell, ZoneForecast)
        assert cell.valley == VALLEY_WEATHER
        assert cell.valley_point.elevation_m == 213.0
        provider.get_week_forecast_area.assert_awaited_once_with(
            lat=45.1476, lng=5.6395, start_date="2026-10-12", hours=(6, 12), valley=None
        )

    @pytest.mark.asyncio
    async def test_cle_et_ttl_normal(self, mock_redis: MagicMock) -> None:
        service, _ = _area_service(mock_redis)

        await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        key = "weather:v3:area:week:45.1476:5.6395:2026-10-12"
        assert _read_keys(mock_redis)[0] == key
        assert _stored(mock_redis)[key][0] == 1800

    @pytest.mark.asyncio
    async def test_cellule_sommet_ou_vallee_incomplete_est_indisponible_ttl_court(
        self, mock_redis: MagicMock
    ) -> None:
        provider = MagicMock()
        cells = {
            "2026-10-12": {
                6: _area_weather({0: UnavailableWeather(missing_field="wind_speed_10m")}),
                8: _area_weather({VALLEY_INDEX: UnavailableWeather(missing_field="time")}),
                10: _area_weather({4: UnavailableWeather(missing_field="time")}),
                12: _area_weather(),
            }
        }
        provider.get_week_forecast_area = AsyncMock(
            return_value=WeekForecastArea(points=AREA_POINTS, cells=cells)
        )
        service = WeatherService(redis=mock_redis, provider=provider)

        week = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 8, 10, 12))

        day = week["2026-10-12"]
        assert day[6] == UnavailableWeather(missing_field="wind_speed_10m")
        assert isinstance(day[8], ZoneForecast)
        assert isinstance(day[10], ZoneForecast)  # maille hors vallée ignorée
        assert isinstance(day[12], ZoneForecast)
        week_key = "weather:v3:area:week:45.1476:5.6395:2026-10-12"
        assert _stored(mock_redis)[week_key][0] == WEEK_CACHE_TTL_DEGRADED

    @pytest.mark.asyncio
    async def test_cache_hit_restitue_cellules_et_indisponibles(
        self, mock_redis: MagicMock
    ) -> None:
        provider = MagicMock()
        cells = {
            "2026-10-12": {
                6: _area_weather({0: UnavailableWeather(missing_field="wind_speed_10m")}),
                12: _area_weather(),
            }
        }
        provider.get_week_forecast_area = AsyncMock(
            return_value=WeekForecastArea(points=AREA_POINTS, cells=cells)
        )
        service = WeatherService(redis=mock_redis, provider=provider)
        first = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))
        stored = _stored(mock_redis)["weather:v3:area:week:45.1476:5.6395:2026-10-12"][1]
        mock_redis.get = AsyncMock(return_value=stored.encode())

        second = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        assert second == first
        provider.get_week_forecast_area.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_entree_de_cache_semaine_illisible_est_un_miss(
        self, mock_redis: MagicMock
    ) -> None:
        service, provider = _area_service(mock_redis)
        mock_redis.get = AsyncMock(return_value=b'{"2026-10-12": {"6": {"summit_point": 1}}}')

        week = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        assert isinstance(week["2026-10-12"][6], ZoneForecast)
        provider.get_week_forecast_area.assert_awaited_once()


class TestSummitCacheHardening:
    @pytest.mark.asyncio
    async def test_entree_sommet_sans_champs_11_3_est_un_miss(
        self, service: WeatherService, mock_provider: MagicMock, mock_redis: MagicMock
    ) -> None:
        """Une entrée v2 écrite avant la 11.3 (niveaux non filtrés) n'est pas relue."""
        legacy = {k: v for k, v in asdict(SAMPLE_WEATHER).items() if k != "pressure_msl"}
        mock_redis.get = AsyncMock(return_value=json.dumps(legacy).encode())

        await service.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

        mock_provider.get_forecast.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_entree_semaine_sans_champs_11_3_est_un_miss(
        self, service: WeatherService, mock_provider: MagicMock, mock_redis: MagicMock
    ) -> None:
        legacy = {k: v for k, v in asdict(SAMPLE_WEATHER).items() if k != "cloud_cover"}
        mock_redis.get = AsyncMock(return_value=json.dumps({"2026-10-12": {"6": legacy}}).encode())

        await service.get_week_forecast(45.83, 6.86, "2026-10-12", WEEK_HOURS)

        mock_provider.get_week_forecast.assert_awaited_once()


# ── Story 11.4 : cache de la vallée (30 jours) et appel à 2 points ────────────

VALLEY_KEY = "weather:v3:valley:45.1476:5.6395"
VALLEY_POINT = AREA_POINTS[VALLEY_INDEX]
VALLEY_PROFILE = ValleyCache(VALLEY_INDEX, VALLEY_POINT, tuple(RING_POINTS))


def _redis_with(entries: dict[str, bytes]) -> MagicMock:
    redis = MagicMock()
    redis.get = AsyncMock(side_effect=lambda key: entries.get(key))
    redis.setex = AsyncMock(return_value=True)
    return redis


def _pair_service(
    redis: MagicMock, valley: AreaPoint = VALLEY_POINT
) -> tuple[WeatherService, MagicMock]:
    """Provider qui répond à un appel [sommet, vallée] (vallée déjà connue)."""
    provider = MagicMock()
    provider.get_forecast_area = AsyncMock(
        return_value=ForecastArea(
            points=[SUMMIT_POINT, valley], weather=[SAMPLE_WEATHER, VALLEY_WEATHER]
        )
    )
    week_cells = {
        f"2026-10-{day:02d}": {hour: [SAMPLE_WEATHER, VALLEY_WEATHER] for hour in (6, 12)}
        for day in range(12, 19)
    }
    provider.get_week_forecast_area = AsyncMock(
        return_value=WeekForecastArea(points=[SUMMIT_POINT, valley], cells=week_cells)
    )
    low_points = [point for point in RING_POINTS if point != valley]
    provider.get_low_cloud_cover = AsyncMock(
        return_value={
            "2026-10-15": {12: [40.0] * len(low_points)},
            **{
                f"2026-10-{day:02d}": {hour: [40.0] * len(low_points) for hour in (6, 12)}
                for day in range(12, 19)
            },
        }
    )
    return WeatherService(redis=redis, provider=provider), provider


class TestValleyCache:
    @pytest.mark.asyncio
    async def test_miss_appelle_la_zone_complete_et_memorise_la_vallee_30_jours(
        self, mock_redis: MagicMock
    ) -> None:
        service, provider = _area_service(mock_redis)

        await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert provider.get_forecast_area.await_args.kwargs["valley"] is None
        ttl, value = _stored(mock_redis)[VALLEY_KEY]
        assert ttl == VALLEY_CACHE_TTL == 30 * 24 * 3600
        assert json.loads(value) == json.loads(json.dumps(asdict(VALLEY_PROFILE)))

    @pytest.mark.asyncio
    async def test_hit_n_interroge_que_le_sommet_et_la_vallee(self) -> None:
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        service, provider = _pair_service(redis)

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert provider.get_forecast_area.await_args.kwargs["valley"] == VALLEY_POINT
        assert zone.summit_point == SUMMIT_POINT
        assert zone.valley_point == VALLEY_POINT
        assert zone.summit == SAMPLE_WEATHER
        assert zone.valley == VALLEY_WEATHER
        assert VALLEY_KEY not in _stored(redis)  # déjà connue : pas de réécriture
        provider.get_low_cloud_cover.assert_awaited_once()
        assert len(provider.get_low_cloud_cover.await_args.args[0]) == len(RING_POINTS) - 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "raw",
        [b"pas du json", b'{"lat": 1}', b'{"lat": 1, "lng": 2, "elevation_m": 3, "extra": 4}'],
    )
    async def test_vallee_illisible_est_un_miss(self, mock_redis: MagicMock, raw: bytes) -> None:
        redis = _redis_with({VALLEY_KEY: raw})
        service, provider = _area_service(redis)

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert provider.get_forecast_area.await_args.kwargs["valley"] is None
        assert zone.valley_point == VALLEY_POINT
        assert VALLEY_KEY in _stored(redis)  # réécrite proprement

    @pytest.mark.asyncio
    async def test_vallee_egale_au_sommet_est_memorisee_et_relue(self) -> None:
        summit_profile = ValleyCache(0, SUMMIT_POINT, ())
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(summit_profile)).encode()})
        service, provider = _pair_service(redis, valley=SUMMIT_POINT)

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert zone.valley_point == zone.summit_point == SUMMIT_POINT
        assert provider.get_forecast_area.await_args.kwargs["valley"] == SUMMIT_POINT
        assert not provider.get_low_cloud_cover.called

    @pytest.mark.asyncio
    async def test_ancienne_entree_de_cache_vallee_v2_est_un_miss(self) -> None:
        redis = _redis_with(
            {"weather:v2:valley:45.1476:5.6395": json.dumps(asdict(VALLEY_POINT)).encode()}
        )
        service, provider = _area_service(redis)

        await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert provider.get_forecast_area.await_args.kwargs["valley"] is None

    @pytest.mark.asyncio
    async def test_ancienne_entree_de_zone_sans_champs_critiques_est_un_miss(self) -> None:
        old_cell = asdict(
            ZoneForecast(
                summit_point=SUMMIT_POINT,
                valley_point=VALLEY_POINT,
                summit=SAMPLE_WEATHER,
                valley=VALLEY_WEATHER,
            )
        )
        old_cell["valley"]["dew_point_2m"] = None  # entrée écrite avant la 11.4
        key = "weather:v2:area:45.1476:5.6395:2026-10-15:12"
        redis = _redis_with({key: json.dumps(old_cell).encode()})
        service, provider = _area_service(redis)

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        provider.get_forecast_area.assert_awaited_once()
        assert zone.valley.dew_point_2m is not None

    @pytest.mark.asyncio
    async def test_semaine_miss_puis_hit_de_vallee(self, mock_redis: MagicMock) -> None:
        service, provider = _area_service(mock_redis)
        await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))
        assert provider.get_week_forecast_area.await_args.kwargs["valley"] is None
        assert _stored(mock_redis)[VALLEY_KEY][0] == VALLEY_CACHE_TTL

        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        pair_service, pair_provider = _pair_service(redis)

        week = await pair_service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        assert pair_provider.get_week_forecast_area.await_args.kwargs["valley"] == VALLEY_POINT
        cell = week["2026-10-14"][12]
        assert isinstance(cell, ZoneForecast)
        assert cell.valley_point == VALLEY_POINT
        assert cell.valley == VALLEY_WEATHER

    @pytest.mark.asyncio
    async def test_cache_sans_maille_basse_utilise_la_vallee_memorisee(self) -> None:
        summit = AreaPoint(lat=45.0, lng=6.0, elevation_m=100.0)
        valley = AreaPoint(lat=45.1, lng=6.1, elevation_m=0.0)
        cache = ValleyCache(1, valley, ())
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(cache)).encode()})
        provider = MagicMock()
        provider.get_forecast_area = AsyncMock(
            return_value=ForecastArea([summit, valley], [SAMPLE_WEATHER, VALLEY_WEATHER])
        )
        service = WeatherService(redis, provider)

        zone = await service.get_forecast_area(45.0, 6.0, "2026-10-15", 12)

        assert zone.valley_point == valley
        assert zone.valley == VALLEY_WEATHER

    @pytest.mark.asyncio
    async def test_erreur_appel_leger_retourne_zone_et_ttl_degrade(self) -> None:
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        service, provider = _pair_service(redis)
        provider.get_low_cloud_cover.side_effect = httpx.ConnectError("down")

        zone = await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        assert isinstance(zone, ZoneForecast)
        area_key = "weather:v3:area:45.1476:5.6395:2026-10-15:12"
        assert _stored(redis)[area_key][0] == WEEK_CACHE_TTL_DEGRADED
        assert not any(key.startswith("weather:v3:low:") for key in _stored(redis))

    @pytest.mark.asyncio
    async def test_erreur_appel_leger_semaine_retourne_zone_et_ttl_degrade(self) -> None:
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        service, provider = _pair_service(redis)
        provider.get_low_cloud_cover.side_effect = httpx.ConnectError("down")

        week = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        assert isinstance(week["2026-10-14"][12], ZoneForecast)
        area_key = "weather:v3:area:week:45.1476:5.6395:2026-10-12"
        assert _stored(redis)[area_key][0] == WEEK_CACHE_TTL_DEGRADED
        assert not any(key.startswith("weather:v3:low:") for key in _stored(redis))

    @pytest.mark.asyncio
    async def test_cache_bas_de_mauvaise_longueur_est_ignore(self) -> None:
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        service, provider = _pair_service(redis)
        low_key = "weather:v3:low:45.1476:5.6395:2026-10-15:12"
        redis.get = AsyncMock(
            side_effect=lambda key: json.dumps([40.0]).encode()
            if key == low_key
            else json.dumps(asdict(VALLEY_PROFILE)).encode()
            if key == VALLEY_KEY
            else None
        )

        await service.get_forecast_area(45.1476, 5.6395, "2026-10-15", 12)

        provider.get_low_cloud_cover.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_semaine_heure_absente_de_l_appel_leger_est_indisponible(self) -> None:
        redis = _redis_with({VALLEY_KEY: json.dumps(asdict(VALLEY_PROFILE)).encode()})
        service, provider = _pair_service(redis)
        provider.get_low_cloud_cover.return_value = {"2026-10-12": {6: [40.0] * 7}}

        week = await service.get_week_forecast_area(45.1476, 5.6395, "2026-10-12", (6, 12))

        assert isinstance(week["2026-10-12"][12], ZoneForecast)


@pytest.mark.parametrize(
    "elevations, unavailable",
    [
        ((2500.0, 1800.0, 1700.0, 1600.0), None),
        ((2500.0, 1800.0, 1700.0, 1600.0), 1),
        ((1200.0, 700.0, 800.0), None),
        ((100.0, 900.0, 800.0), None),
    ],
)
def test_zone_cache_est_equivalente_a_la_zone_complete(
    elevations: tuple[float, ...],
    unavailable: int | None,
) -> None:
    points = [
        AreaPoint(lat=45.0 + index / 100, lng=6.0, elevation_m=elevation)
        for index, elevation in enumerate(elevations)
    ]
    weather: list[WeatherData | UnavailableWeather] = [
        WeatherData(**{**asdict(SAMPLE_WEATHER), "cloud_cover_low": float(index * 20)})
        for index in range(len(points))
    ]
    if unavailable is not None:
        weather[unavailable] = UnavailableWeather("cloud_cover_low")
    expected = _zone_from_area(points, weather)
    cache = _valley_cache_from_area(points)
    area_points = [points[0], points[cache.valley_index]]
    area_weather = [weather[0], weather[cache.valley_index]]
    low_points = [point for point in cache.low_cells if point != cache.valley]
    coverages = [
        selected
        if isinstance(selected := weather[index], UnavailableWeather)
        else selected.cloud_cover_low
        for index, point in enumerate(points)
        if point in low_points
    ]
    cached = _zone_from_cached_area(area_points, area_weather, cache, coverages)

    assert isinstance(expected, ZoneForecast)
    assert isinstance(cached, ZoneForecast)
    assert cached.valley_point == expected.valley_point
    assert cached.valley.cloud_cover_low == expected.valley.cloud_cover_low
    assert cached.valley == expected.valley
    assert len(low_points) == len(coverages)
