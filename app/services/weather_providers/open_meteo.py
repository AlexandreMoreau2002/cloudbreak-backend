"""
Provider Open-Meteo — gratuit, sans clé API, données altimétriques.

API utilisée : https://api.open-meteo.com/v1/forecast
Documentation : https://open-meteo.com/en/docs

Comment on calcule cloud_base — méthode Skew-T :
  On scanne les niveaux de pression de bas en haut (du sol vers le sommet).
  Le premier niveau où RH >= 88% ET T-Td < 2°C définit la base des nuages.
  L'altitude est fournie directement par Open-Meteo via geopotential_height (MSL).
  Si aucun niveau ne satisfait ces critères → cloud_base = None (aucun niveau saturé détecté ;
  ce n'est ni un ciel clair ni une altitude).

Story 11.3 — profil vertical :
  Neuf niveaux (1000, 975, 950, 925, 900, 875, 850, 800, 700 hPa). Un niveau situé sous le sol de la
  maille + 50 m est une extrapolation du modèle : il est écarté (ni scanné, ni exposé), et ses
  variables absentes ne sont pas une donnée manquante. Seule l'altitude du niveau reste critique
  (sans elle on ne sait pas s'il est souterrain). T - Td vient de la formule de Magnus (T, HR) et
  non de dew_point_{p}hPa : 9 variables de moins par appel, donc moins de quota (voir
  docs/story-11-3-profil-vallee.md).
  L'altitude de référence est le champ `elevation` de la réponse : l'altitude du point demandé
  sur le modèle numérique de terrain 90 m d'Open-Meteo (celle de sa descente d'échelle), et non
  le relief lissé du modèle météo. Absente, la cellule est indisponible (champ « elevation »).

Zone : get_forecast_area / get_week_forecast_area interrogent le sommet et un anneau de 8 points
à 8 km en UN appel (latitude=a,b,... longitude=a,b,... : la réponse est alors une liste).

Story 11.4 — paire sommet + vallée : quand la vallée du sommet est déjà connue (cache de 30 jours
côté service), get_forecast_area / get_week_forecast_area reçoivent `valley` et n'interrogent que
2 profils complets (sommet + vallée). Le service récupère ensuite les couvertures basses des
autres mailles avec un appel groupé qui ne demande que `cloud_cover_low`.
 côté service), get_forecast_area / get_week_forecast_area reçoivent `valley` et n'interrogent que
 2 profils complets (sommet + vallée). Le service récupère ensuite les couvertures basses des
 autres mailles avec un appel groupé qui ne demande que `cloud_cover_low`.

 Story 12.2 — niveau 875 hPa
  Le quota Open-Meteo est calculé comme lieux x variables / 10 : 31 -> 34 variables. Une zone de
  9 points passe de 27,9 à 30,6, et une paire sommet + vallée de 6,2 à 6,8 (+9,7 %). Le niveau
  875 hPa est optionnel : s'il est incomplet ou invalide, il est écarté sans inventer de valeur.

Aucune valeur par défaut : une donnée utilisée par le calcul absente ou null lève
WeatherDataIncompleteError (nom du champ), jamais un 0 ou un 5000 inventé. Seul cloud_cover,
informatif et jamais lu par le score, est optionnel (None). Un horodatage manquant rend la
cellule indisponible (champ « time »).

Pourquoi Skew-T et non cloud_cover :
  cloud_cover par niveau de pression est non fiable (GitHub Open-Meteo #416).
  La méthode RH + dew point spread est validée météorologiquement.

Comment on calcule l'inversion thermique :
  On compare T(850hPa) avec T(925hPa).
  Si T(850hPa) > T(925hPa) → inversion présente → favorable pour mer de nuage.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date as date_type
from datetime import datetime, timedelta
from math import isfinite

import httpx

from app.domain.cloud_layer import is_saturated
from app.domain.valley_profile import dew_point_magnus, is_underground, ring_points
from app.domain.weather_types import (
    AreaPoint,
    ForecastArea,
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
    WeatherProvider,
    WeekForecastArea,
)

logger = logging.getLogger(__name__)

# Les critères Skew-T d'un niveau saturé (HR >= 88 %, T - Td < 2 °C) vivent dans
# app/domain/cloud_layer.py : la détection de la couche basse y est faite, sur la vallée.

# Niveaux de pression retenus (story 11.3 et 12.2) — la couche de vallée est vers 1000-950 hPa
# 1000 hPa ≈ 100-300m | 975 ≈ 330-500m | 950 ≈ 560-700m | 925 ≈ 800m | 900 ≈ 1000-1150m
# Entre 900 et 850 hPa, il y a environ 450 m sans mesure ; certaines couches de stratus ne sont
# saturées qu'à 875 hPa.
# 875 hPa ≈ 1250-1350m | 850 hPa ≈ 1500m | 800 hPa ≈ 1950m | 700 hPa ≈ 3000m
PRESSURE_LEVELS = [1000, 975, 950, 925, 900, 875, 850, 800, 700]
OPTIONAL_PRESSURE_LEVELS = frozenset({875})

# Le provider de production utilise toujours best_match. Le choix du second modèle appartient
# uniquement au script de capture du banc (scripts/capture_open_meteo.py), qui construit lui-même
# le paramètre `models` sans passer par ce provider.

BASE_URL = "https://api.open-meteo.com/v1/forecast"
REQUEST_TIMEOUT_S = 10.0
AREA_REQUEST_TIMEOUT_S = 15.0  # 9 coordonnées dans une seule réponse
LOW_CLOUD_HOURLY_VARIABLES = "cloud_cover_low"
HourlyPayload = dict[str, list[object]]


@dataclass
class _LocationPayload:
    """Réponse Open-Meteo pour un point : altitude DEM 90 m du point et vecteurs horaires."""

    elevation: object
    hourly: HourlyPayload


def _estimate_cloud_base_skewt(levels: list[PressureLevelData]) -> int | None:
    """
    Base du premier niveau saturé (champ informatif WeatherData.cloud_base).
    Le score lit la couche complète (base et haut) via domain/cloud_layer.detect_low_layer.
    Retourne l'altitude MSL du niveau en mètres, ou None si aucun niveau n'est saturé.
    """
    for level in sorted(levels, key=lambda lv: lv.altitude_m):
        if is_saturated(level):
            return level.altitude_m
    return None


class OpenMeteoProvider(WeatherProvider):
    """Provider principal — Open-Meteo (gratuit, sans clé)."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    @staticmethod
    def _hourly_variables() -> str:
        """34 variables : 3 par niveau sur neuf niveaux avec 875 hPa + 7 de surface."""
        pressure_vars: list[str] = []
        for p in PRESSURE_LEVELS:
            pressure_vars.extend(
                [
                    f"temperature_{p}hPa",
                    f"relative_humidity_{p}hPa",
                    f"geopotential_height_{p}hPa",
                ]
            )

        return ",".join(
            [
                "relative_humidity_2m",
                "wind_speed_10m",
                "surface_pressure",
                "temperature_2m",
                "cloud_cover_low",
                "cloud_cover",
                "pressure_msl",
                *pressure_vars,
            ]
        )

    async def _get_location_payloads(
        self,
        points: Sequence[tuple[float, float]],
        start_date: str,
        end_date: str,
        timeout: float = REQUEST_TIMEOUT_S,
        hourly_variables: str | None = None,
    ) -> list[_LocationPayload]:
        """Un appel Open-Meteo pour un ou plusieurs points (réponse liste si plusieurs).

        Open-Meteo renvoie un objet pour un point et une liste dans l'ordre demandé pour
        plusieurs. Toute autre forme, ou un nombre de mailles inattendu, lève ValueError.
        """
        params: dict[str, str] = {
            "latitude": ",".join(str(lat) for lat, _ in points),
            "longitude": ",".join(str(lng) for _, lng in points),
            "hourly": hourly_variables or self._hourly_variables(),
            "start_date": start_date,
            "end_date": end_date,
            "wind_speed_unit": "kmh",
            "timezone": "Europe/Paris",
        }
        logger.info(
            "open_meteo_request",
            extra={
                "lat": points[0][0],
                "lng": points[0][1],
                "locations": len(points),
                "start_date": start_date,
                "end_date": end_date,
            },
        )

        async with self._client or httpx.AsyncClient() as client:
            response = await client.get(BASE_URL, params=params, timeout=timeout)
            response.raise_for_status()
            data = response.json()

        raw_locations = data if isinstance(data, list) else [data]
        if len(raw_locations) != len(points):
            raise ValueError(
                f"Open-Meteo a renvoyé {len(raw_locations)} mailles pour {len(points)} points"
            )
        payloads: list[_LocationPayload] = []
        for raw in raw_locations:
            if not isinstance(raw, dict) or not isinstance(raw.get("hourly"), dict):
                raise ValueError("Réponse Open-Meteo sans bloc hourly")
            payloads.append(_LocationPayload(elevation=raw.get("elevation"), hourly=raw["hourly"]))
        return payloads

    @staticmethod
    def _elevation_m(elevation: object) -> float:
        """Altitude DEM 90 m du point (m) : requise pour écarter les niveaux souterrains."""
        if isinstance(elevation, bool) or not isinstance(elevation, int | float):
            raise WeatherDataIncompleteError("elevation")
        return float(elevation)

    @staticmethod
    def _weather_from_hourly(
        hourly: HourlyPayload, date: str, index: int, elevation_m: float
    ) -> WeatherData:
        """Normalise les vecteurs horaires Open-Meteo pour une cellule donnée.

        `elevation_m` est l'altitude DEM du point : les niveaux situés sous elle + 50 m sont
        écartés (extrapolation du modèle).
        """

        def value(name: str) -> float:
            values = hourly.get(name)
            if values is None or index >= len(values):
                raise WeatherDataIncompleteError(name)
            raw_value = values[index]
            if isinstance(raw_value, bool) or not isinstance(raw_value, int | float):
                raise WeatherDataIncompleteError(name)
            return float(raw_value)

        def optional_value(name: str) -> float | None:
            """Champ informatif (jamais lu par le score) : absent ou null donne None."""
            try:
                return value(name)
            except WeatherDataIncompleteError:
                return None

        pressure_levels: list[PressureLevelData] = []
        for p in PRESSURE_LEVELS:
            try:
                geo_height = value(f"geopotential_height_{p}hPa")
            except WeatherDataIncompleteError:
                if p in OPTIONAL_PRESSURE_LEVELS:
                    continue
                raise
            if p in OPTIONAL_PRESSURE_LEVELS and not isfinite(geo_height):
                continue
            if is_underground(geo_height, elevation_m):
                continue
            try:
                temp_c = value(f"temperature_{p}hPa")
                rh = value(f"relative_humidity_{p}hPa")
                if p in OPTIONAL_PRESSURE_LEVELS and (not isfinite(temp_c) or not isfinite(rh)):
                    continue
                dew_point = dew_point_magnus(temp_c, rh)
            except ValueError:
                if p in OPTIONAL_PRESSURE_LEVELS:
                    continue
                raise WeatherDataIncompleteError(f"relative_humidity_{p}hPa") from None
            except WeatherDataIncompleteError:
                if p in OPTIONAL_PRESSURE_LEVELS:
                    continue
                raise
            pressure_levels.append(
                PressureLevelData(
                    pressure_hpa=p,
                    altitude_m=int(geo_height),
                    temperature_c=temp_c,
                    relative_humidity=rh,
                    dew_point_spread=temp_c - dew_point,
                )
            )

        temperature_2m = value("temperature_2m")
        humidity_2m = value("relative_humidity_2m")
        try:
            dew_point_2m = dew_point_magnus(temperature_2m, humidity_2m)
        except ValueError:
            raise WeatherDataIncompleteError("relative_humidity_2m") from None

        return WeatherData(
            cloud_base=_estimate_cloud_base_skewt(pressure_levels),
            humidity=humidity_2m,
            wind_speed=value("wind_speed_10m"),
            temperature_2m=temperature_2m,
            temperature_850hpa=value("temperature_850hPa"),
            temperature_925hpa=value("temperature_925hPa"),
            pressure=value("surface_pressure"),
            pressure_msl=value("pressure_msl"),
            dew_point_2m=dew_point_2m,
            cloud_cover_low=value("cloud_cover_low"),
            month=date_type.fromisoformat(date).month,
            pressure_levels=pressure_levels,
            cloud_cover=optional_value("cloud_cover"),
        )

    @classmethod
    def _cell(
        cls,
        payload: _LocationPayload,
        indexes: dict[tuple[str, int], int],
        date: str,
        hour: int,
    ) -> WeatherData | UnavailableWeather:
        """Cellule d'un point : donnée complète ou UnavailableWeather(champ manquant)."""
        try:
            index = indexes.get((date, hour))
            if index is None:
                raise WeatherDataIncompleteError("time")
            elevation_m = cls._elevation_m(payload.elevation)
            return cls._weather_from_hourly(payload.hourly, date, index, elevation_m)
        except WeatherDataIncompleteError as exc:
            logger.warning(
                "weather_cell_incomplete",
                extra={"date": date, "hour": hour, "field": exc.field},
            )
            return UnavailableWeather(missing_field=exc.field)

    @staticmethod
    def _hourly_indexes(hourly: HourlyPayload) -> dict[tuple[str, int], int]:
        """Indexe les valeurs par date et heure locales retournées par Open-Meteo."""
        timestamps = hourly.get("time")
        if timestamps is None:
            raise ValueError("Horodatages Open-Meteo absents")

        indexes: dict[tuple[str, int], int] = {}
        for index, timestamp in enumerate(timestamps):
            if not isinstance(timestamp, str):
                # Horodatage null : seule la cellule concernée deviendra indisponible ("time").
                continue
            local_datetime = datetime.fromisoformat(timestamp)
            indexes.setdefault((local_datetime.date().isoformat(), local_datetime.hour), index)
        return indexes

    async def get_forecast(self, lat: float, lng: float, date: str, hour: int = 6) -> WeatherData:
        """Retourne la prévision normalisée d'une heure, repérée par son horodatage local.

        L'index n'est jamais l'heure elle-même : un jour de changement d'heure compte 23 ou
        25 valeurs. Une heure absente des horodatages lève WeatherDataIncompleteError("time").
        """
        (payload,) = await self._get_location_payloads([(lat, lng)], date, date)
        index = self._hourly_indexes(payload.hourly).get((date, hour))
        if index is None:
            raise WeatherDataIncompleteError("time")
        return self._weather_from_hourly(
            payload.hourly, date, index, self._elevation_m(payload.elevation)
        )

    async def get_week_forecast(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, WeatherData | UnavailableWeather]]:
        """Retourne les heures utiles de sept jours depuis une seule réponse Open-Meteo.

        Une cellule dont une donnée critique manque devient UnavailableWeather : elle
        n'invalide ni la semaine ni les autres cellules.
        """
        days = self._week_days(start_date)
        (payload,) = await self._get_location_payloads([(lat, lng)], start_date, days[-1])
        indexes = self._hourly_indexes(payload.hourly)
        return {
            day: {hour: self._cell(payload, indexes, day, hour) for hour in hours} for day in days
        }

    async def get_low_cloud_cover(
        self,
        points: Sequence[AreaPoint],
        start_date: str,
        end_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, list[float | UnavailableWeather]]]:
        """Récupère uniquement la couverture basse, groupée pour toutes les mailles."""
        if not points:
            return {}
        payloads = await self._get_location_payloads(
            [(point.lat, point.lng) for point in points],
            start_date,
            end_date,
            timeout=REQUEST_TIMEOUT_S,
            hourly_variables=LOW_CLOUD_HOURLY_VARIABLES,
        )
        days = self._week_days(start_date)
        requested_days = [day for day in days if day <= end_date]
        result: dict[str, dict[int, list[float | UnavailableWeather]]] = {}
        for day in requested_days:
            result[day] = {}
            for hour in hours:
                values: list[float | UnavailableWeather] = []
                for payload in payloads:
                    try:
                        index = self._hourly_indexes(payload.hourly).get((day, hour))
                        raw_values = payload.hourly.get("cloud_cover_low")
                        if raw_values is None or index is None:
                            raise WeatherDataIncompleteError("cloud_cover_low")
                        value = raw_values[index]
                        if isinstance(value, bool) or not isinstance(value, int | float):
                            raise WeatherDataIncompleteError("cloud_cover_low")
                        values.append(float(value))
                    except (IndexError, WeatherDataIncompleteError, ValueError):
                        values.append(UnavailableWeather(missing_field="cloud_cover_low"))
                result[day][hour] = values
        return result

    @staticmethod
    def _week_days(start_date: str) -> list[str]:
        first_day = date_type.fromisoformat(start_date)
        return [(first_day + timedelta(days=offset)).isoformat() for offset in range(7)]

    @classmethod
    def _usable_area(
        cls,
        coordinates: Sequence[tuple[float, float]],
        payloads: list[_LocationPayload],
        strict: bool = False,
    ) -> tuple[list[AreaPoint], list[_LocationPayload]]:
        """Points de la zone avec l'altitude DEM de la réponse, et leurs réponses alignées.

        L'altitude du sommet est requise (filtre de ses niveaux) : absente, la zone lève
        WeatherDataIncompleteError("elevation"). Une maille de l'anneau sans altitude
        exploitable est écartée : elle ne peut ni filtrer ses niveaux ni concourir à la vallée,
        et les autres mailles suffisent. En mode `strict` (paire sommet + vallée), aucune maille
        n'est écartée : la vallée est déjà choisie, son altitude manquante lève l'erreur.
        """
        points: list[AreaPoint] = []
        kept: list[_LocationPayload] = []
        for position, ((point_lat, point_lng), payload) in enumerate(
            zip(coordinates, payloads, strict=True)
        ):
            try:
                elevation_m = cls._elevation_m(payload.elevation)
            except WeatherDataIncompleteError:
                if strict or position == 0:
                    raise
                logger.warning(
                    "area_point_without_elevation",
                    extra={"lat": point_lat, "lng": point_lng, "position": position},
                )
                continue
            points.append(AreaPoint(lat=point_lat, lng=point_lng, elevation_m=elevation_m))
            kept.append(payload)
        return points, kept

    @staticmethod
    def _area_coordinates(
        lat: float, lng: float, valley: AreaPoint | None = None
    ) -> list[tuple[float, float]]:
        """Sommet + anneau, ou seulement sommet + vallée connue (un point si c'est le sommet)."""
        if valley is None:
            return [(lat, lng), *ring_points(lat, lng)]
        if (valley.lat, valley.lng) == (lat, lng):
            return [(lat, lng)]
        return [(lat, lng), (valley.lat, valley.lng)]

    async def _area_payloads(
        self,
        lat: float,
        lng: float,
        start_date: str,
        end_date: str,
        valley: AreaPoint | None,
    ) -> tuple[list[AreaPoint], list[_LocationPayload]]:
        """Points et réponses de la zone ; avec `valley`, toujours [sommet, vallée] (indice 1).

        Quand la vallée est le sommet lui-même, un seul point est demandé et dupliqué : l'appelant
        lit toujours la vallée à l'indice 1.
        """
        coordinates = self._area_coordinates(lat, lng, valley)
        payloads = await self._get_location_payloads(
            coordinates, start_date, end_date, timeout=AREA_REQUEST_TIMEOUT_S
        )
        points, payloads = self._usable_area(coordinates, payloads, strict=valley is not None)
        if valley is not None and len(points) == 1:
            points = [points[0], points[0]]
            payloads = [payloads[0], payloads[0]]
        return points, payloads

    async def get_forecast_area(
        self,
        lat: float,
        lng: float,
        date: str,
        hour: int = 6,
        valley: AreaPoint | None = None,
    ) -> ForecastArea:
        """Une heure pour le sommet et l'anneau de 8 points à 8 km, en un seul appel.

        L'altitude du sommet est requise : sans elle, WeatherDataIncompleteError("elevation").
        Une maille de l'anneau sans altitude est écartée de la zone. Une maille dont une autre
        donnée critique manque devient UnavailableWeather.

        Avec `valley` (vallée déjà connue), seuls le sommet et la vallée sont interrogés ; les
        points renvoyés sont [sommet, vallée] et toute altitude manquante lève l'erreur.
        """
        points, payloads = await self._area_payloads(lat, lng, date, date, valley)
        weather = [
            self._cell(payload, self._hourly_indexes(payload.hourly), date, hour)
            for payload in payloads
        ]
        return ForecastArea(points=points, weather=weather)

    async def get_week_forecast_area(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
        valley: AreaPoint | None = None,
    ) -> WeekForecastArea:
        """Les heures utiles de sept jours pour toute la zone, depuis une seule réponse.

        Même règle `valley` que get_forecast_area.
        """
        days = self._week_days(start_date)
        points, payloads = await self._area_payloads(lat, lng, start_date, days[-1], valley)
        all_indexes = [self._hourly_indexes(payload.hourly) for payload in payloads]
        cells = {
            day: {
                hour: [
                    self._cell(payload, indexes, day, hour)
                    for payload, indexes in zip(payloads, all_indexes, strict=True)
                ]
                for hour in hours
            }
            for day in days
        }
        return WeekForecastArea(points=points, cells=cells)
