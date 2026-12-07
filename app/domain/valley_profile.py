"""
Fonctions pures du profil de vallée (story 11.3, décisions D3 et plan Epic 11).

Aucune I/O : le provider récupère les données, le service choisit la vallée, ce module calcule.

- ring_points      : anneau de 8 points à 8 km autour du sommet (D3)
- dew_point_magnus : point de rosée depuis T et HR (formule de Magnus, Sonntag 1990)
- is_underground   : un niveau de pression situé sous le sol de la maille n'est pas une mesure
- select_valley    : la maille la plus basse de la zone sert de vallée

Pourquoi Magnus plutôt que la variable `dew_point_{p}hPa` d'Open-Meteo : Open-Meteo pondère un
appel par (lieux × variables / 10) ; huit variables de moins par appel économisent environ 20 %
du quota d'un appel de zone. Sur le relevé du 6/12/2026 l'écart avec le point de rosée fourni
est au plus de 0,13 °C (arrondi de l'humidité à l'entier), loin du seuil T - Td < 2 °C.
"""

import math
from collections.abc import Sequence

from app.domain.weather_types import AreaPoint

# Anneau de la zone (D3) : 8 points à 8 km, du nord puis tous les 45 degrés.
RING_POINT_COUNT = 8
RING_RADIUS_KM = 8.0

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
