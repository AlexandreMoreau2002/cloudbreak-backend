"""
Copie FIGÉE de l'algorithme de score V0 (avant l'Epic 11), pour le banc de recette uniquement.

Origine : branche `develop` du backend, au 2026-12-07 (ce qui tourne en production) :
  - app/domain/score.py             -> calculate_v0_score
  - app/domain/score_components.py  -> composantes, poids, plafonds
  - app/services/weather_providers/open_meteo.py -> v0_weather_from_hourly (extraction d'un point)

Ce module est autonome : il n'importe rien de `app/` et rien de V0 ne doit revenir dans `app/`.
Ne PAS le « mettre à jour » avec la formule V1 : sa raison d'être est de rester la V0.

Particularités V0 conservées :
  - un seul point, le sommet ; humidité, vent, pression, nuages bas lus au sommet ;
  - 4 niveaux de pression (925, 850, 800, 700 hPa), sans écarter les niveaux souterrains
    (une maille de sommet de 1 862 m extrapole le 925 hPa sous le sol : c'est le défaut V0) ;
  - base des nuages = premier niveau saturé (HR >= 88 % et T - Td < 2 °C), sentinelle 5000 sans
    niveau saturé ;
  - valeurs de repli quand une variable est absente (le défaut « faux 0 » de la V0).

Écart avec la V0 réelle : Open-Meteo fournissait `dew_point_{p}hPa` ; les relevés rejoués ici ne
l'ont pas, T - Td est calculé par la formule de Magnus (écart <= 0,13 °C mesuré en 11.3).
La table `tests/fixtures/score_v0_golden.json` vérifie que la formule ci-dessous reproduit la V0.
"""

import math
from typing import Literal
from dataclasses import dataclass, field

V0Verdict = Literal["none", "low", "medium", "high"]

PRESSURE_LEVELS = (925, 850, 800, 700)
CLOUD_RH_THRESHOLD = 88.0
CLOUD_DEWPOINT_SPREAD_MAX = 2.0
CLEAR_SKY_CLOUD_BASE = 5000

CLOUD_COVER_LOW_BLOCKING_THRESHOLD = 45.0
CLOUD_BASE_OPTIMAL_MARGIN = 200
CLOUD_BASE_MAX_MARGIN = 500
HUMIDITY_MAX = 95.0
HUMIDITY_MIN = 60.0
WIND_MIN = 5.0
WIND_MAX = 30.0
INVERSION_STRONG = 5.0
INVERSION_ABSENT = -3.0
PRESSURE_HIGH = 1025.0
PRESSURE_LOW = 1010.0

WEIGHT_CLOUD_BASE = 0.35
WEIGHT_HUMIDITY = 0.20
WEIGHT_WIND = 0.15
WEIGHT_INVERSION = 0.20
WEIGHT_PRESSURE = 0.10

HIGH_MIN_LOW_CLOUD_COVER = 55.0
HIGH_MIN_MARGIN_BELOW_SUMMIT = 150
NO_INVERSION_SCORE_FACTOR = 0.55
HIGH_CLOUD_BASE_SCORE_FACTOR = 0.78
LOW_CLOUD_COVER_SCORE_FACTOR = 0.82
STRONG_WIND_SCORE_FACTOR = 0.6
NO_INVERSION_SCORE_CAP = 39
HIGH_CLOUD_BASE_SCORE_CAP = 55
LOW_CLOUD_COVER_SCORE_CAP = 55
STRONG_WIND_SCORE_CAP = 39


@dataclass
class V0Level:
    altitude_m: int
    relative_humidity: float
    dew_point_spread: float


@dataclass
class V0Weather:
    cloud_base: int
    humidity: float
    wind_speed: float
    temperature_850hpa: float
    temperature_925hpa: float
    pressure: float
    cloud_cover_low: float
    levels: list[V0Level] = field(default_factory=list)


@dataclass(frozen=True)
class V0Result:
    score: int
    verdict: V0Verdict
    cloud_base: int


def _magnus_spread(temperature_c: float, relative_humidity: float) -> float:
    """T - Td (°C) par la formule de Magnus (Sonntag 1990)."""
    rh = max(relative_humidity, 0.01)
    gamma = math.log(rh / 100.0) + 17.62 * temperature_c / (243.12 + temperature_c)
    dew_point = 243.12 * gamma / (17.62 - gamma)
    return temperature_c - dew_point


def estimate_cloud_base(levels: list[V0Level]) -> int:
    """Premier niveau saturé en montant, sinon la sentinelle 5000 (ciel clair en V0)."""
    for level in sorted(levels, key=lambda lv: lv.altitude_m):
        if (
            level.relative_humidity >= CLOUD_RH_THRESHOLD
            and level.dew_point_spread < CLOUD_DEWPOINT_SPREAD_MAX
        ):
            return level.altitude_m
    return CLEAR_SKY_CLOUD_BASE


def v0_weather_from_hourly(hourly: dict[str, list[object]], index: int) -> V0Weather:
    """Extrait la météo V0 d'un point (le sommet) à l'indice horaire donné.

    Une variable absente de la réponse prend la valeur de repli V0 ; une valeur non numérique
    (null) lève ValueError, comme la V0.
    """

    def value(name: str, fallback: float) -> float:
        values = hourly.get(name)
        if values is None or index >= len(values):
            return fallback
        raw = values[index]
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            raise ValueError(f"Valeur météo invalide pour {name}")
        return float(raw)

    levels = []
    for pressure in PRESSURE_LEVELS:
        temperature = value(f"temperature_{pressure}hPa", 0.0)
        humidity = value(f"relative_humidity_{pressure}hPa", 0.0)
        levels.append(
            V0Level(
                altitude_m=int(value(f"geopotential_height_{pressure}hPa", 0.0)),
                relative_humidity=humidity,
                dew_point_spread=_magnus_spread(temperature, humidity),
            )
        )
    return V0Weather(
        cloud_base=estimate_cloud_base(levels),
        humidity=value("relative_humidity_2m", 70.0),
        wind_speed=value("wind_speed_10m", 15.0),
        temperature_850hpa=value("temperature_850hPa", 8.0),
        temperature_925hpa=value("temperature_925hPa", 5.0),
        pressure=value("surface_pressure", 1013.0),
        cloud_cover_low=value("cloud_cover_low", 0.0),
        levels=levels,
    )


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _cloud_base_component(cloud_base: int, peak_altitude: int) -> float:
    optimal = peak_altitude - CLOUD_BASE_OPTIMAL_MARGIN
    maximum = peak_altitude + CLOUD_BASE_MAX_MARGIN
    if cloud_base <= optimal:
        return 1.0
    if cloud_base >= maximum:
        return 0.0
    return 1.0 - (cloud_base - optimal) / (maximum - optimal)


def _wind_component(wind_speed: float) -> float:
    if wind_speed <= WIND_MIN:
        return 1.0
    if wind_speed >= WIND_MAX:
        return 0.0
    return 1.0 - (wind_speed - WIND_MIN) / (WIND_MAX - WIND_MIN)


def _apply_caps(raw_score: int, weather: V0Weather, peak_altitude: int) -> int:
    capped = raw_score
    if weather.temperature_850hpa <= weather.temperature_925hpa:
        capped = min(
            capped, min(NO_INVERSION_SCORE_CAP, int(round(raw_score * NO_INVERSION_SCORE_FACTOR)))
        )
    if weather.cloud_base > peak_altitude - HIGH_MIN_MARGIN_BELOW_SUMMIT:
        capped = min(
            capped,
            min(HIGH_CLOUD_BASE_SCORE_CAP, int(round(raw_score * HIGH_CLOUD_BASE_SCORE_FACTOR))),
        )
    if weather.cloud_cover_low < HIGH_MIN_LOW_CLOUD_COVER:
        capped = min(
            capped,
            min(LOW_CLOUD_COVER_SCORE_CAP, int(round(raw_score * LOW_CLOUD_COVER_SCORE_FACTOR))),
        )
    if weather.wind_speed >= 20.0:
        capped = min(
            capped, min(STRONG_WIND_SCORE_CAP, int(round(raw_score * STRONG_WIND_SCORE_FACTOR)))
        )
    return max(0, capped)


def calculate_v0_score(weather: V0Weather, peak_altitude: int) -> V0Result:
    """Score V0 : deux conditions bloquantes puis cinq composantes pondérées et quatre plafonds."""
    if weather.cloud_base >= peak_altitude:
        return V0Result(score=0, verdict="none", cloud_base=weather.cloud_base)
    if weather.cloud_cover_low < CLOUD_COVER_LOW_BLOCKING_THRESHOLD:
        return V0Result(score=0, verdict="none", cloud_base=weather.cloud_base)

    cloud_base = _cloud_base_component(weather.cloud_base, peak_altitude)
    humidity = _clamp((weather.humidity - HUMIDITY_MIN) / (HUMIDITY_MAX - HUMIDITY_MIN))
    wind = _wind_component(weather.wind_speed)
    delta = weather.temperature_850hpa - weather.temperature_925hpa
    inversion = _clamp((delta - INVERSION_ABSENT) / (INVERSION_STRONG - INVERSION_ABSENT))
    pressure = _clamp((weather.pressure - PRESSURE_LOW) / (PRESSURE_HIGH - PRESSURE_LOW))

    raw = (
        WEIGHT_CLOUD_BASE * cloud_base
        + WEIGHT_HUMIDITY * humidity
        + WEIGHT_WIND * wind
        + WEIGHT_INVERSION * inversion
        + WEIGHT_PRESSURE * pressure
    )
    score = _apply_caps(int(round(min(1.0, raw) * 100)), weather, peak_altitude)

    if (
        score >= 70
        and weather.temperature_850hpa > weather.temperature_925hpa
        and weather.cloud_base <= peak_altitude - HIGH_MIN_MARGIN_BELOW_SUMMIT
        and weather.cloud_cover_low >= HIGH_MIN_LOW_CLOUD_COVER
    ):
        verdict: V0Verdict = "high"
    elif score >= 40:
        verdict = "medium"
    else:
        verdict = "low"
    return V0Result(score=score, verdict=verdict, cloud_base=weather.cloud_base)
