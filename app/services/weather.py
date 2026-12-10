"""
Service météo avec cache Redis.

Rôle : intercepter les appels provider avec un cache Redis TTL 30min.
Chaque requête unique (lat, lng, date, hour) est mise en cache après le premier appel.
Les requêtes suivantes pour le même sommet/date/heure retournent le cache sans appel API.

Clé Redis : weather:v2:{lat}:{lng}:{date}:{hour}  (semaine : weather:week:v2:{lat}:{lng}:{date})
Les zones et le relief multi-mailles utilisent le préfixe v3 pour isoler les anciennes entrées.
Zone (story 11.3, sommet + anneau, vallée = maille la plus basse) :
  weather:v3:area:{lat}:{lng}:{date}:{hour}  (semaine : weather:v3:area:week:{lat}:{lng}:{date})
  Seule la zone réduite (sommet + vallée) est mise en cache, pas les 9 mailles.
Vallée par sommet (story 11.4) : weather:v3:valley:{lat}:{lng}, TTL 30 jours. Le relief ne
  change pas : une fois la vallée choisie, les appels suivants interrogent 2 profils complets
  (sommet + vallée) et les autres mailles basses avec la seule variable cloud_cover_low.
TTL       : 1 800 secondes (30 minutes) ; semaine avec une cellule indisponible : 120 s
Une entrée de cache illisible ou d'une ancienne forme (champ absent ou nul) est un miss.
"""

import json
import logging
from dataclasses import asdict, replace
from datetime import date as date_type, timedelta
from typing import Any

import httpx
from redis.asyncio import Redis

from app.domain.valley_profile import (
    choose_valley,
    effective_valley,
    low_cell_indices,
    select_valley,
)
from app.domain.weather_types import (
    AreaPoint,
    ForecastArea,
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
    WeatherProvider,
    ValleyCache,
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


def _zone_from_area(
    points: list[AreaPoint], weather: list[WeatherData | UnavailableWeather]
) -> ZoneForecast | UnavailableWeather:
    """Réduit une zone complète à un sommet et une vallée multi-mailles effective.

    La vallée conserve le profil de la maille la plus basse, mais sa couverture basse est la
    valeur représentative de la zone. Cette valeur est donc celle lue par le score et sa
    présentation.
    """
    summit = weather[0]
    if isinstance(summit, UnavailableWeather):
        return summit

    choice = choose_valley(points, weather)
    if isinstance(choice, UnavailableWeather):
        return choice

    valley = effective_valley(choice, weather)
    logger.debug(
        "valley_cells_selected",
        extra={
            "index": choice.index,
            "elevation_m": points[choice.index].elevation_m,
            "low_indices": choice.low_indices,
            "required": choice.required,
            "covered": choice.covered,
            "cloud_cover_low": choice.cloud_cover_low,
        },
    )
    return ZoneForecast(
        summit_point=points[0],
        valley_point=points[choice.index],
        summit=summit,
        valley=valley,
    )


def _point_key(point: AreaPoint) -> tuple[float, float]:
    return point.lat, point.lng


def _zone_from_cached_area(
    area_points: list[AreaPoint],
    area_weather: list[WeatherData | UnavailableWeather],
    cache: ValleyCache,
    low_coverages: list[float | UnavailableWeather],
) -> ZoneForecast | UnavailableWeather:
    """Reconstruit les mailles basses avec leurs seules couvertures nuageuses.

    Si le profil complet de la vallée mémorisée est indisponible, ce chemin renvoie cette
    indisponibilité, comme avant la 12.1 ; le chemin sans cache peut alors se replier sur la
    maille basse suivante.
    """
    summit = area_weather[0]
    if isinstance(summit, UnavailableWeather):
        return summit
    if len(area_weather) < 2:
        return UnavailableWeather("cloud_cover_low")

    full_valley = area_weather[1]
    if isinstance(full_valley, UnavailableWeather):
        return full_valley

    low_points = list(cache.low_cells)
    if not any(_point_key(point) == _point_key(cache.valley) for point in low_points):
        low_points.append(cache.valley)

    coverage_index = 0
    points = [area_points[0]]
    weather: list[WeatherData | UnavailableWeather] = [summit]
    for point in low_points:
        points.append(point)
        if _point_key(point) == _point_key(cache.valley):
            weather.append(full_valley)
            continue
        coverage = (
            low_coverages[coverage_index]
            if coverage_index < len(low_coverages)
            else UnavailableWeather("cloud_cover_low")
        )
        coverage_index += 1
        if isinstance(coverage, UnavailableWeather):
            weather.append(coverage)
            continue
        weather.append(replace(full_valley, cloud_cover_low=coverage))
    return _zone_from_area(points, weather)


def _valley_cache_from_area(points: list[AreaPoint]) -> ValleyCache:
    index = _valley_index(points)
    low_indices = low_cell_indices(points)
    return ValleyCache(
        valley_index=index,
        valley=points[index],
        low_cells=tuple(points[low_index] for low_index in low_indices),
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

    async def _cached_valley(self, lat: float, lng: float) -> ValleyCache | None:
        """Profil de relief mémorisé, ou None (absent ou illisible : miss)."""
        key = f"weather:v3:valley:{lat}:{lng}"
        cached = await self._redis.get(key)
        if not cached:
            return None
        try:
            data = json.loads(cached)
            return ValleyCache(
                valley_index=data["valley_index"],
                valley=AreaPoint(**data["valley"]),
                low_cells=tuple(AreaPoint(**point) for point in data["low_cells"]),
            )
        except (KeyError, TypeError, ValueError):
            logger.warning("weather_valley_cache_unreadable", extra={"key": key})
            return None

    async def _store_valley(self, lat: float, lng: float, cache: ValleyCache) -> None:
        await self._redis.setex(
            f"weather:v3:valley:{lat}:{lng}", VALLEY_CACHE_TTL, json.dumps(asdict(cache))
        )

    async def _low_cloud_cover(
        self,
        points: list[AreaPoint],
        lat: float,
        lng: float,
        date: str,
        hour: int,
    ) -> list[float | UnavailableWeather]:
        key = f"weather:v3:low:{lat}:{lng}:{date}:{hour}"
        cached = await self._redis.get(key)
        if cached:
            try:
                values = [
                    UnavailableWeather(item["missing_field"])
                    if isinstance(item, dict)
                    else float(item)
                    for item in json.loads(cached)
                ]
                if len(values) == len(points):
                    return values
                logger.warning(
                    "weather_low_cloud_cache_mismatch",
                    extra={"key": key, "expected": len(points), "actual": len(values)},
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("weather_low_cloud_cache_unreadable", extra={"key": key})

        try:
            raw = await self._provider.get_low_cloud_cover(points, date, date, (hour,))
        except (httpx.HTTPError, ValueError, WeatherDataIncompleteError) as error:
            logger.warning(
                "weather_low_cloud_unavailable",
                extra={"key": key, "cell_count": len(points), "error_type": type(error).__name__},
            )
            return [UnavailableWeather("cloud_cover_low") for _ in points]

        values = raw.get(date, {}).get(hour, [UnavailableWeather("cloud_cover_low")] * len(points))
        if len(values) != len(points):
            values = [UnavailableWeather("cloud_cover_low") for _ in points]
        degraded = any(isinstance(value, UnavailableWeather) for value in values)
        await self._redis.setex(
            key,
            WEEK_CACHE_TTL_DEGRADED if degraded else CACHE_TTL,
            json.dumps(
                [
                    asdict(value) if isinstance(value, UnavailableWeather) else value
                    for value in values
                ]
            ),
        )
        return values

    async def _low_cloud_cover_week(
        self,
        points: list[AreaPoint],
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, list[float | UnavailableWeather]]]:
        key = f"weather:v3:low:week:{lat}:{lng}:{start_date}"
        cached = await self._redis.get(key)
        if cached:
            try:
                raw = json.loads(cached)
                result = {
                    date: {
                        int(hour): [
                            UnavailableWeather(item["missing_field"])
                            if isinstance(item, dict)
                            else float(item)
                            for item in values
                        ]
                        for hour, values in by_hour.items()
                    }
                    for date, by_hour in raw.items()
                }
                if all(
                    len(values) == len(points)
                    for by_hour in result.values()
                    for values in by_hour.values()
                ):
                    return result
                logger.warning(
                    "weather_low_cloud_cache_mismatch",
                    extra={"key": key, "expected": len(points)},
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("weather_low_cloud_week_cache_unreadable", extra={"key": key})

        try:
            values = await self._provider.get_low_cloud_cover(
                points,
                start_date,
                (date_type.fromisoformat(start_date) + timedelta(days=6)).isoformat(),
                hours,
            )
        except (httpx.HTTPError, ValueError, WeatherDataIncompleteError) as error:
            logger.warning(
                "weather_low_cloud_unavailable",
                extra={"key": key, "cell_count": len(points), "error_type": type(error).__name__},
            )
            unavailable = UnavailableWeather("cloud_cover_low")
            first_day = date_type.fromisoformat(start_date)
            return {
                (first_day + timedelta(days=offset)).isoformat(): {
                    hour: [UnavailableWeather(unavailable.missing_field) for _ in points]
                    for hour in hours
                }
                for offset in range(7)
            }

        degraded = any(
            isinstance(value, UnavailableWeather)
            for by_hour in values.values()
            for cells in by_hour.values()
            for value in cells
        )
        serialized = {
            date: {
                str(hour): [
                    asdict(value) if isinstance(value, UnavailableWeather) else value
                    for value in cells
                ]
                for hour, cells in by_hour.items()
            }
            for date, by_hour in values.items()
        }
        await self._redis.setex(
            key, WEEK_CACHE_TTL_DEGRADED if degraded else CACHE_TTL, json.dumps(serialized)
        )
        return values

    async def get_forecast_area(
        self, lat: float, lng: float, date: str, hour: int = 6
    ) -> ZoneForecast:
        """Sommet + vallée pour une heure (story 11.3), via un seul appel fournisseur.

        La vallée est la maille la plus basse de la zone, mémorisée 30 jours. Tant qu'elle est
        connue, l'appel principal porte sur 2 profils complets et un appel léger récupère les
        couvertures basses des autres mailles. Si le sommet ou la vallée est incomplet :
        WeatherDataIncompleteError (jamais de valeur par défaut). Une maille basse indisponible
        dans l'appel léger est ignorée.
        """
        cache_key = f"weather:v3:area:{lat}:{lng}:{date}:{hour}"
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
        valley_cache = await self._cached_valley(lat, lng)
        area: ForecastArea = await self._provider.get_forecast_area(
            lat=lat,
            lng=lng,
            date=date,
            hour=hour,
            valley=None if valley_cache is None else valley_cache.valley,
        )
        low_degraded = False
        if valley_cache is None:
            valley_cache = _valley_cache_from_area(area.points)
            cell = _zone_from_area(area.points, area.weather)
            await self._store_valley(lat, lng, valley_cache)
        else:
            low_points = [
                point
                for point in valley_cache.low_cells
                if _point_key(point) != _point_key(valley_cache.valley)
            ]
            low_coverages = (
                await self._low_cloud_cover(low_points, lat, lng, date, hour) if low_points else []
            )
            cell = _zone_from_cached_area(area.points, area.weather, valley_cache, low_coverages)
            low_degraded = any(
                isinstance(coverage, UnavailableWeather) for coverage in low_coverages
            )
        if isinstance(cell, UnavailableWeather):
            raise WeatherDataIncompleteError(cell.missing_field)

        ttl = WEEK_CACHE_TTL_DEGRADED if low_degraded else CACHE_TTL
        await self._redis.setex(cache_key, ttl, json.dumps(asdict(cell)))
        return cell

    async def get_week_forecast_area(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, ZoneForecast | UnavailableWeather]]:
        """Semaine utile en zone (sommet + vallée), une vallée unique pour toutes les cellules.

        Même cache de vallée que get_forecast_area : 2 profils complets et un appel léger pour
        les autres mailles basses quand la vallée est connue.
        """
        cache_key = f"weather:v3:area:week:{lat}:{lng}:{start_date}"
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
        valley_cache = await self._cached_valley(lat, lng)
        area = await self._provider.get_week_forecast_area(
            lat=lat,
            lng=lng,
            start_date=start_date,
            hours=hours,
            valley=None if valley_cache is None else valley_cache.valley,
        )
        low_degraded = False
        if valley_cache is None:
            valley_cache = _valley_cache_from_area(area.points)
            week = {
                date: {hour: _zone_from_area(area.points, cells) for hour, cells in by_hour.items()}
                for date, by_hour in area.cells.items()
            }
            await self._store_valley(lat, lng, valley_cache)
        else:
            low_points = [
                point
                for point in valley_cache.low_cells
                if _point_key(point) != _point_key(valley_cache.valley)
            ]
            low_coverages = (
                await self._low_cloud_cover_week(low_points, lat, lng, start_date, hours)
                if low_points
                else {}
            )
            week = {
                date: {
                    hour: _zone_from_cached_area(
                        area.points,
                        cells,
                        valley_cache,
                        low_coverages.get(date, {}).get(hour, []),
                    )
                    for hour, cells in by_hour.items()
                }
                for date, by_hour in area.cells.items()
            }
            low_degraded = any(
                len(low_coverages.get(date, {}).get(hour, [])) != len(low_points)
                or any(
                    isinstance(coverage, UnavailableWeather)
                    for coverage in low_coverages.get(date, {}).get(hour, [])
                )
                for date, by_hour in area.cells.items()
                for hour in by_hour
            )
        degraded = any(
            isinstance(cell, UnavailableWeather)
            for by_hour in week.values()
            for cell in by_hour.values()
        )
        degraded = degraded or low_degraded
        ttl = WEEK_CACHE_TTL_DEGRADED if degraded else WEEK_CACHE_TTL
        serialized = {
            date: {str(hour): asdict(cell) for hour, cell in by_hour.items()}
            for date, by_hour in week.items()
        }
        await self._redis.setex(cache_key, ttl, json.dumps(serialized))
        return week
