"""
Fonctions pures du profil de vallée (story 11.3, décisions D3 et plan Epic 11).

Aucune I/O : le provider récupère les données, le service choisit la vallée, ce module calcule.

- ring_points      : anneau de 8 points à 8 km autour du sommet (D3)
- dew_point_magnus : point de rosée depuis T et HR (formule de Magnus, Sonntag 1990)
- is_underground   : un niveau de pression situé sous le sol de la maille n'est pas une mesure
- select_valley    : la maille la plus basse de la zone, repère V1 et repli
- low_cell_indices : mailles de l'anneau assez basses pour représenter un bassin
- choose_valley    : choix multi-mailles de la vallée et couverture représentative
- effective_valley : profil de la maille choisie avec la couverture de zone

Pourquoi Magnus plutôt que la variable `dew_point_{p}hPa` d'Open-Meteo : Open-Meteo pondère un
appel par (lieux × variables / 10) ; huit variables de moins par appel économisent environ 20 %
du quota d'un appel de zone. Sur le relevé du 6/12/2026 l'écart avec le point de rosée fourni
est au plus de 0,13 °C (arrondi de l'humidité à l'entier), loin du seuil T - Td < 2 °C.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.domain.score_components import CLOUD_COVER_LOW_BLOCKING_THRESHOLD
from app.domain.weather_types import AreaPoint, UnavailableWeather, WeatherData

# Anneau de la zone (D3) : 8 points à 8 km, du nord puis tous les 45 degrés.
RING_POINT_COUNT = 8
RING_RADIUS_KM = 8.0

# Une maille à moins de 600 m sous le sommet est sur la pente, pas dans le bassin : pour que le
# sommet voie une mer, le haut de couche doit être au moins 150 m sous lui (marge D4) et la couche
# doit avoir une épaisseur résolue par les niveaux de pression (environ 450 m entre 900 et 850 hPa).
# Ce seuil est celui de l'étude Epic 12 (variantes R1, R2, CF8).
LOW_CELL_MIN_DROP_M = 600
MIN_COVERED_LOW_CELLS = 2

# Un niveau de pression est exploitable seulement s'il est au moins 50 m au-dessus du sol de la
# maille : en dessous, le modèle l'extrapole (humidité et température fictives).
UNDERGROUND_MARGIN_M = 50

# Kilomètres par degré de latitude (sphère de 6 371,0088 km), pour projeter l'anneau.
_KM_PER_DEGREE = 111.1949
_COORDINATE_DECIMALS = 4  # ~11 m : clés de cache et URL stables

# Constantes de Magnus (Sonntag 1990, valables de -45 à 60 °C).
_MAGNUS_A = 17.62
_MAGNUS_B = 243.12
# Garde numérique : ln(0) n'existe pas. Une humidité relative de 0 % (arrondie à l'entier par le
# fournisseur) signifie « air extrêmement sec » : le point de rosée est alors très bas, ce qui
# est le résultat physiquement correct, pas une valeur de remplacement.
_MIN_RELATIVE_HUMIDITY = 0.01


def ring_points(
    lat: float,
    lng: float,
    radius_km: float = RING_RADIUS_KM,
    count: int = RING_POINT_COUNT,
) -> list[tuple[float, float]]:
    """Points répartis régulièrement sur un cercle autour du sommet, premier point au nord.

    Projection locale (sphère) : exacte à mieux que 0,1 % pour 8 km. Coordonnées arrondies à
    4 décimales ; longitude ramenée dans [-180, 180].
    """
    if count < 1:
        raise ValueError("count doit être >= 1")
    if radius_km <= 0:
        raise ValueError("radius_km doit être > 0")

    delta_lat = radius_km / _KM_PER_DEGREE
    delta_lng = radius_km / (_KM_PER_DEGREE * math.cos(math.radians(lat)))
    points: list[tuple[float, float]] = []
    for index in range(count):
        bearing = math.radians(index * 360.0 / count)
        point_lat = lat + delta_lat * math.cos(bearing)
        point_lng = lng + delta_lng * math.sin(bearing)
        point_lng = (point_lng + 180.0) % 360.0 - 180.0
        points.append(
            (round(point_lat, _COORDINATE_DECIMALS), round(point_lng, _COORDINATE_DECIMALS))
        )
    return points


def dew_point_magnus(temp_c: float, relative_humidity: float) -> float:
    """Point de rosée (°C) depuis la température (°C) et l'humidité relative (0-100 %).

    Lève ValueError si l'entrée n'est pas finie ou si l'humidité sort de [0, 100].
    """
    if not (math.isfinite(temp_c) and math.isfinite(relative_humidity)):
        raise ValueError("température et humidité doivent être finies")
    if not 0.0 <= relative_humidity <= 100.0:
        raise ValueError("humidité relative hors de [0, 100]")

    gamma = math.log(max(relative_humidity, _MIN_RELATIVE_HUMIDITY) / 100.0) + (
        _MAGNUS_A * temp_c / (_MAGNUS_B + temp_c)
    )
    return _MAGNUS_B * gamma / (_MAGNUS_A - gamma)


def is_underground(altitude_m: float, elevation_m: float) -> bool:
    """Vrai si le niveau (altitude MSL) est sous le sol de la maille + UNDERGROUND_MARGIN_M."""
    return altitude_m < elevation_m + UNDERGROUND_MARGIN_M


def select_valley(points: Sequence[AreaPoint]) -> int:
    """Indice de la maille la plus basse ; en cas d'égalité, la première dans l'ordre fourni.

    Le sommet (indice 0) est candidat : s'il est la maille la plus basse (sommet isolé en
    plaine), il est sa propre vallée.
    """
    if not points:
        raise ValueError("la zone ne contient aucun point")
    return min(range(len(points)), key=lambda index: points[index].elevation_m)


@dataclass(frozen=True)
class ValleyChoice:
    """Décision multi-mailles de la vallée, avec sa couverture représentative."""

    index: int
    low_indices: tuple[int, ...]
    required: int
    covered: int
    cloud_cover_low: float


def low_cell_indices(points: Sequence[AreaPoint]) -> list[int]:
    """Retourne les mailles de l'anneau situées strictement 600 m sous le sommet."""
    if not points:
        raise ValueError("la zone ne contient aucun point")
    summit_elevation = points[0].elevation_m
    return [
        index
        for index, point in enumerate(points[1:], start=1)
        if point.elevation_m < summit_elevation - LOW_CELL_MIN_DROP_M
    ]


def choose_valley(
    points: Sequence[AreaPoint],
    weather: Sequence[WeatherData | UnavailableWeather],
) -> ValleyChoice | UnavailableWeather:
    """Choisit la vallée effective depuis le relief et les mailles météo disponibles.

    La couverture retenue est la `required`-ième plus forte couverture des mailles basses
    disponibles : elle représente le niveau garanti par au moins `required` mailles.
    """
    covers = [
        selected.cloud_cover_low if isinstance(selected, WeatherData) else None
        for selected in weather
    ]
    choice = choose_valley_from_covers(points, covers)
    if choice is not None:
        return choice

    low_indices = low_cell_indices(points)
    unavailable_index = low_indices[0] if low_indices else select_valley(points)
    unavailable = weather[unavailable_index]
    if isinstance(unavailable, UnavailableWeather):
        return unavailable
    return UnavailableWeather("cloud_cover_low")


def choose_valley_from_covers(
    points: Sequence[AreaPoint],
    covers: Sequence[float | None],
) -> ValleyChoice | None:
    """Choisit la vallée et sa couverture représentative depuis des couvertures seules."""
    low_indices = low_cell_indices(points)
    if not low_indices:
        index = select_valley(points)
        cover = covers[index]
        if cover is None:
            return None
        covered = int(cover >= CLOUD_COVER_LOW_BLOCKING_THRESHOLD)
        return ValleyChoice(index, (), 1, covered, cover)

    available_covers: dict[int, float] = {}
    for index in low_indices:
        cover = covers[index]
        if cover is not None:
            available_covers[index] = cover
    if not available_covers:
        return None

    available = list(available_covers)
    required = min(MIN_COVERED_LOW_CELLS, len(available))
    coverages = sorted(available_covers.values(), reverse=True)
    covered = sum(
        cover >= CLOUD_COVER_LOW_BLOCKING_THRESHOLD for cover in available_covers.values()
    )
    lowest_index = min(available, key=lambda candidate: (points[candidate].elevation_m, candidate))
    second_highest_coverage = coverages[required - 1]
    cover = available_covers[lowest_index]
    return ValleyChoice(
        lowest_index,
        tuple(low_indices),
        required,
        covered,
        max(cover, second_highest_coverage),
    )


def effective_valley(
    choice: ValleyChoice,
    weather: Sequence[WeatherData | UnavailableWeather],
) -> WeatherData:
    """Retourne le profil choisi avec les nuages bas représentatifs de toute la zone.

    C'est ce `WeatherData` que `calculate_score` reçoit comme `valley` : G1, les plafonds,
    `high`, `score_context` et `clear_sky` lisent donc tous la même valeur de zone, tandis que
    le profil, la température, le vent, l'humidité et la pression restent ceux de la maille
    effectivement choisie.
    """
    selected = weather[choice.index]
    if not isinstance(selected, WeatherData):
        raise ValueError("la maille choisie n'a pas de profil complet")
    return replace(selected, cloud_cover_low=choice.cloud_cover_low)
