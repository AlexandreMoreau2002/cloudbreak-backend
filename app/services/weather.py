"""
Service météo avec cache Redis.

Rôle : intercepter les appels provider avec un cache Redis TTL 30min.
Chaque requête unique (lat, lng, date, hour) est mise en cache après le premier appel.
Les requêtes suivantes pour le même sommet/date/heure retournent le cache sans appel API.

Clé Redis : weather:v2:{lat}:{lng}:{date}:{hour}  (semaine : weather:week:v2:{lat}:{lng}:{date})
Le préfixe v2 (story 11.1) isole les anciennes entrées (sentinelle cloud_base=5000).
Zone (story 11.3, sommet + anneau, vallée = maille la plus basse) :
  weather:v2:area:{lat}:{lng}:{date}:{hour}  (semaine : weather:v2:area:week:{lat}:{lng}:{date})
  Seule la zone réduite (sommet + vallée) est mise en cache, pas les 9 mailles.
Vallée par sommet (story 11.4) : weather:v2:valley:{lat}:{lng}, TTL 30 jours. Le relief ne
  change pas : une fois la vallée choisie, les appels suivants n'interrogent que 2 points
  (sommet + vallée, poids Open-Meteo ~6) au lieu de 9 (~28).
TTL       : 1 800 secondes (30 minutes) ; semaine avec une cellule indisponible : 120 s
Une entrée de cache illisible ou d'une ancienne forme (champ absent ou nul) est un miss.
"""

import json
import logging
from typing import Any
from dataclasses import asdict

from redis.asyncio import Redis

from app.domain.valley_profile import select_valley
from app.domain.weather_types import (
    AreaPoint,
    ForecastArea,
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
    WeatherProvider,
    ZoneForecast,
)

logger = logging.getLogger(__name__)

CACHE_TTL = 1800  # 30 minutes en secondes
WEEK_CACHE_TTL = CACHE_TTL
# Semaine avec au moins une cellule indisponible : un trou fournisseur transitoire
# ne doit pas être servi 30 minutes à tous les utilisateurs du sommet.
WEEK_CACHE_TTL_DEGRADED = 120
# Le relief ne change pas : la vallée d'un sommet est conservée 30 jours (story 11.4).
VALLEY_CACHE_TTL = 30 * 24 * 3600
# Champs devenus critiques avec la story 11.4 : une ancienne entrée où ils valent None est un miss.
_REQUIRED_SINCE_11_4 = ("temperature_2m", "pressure_msl", "dew_point_2m")


def _weather_data_from_dict(data: dict[str, Any]) -> WeatherData:
    """Désérialise un WeatherData depuis un dict JSON (reconstruit les PressureLevelData)."""
    pressure_levels = [PressureLevelData(**pl) for pl in data.get("pressure_levels", [])]
    for name in _REQUIRED_SINCE_11_4:
        if data[name] is None:
            raise ValueError(f"{name} absent de l'entrée de cache")
    return WeatherData(
        cloud_base=data["cloud_base"],
        humidity=data["humidity"],
        wind_speed=data["wind_speed"],
        temperature_2m=data["temperature_2m"],
        temperature_850hpa=data["temperature_850hpa"],
        temperature_925hpa=data["temperature_925hpa"],
        pressure=data["pressure"],
        pressure_msl=data["pressure_msl"],
        dew_point_2m=data["dew_point_2m"],
        cloud_cover_low=data["cloud_cover_low"],
        month=data["month"],
        pressure_levels=pressure_levels,
        cloud_cover=data["cloud_cover"],
    )


def _weather_cell_from_dict(data: dict[str, Any]) -> WeatherData | UnavailableWeather:
    """Désérialise une cellule de semaine : donnée complète ou cellule indisponible."""
    if "missing_field" in data:
        return UnavailableWeather(missing_field=data["missing_field"])
    return _weather_data_from_dict(data)


def _zone_from_dict(data: dict[str, Any]) -> ZoneForecast:
    """Désérialise une zone (sommet + vallée) depuis un dict JSON."""
    return ZoneForecast(
        summit_point=AreaPoint(**data["summit_point"]),
        valley_point=AreaPoint(**data["valley_point"]),
        summit=_weather_data_from_dict(data["summit"]),
        valley=_weather_data_from_dict(data["valley"]),
    )


def _zone_cell_from_dict(data: dict[str, Any]) -> ZoneForecast | UnavailableWeather:
    """Désérialise une cellule de zone de semaine : zone complète ou cellule indisponible."""
    if "missing_field" in data:
        return UnavailableWeather(missing_field=data["missing_field"])
    return _zone_from_dict(data)


def _zone_from_cells(
    summit_point: AreaPoint,
    valley_point: AreaPoint,
    summit: WeatherData | UnavailableWeather,
    valley: WeatherData | UnavailableWeather,
) -> ZoneForecast | UnavailableWeather:
    """Réduit une cellule de zone à sommet + vallée ; indisponible si l'un des deux l'est.

    Les autres mailles de l'anneau n'entrent pas dans le score : leur absence est ignorée.
    """
    if isinstance(summit, UnavailableWeather):
        return summit
    if isinstance(valley, UnavailableWeather):
        return valley
    return ZoneForecast(
        summit_point=summit_point, valley_point=valley_point, summit=summit, valley=valley
    )


def _valley_index(area_points: list[AreaPoint]) -> int:
    index = select_valley(area_points)
    logger.info(
        "valley_selected",
        extra={
            "summit_elevation_m": area_points[0].elevation_m,
            "valley_elevation_m": area_points[index].elevation_m,
            "valley_index": index,
        },
    )
    return index


class WeatherService:
    def __init__(self, redis: Redis, provider: WeatherProvider) -> None:
        self._redis = redis
        self._provider = provider

    async def get_forecast(self, lat: float, lng: float, date: str, hour: int = 6) -> WeatherData:
        """
        Météo du sommet seul — plus appelé en production depuis la story 11.4 (le score lit la
        zone : get_forecast_area). Conservé comme brique simple, couvert par les tests.

        Retourne les données météo pour une coordonnée, une date et une heure.
        1. Vérifie le cache Redis
        2. Si HIT → désérialise et retourne
        3. Si MISS → appelle le provider, sérialise, stocke en cache, retourne
        """
        cache_key = f"weather:v2:{lat}:{lng}:{date}:{hour}"

        cached = await self._redis.get(cache_key)
        if cached:
            try:
                weather_hit = _weather_data_from_dict(json.loads(cached))
            except (KeyError, TypeError, ValueError):
                logger.warning("weather_cache_unreadable", extra={"key": cache_key})
            else:
                logger.info("weather_cache_hit", extra={"key": cache_key})
                return weather_hit

        logger.info("weather_cache_miss", extra={"key": cache_key})
        weather = await self._provider.get_forecast(lat=lat, lng=lng, date=date, hour=hour)

        await self._redis.setex(cache_key, CACHE_TTL, json.dumps(asdict(weather)))
        return weather

    async def get_week_forecast(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, WeatherData | UnavailableWeather]]:
        """Semaine du sommet seul — plus appelée en production depuis la story 11.4.

        Retourne la semaine utile, en conservant une entrée Redis atomique pour le batch.
        """
        cache_key = f"weather:week:v2:{lat}:{lng}:{start_date}"
        cached = await self._redis.get(cache_key)
        if cached:
            try:
                raw_week: dict[str, dict[str, dict[str, Any]]] = json.loads(cached)
                week_hit = {
                    date: {
                        int(hour): _weather_cell_from_dict(weather)
                        for hour, weather in by_hour.items()
                    }
                    for date, by_hour in raw_week.items()
                }
            except (KeyError, TypeError, ValueError):
                logger.warning("weather_week_cache_unreadable", extra={"key": cache_key})
            else:
                logger.info("weather_week_cache_hit", extra={"key": cache_key})
                return week_hit

        logger.info("weather_week_cache_miss", extra={"key": cache_key})
        weather_week = await self._provider.get_week_forecast(
            lat=lat,
            lng=lng,
            start_date=start_date,
            hours=hours,
        )
        serialized_week = {
            date: {str(hour): asdict(weather) for hour, weather in by_hour.items()}
            for date, by_hour in weather_week.items()
        }
        degraded = any(
            isinstance(weather, UnavailableWeather)
            for by_hour in weather_week.values()
            for weather in by_hour.values()
        )
        ttl = WEEK_CACHE_TTL_DEGRADED if degraded else WEEK_CACHE_TTL
        await self._redis.setex(cache_key, ttl, json.dumps(serialized_week))
        return weather_week

    async def _valley_index_for(
        self,
        lat: float,
        lng: float,
        points: list[AreaPoint],
        known_valley: AreaPoint | None,
    ) -> int:
        """Indice de la vallée dans `points` ; la choisit et la mémorise si elle était inconnue.

        Avec une vallée connue, le fournisseur renvoie [sommet, vallée] : la vallée est à 1.
        """
        if known_valley is not None:
            return 1
        index = _valley_index(points)
        await self._store_valley(lat, lng, points[index])
        return index

    async def _cached_valley(self, lat: float, lng: float) -> AreaPoint | None:
        """Vallée mémorisée du sommet, ou None (absente ou illisible : miss)."""
        key = f"weather:v2:valley:{lat}:{lng}"
        cached = await self._redis.get(key)
        if not cached:
            return None
        try:
            return AreaPoint(**json.loads(cached))
        except (TypeError, ValueError):
            logger.warning("weather_valley_cache_unreadable", extra={"key": key})
            return None

    async def _store_valley(self, lat: float, lng: float, valley: AreaPoint) -> None:
        await self._redis.setex(
            f"weather:v2:valley:{lat}:{lng}", VALLEY_CACHE_TTL, json.dumps(asdict(valley))
        )

    async def get_forecast_area(
        self, lat: float, lng: float, date: str, hour: int = 6
    ) -> ZoneForecast:
        """Sommet + vallée pour une heure (story 11.3), via un seul appel fournisseur.

        La vallée est la maille la plus basse de la zone, mémorisée 30 jours : tant qu'elle est
        connue, l'appel fournisseur ne porte que sur 2 points (story 11.4). Si le sommet ou la
        vallée est incomplet : WeatherDataIncompleteError (jamais de valeur par défaut). Une
        maille de l'anneau incomplète hors vallée est ignorée.
        """
        cache_key = f"weather:v2:area:{lat}:{lng}:{date}:{hour}"
        cached = await self._redis.get(cache_key)
        if cached:
            try:
                zone_hit = _zone_from_dict(json.loads(cached))
            except (KeyError, TypeError, ValueError):
                logger.warning("weather_area_cache_unreadable", extra={"key": cache_key})
            else:
                logger.info("weather_area_cache_hit", extra={"key": cache_key})
                return zone_hit

        logger.info("weather_area_cache_miss", extra={"key": cache_key})
        known_valley = await self._cached_valley(lat, lng)
        area: ForecastArea = await self._provider.get_forecast_area(
            lat=lat, lng=lng, date=date, hour=hour, valley=known_valley
        )
        index = await self._valley_index_for(lat, lng, area.points, known_valley)
        cell = _zone_from_cells(
            area.points[0], area.points[index], area.weather[0], area.weather[index]
        )
        if isinstance(cell, UnavailableWeather):
            raise WeatherDataIncompleteError(cell.missing_field)

        await self._redis.setex(cache_key, CACHE_TTL, json.dumps(asdict(cell)))
        return cell

    async def get_week_forecast_area(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, ZoneForecast | UnavailableWeather]]:
        """Semaine utile en zone (sommet + vallée), une vallée unique pour toutes les cellules.

        Même cache de vallée que get_forecast_area (2 points au lieu de 9 quand elle est connue).
        """
        cache_key = f"weather:v2:area:week:{lat}:{lng}:{start_date}"
        cached = await self._redis.get(cache_key)
        if cached:
            try:
                raw_week: dict[str, dict[str, dict[str, Any]]] = json.loads(cached)
                week_hit = {
                    date: {int(hour): _zone_cell_from_dict(cell) for hour, cell in by_hour.items()}
                    for date, by_hour in raw_week.items()
                }
            except (KeyError, TypeError, ValueError):
                logger.warning("weather_area_week_cache_unreadable", extra={"key": cache_key})
            else:
                logger.info("weather_area_week_cache_hit", extra={"key": cache_key})
                return week_hit

        logger.info("weather_area_week_cache_miss", extra={"key": cache_key})
        known_valley = await self._cached_valley(lat, lng)
        area = await self._provider.get_week_forecast_area(
            lat=lat, lng=lng, start_date=start_date, hours=hours, valley=known_valley
        )
        index = await self._valley_index_for(lat, lng, area.points, known_valley)
        week: dict[str, dict[int, ZoneForecast | UnavailableWeather]] = {
            date: {
                hour: _zone_from_cells(area.points[0], area.points[index], cells[0], cells[index])
                for hour, cells in by_hour.items()
            }
            for date, by_hour in area.cells.items()
        }
        degraded = any(
            isinstance(cell, UnavailableWeather)
            for by_hour in week.values()
            for cell in by_hour.values()
        )
        ttl = WEEK_CACHE_TTL_DEGRADED if degraded else WEEK_CACHE_TTL
        serialized = {
            date: {str(hour): asdict(cell) for hour, cell in by_hour.items()}
            for date, by_hour in week.items()
        }
        await self._redis.setex(cache_key, ttl, json.dumps(serialized))
        return week
