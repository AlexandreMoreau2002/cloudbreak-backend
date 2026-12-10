"""
Couche nuageuse basse de la vallée (story 11.4, décisions D4 et D7).

Fonctions pures, sans I/O. Le score ne regarde plus la base des nuages « au sommet » : il lit le
profil de la VALLÉE (maille la plus basse de la zone, story 11.3) et se demande si le sommet
émerge de la couche basse qui s'y est formée.

- is_saturated    : un niveau est saturé si HR >= 88 % ET T - Td < 2 °C (critères Skew-T)
- detect_low_layer: base et haut de la couche, depuis les niveaux saturés contigus ; sans niveau
                    saturé, règle du brouillard au sol (T - Td < 1 °C, HR > 95 %, vent < 10 km/h)
- summit_in_cloud : le sommet est dans le nuage si les nuages bas de sa maille atteignent 30 %
- summit_emerges  : le sommet émerge si le haut de couche est au moins 150 m sous lui ET s'il
                    n'est pas dans le nuage

Story 12.2 — haut de couche interpolé : entre le dernier niveau saturé et le premier niveau non
saturé, HR et T - Td varient linéairement avec l'altitude (géopotentiel) ; le haut est le point
où l'un des deux critères Skew-T cesse d'être vrai. Avant, c'était l'altitude du premier niveau
non saturé, un majorant qui pouvait dépasser le vrai haut de 450 m (900 → 850 hPa). Une couche
saturée jusqu'au dernier niveau du profil est « unbounded » : son haut est inconnu, on ne
suppose rien (le sommet est considéré pris). Le brouillard au sol n'a ni base ni haut mesurés.

Story 12.2 — sommet à sa vraie altitude : les variantes ont été mesurées, mais la règle retenue
conserve la couverture nuageuse basse de la maille du sommet (ancien critère D1, < 30 %). Cette
maille est lue sur un relief lissé souvent 100 à 500 m sous le sommet réel ; elle reste donc un
signal de la couche que le sommet domine, sans inventer un profil au-dessus de son propre sol.
"""

from dataclasses import dataclass
from typing import Literal

from app.domain.weather_types import PressureLevelData, WeatherData

# Critères Skew-T d'un niveau saturé (inchangés depuis la story 11.1).
CLOUD_RH_THRESHOLD = 88.0  # humidité relative minimale (%)
CLOUD_DEWPOINT_SPREAD_MAX = 2.0  # T - Td maximal (°C)

# D4 : le sommet émerge si le haut de couche est au moins 150 m sous lui et si les nuages bas de
# sa maille restent sous 30 %.
EMERGENCE_MARGIN_M = 150

# D7 : brouillard / stratus au sol en vallée (sans niveau saturé dans le profil).
FOG_DEWPOINT_SPREAD_MAX = 1.0  # T - Td 2 m < 1 °C
FOG_HUMIDITY_MIN = 95.0  # HR 2 m > 95 %
FOG_WIND_MAX_KMH = 10.0  # vent 10 m < 10 km/h : un vent fort lève le brouillard
SUMMIT_CLOUD_COVER_MAX = 30.0

LayerKind = Literal["levels", "ground_fog", "unbounded"]


@dataclass(frozen=True)
class LowLayer:
    """Couche basse de la vallée.

    kind        : "levels" (base et haut mesurés), "ground_fog" (règle D7, ni base ni haut) ou
                  "unbounded" (saturée jusqu'au dernier niveau : haut inconnu)
    base_m      : altitude MSL du premier niveau saturé (None pour ground_fog)
    top_m       : altitude MSL interpolée où le profil cesse d'être saturé, entre le dernier
                  niveau saturé et le premier non saturé (None si inconnu)
    inversion_c : T(niveau supérieur) - T(dernier niveau saturé), °C ; pour ground_fog,
                  T(850 hPa) - T(2 m) ; None si aucun niveau au-dessus
    """

    kind: LayerKind
    base_m: int | None
    top_m: int | None
    inversion_c: float | None


def is_saturated(level: PressureLevelData) -> bool:
    """Niveau saturé : HR >= 88 % ET T - Td < 2 °C."""
    return (
        level.relative_humidity >= CLOUD_RH_THRESHOLD
        and level.dew_point_spread < CLOUD_DEWPOINT_SPREAD_MAX
    )


def _is_ground_fog(valley: WeatherData) -> bool:
    return (
        valley.temperature_2m - valley.dew_point_2m < FOG_DEWPOINT_SPREAD_MAX
        and valley.humidity > FOG_HUMIDITY_MIN
        and valley.wind_speed < FOG_WIND_MAX_KMH
    )


def _layer_top_m(last_saturated: PressureLevelData, first_clear: PressureLevelData) -> int:
    """Haut de couche interpolé (story 12.2) : là où le profil cesse d'être saturé.

    Entre les deux niveaux, HR et T - Td varient linéairement avec l'altitude. Le haut est le
    premier point où HR passe sous 88 % ou T - Td atteint 2 °C. `first_clear` n'est pas saturé :
    au moins un des deux critères y tombe, donc la fraction est entre 0 et 1, et chaque
    dénominateur est strictement positif.
    """
    fractions = [1.0]
    if first_clear.relative_humidity < CLOUD_RH_THRESHOLD:
        fractions.append(
            (last_saturated.relative_humidity - CLOUD_RH_THRESHOLD)
            / (last_saturated.relative_humidity - first_clear.relative_humidity)
        )
    if first_clear.dew_point_spread >= CLOUD_DEWPOINT_SPREAD_MAX:
        fractions.append(
            (CLOUD_DEWPOINT_SPREAD_MAX - last_saturated.dew_point_spread)
            / (first_clear.dew_point_spread - last_saturated.dew_point_spread)
        )
    span = first_clear.altitude_m - last_saturated.altitude_m
    return int(round(last_saturated.altitude_m + min(fractions) * span))


def _inversion_above(levels: list[PressureLevelData], last_saturated: int) -> float:
    """Température du niveau supérieur moins celle du dernier niveau saturé.

    Niveau supérieur : 850 hPa s'il est au-dessus de la couche, sinon le premier niveau
    au-dessus. L'appelant garantit qu'il existe au moins un niveau au-dessus (sinon la couche
    est « unbounded »).
    """
    above = levels[last_saturated + 1 :]
    reference = next((lv for lv in above if lv.pressure_hpa == 850), above[0])
    return reference.temperature_c - levels[last_saturated].temperature_c


def detect_low_layer(valley: WeatherData) -> LowLayer | None:
    """Couche basse de la vallée, ou None s'il n'y en a pas."""
    levels = sorted(valley.pressure_levels, key=lambda lv: lv.altitude_m)
    first = next((i for i, lv in enumerate(levels) if is_saturated(lv)), None)

    if first is None:
        if _is_ground_fog(valley):
            return LowLayer(
                kind="ground_fog",
                base_m=None,
                top_m=None,
                inversion_c=valley.temperature_850hpa - valley.temperature_2m,
            )
        return None

    last = first
    while last + 1 < len(levels) and is_saturated(levels[last + 1]):
        last += 1

    if last + 1 >= len(levels):
        return LowLayer(
            kind="unbounded", base_m=levels[first].altitude_m, top_m=None, inversion_c=None
        )

    return LowLayer(
        kind="levels",
        base_m=levels[first].altitude_m,
        top_m=_layer_top_m(levels[last], levels[last + 1]),
        inversion_c=_inversion_above(levels, last),
    )


def profile_at(levels: list[PressureLevelData], altitude_m: int) -> PressureLevelData | None:
    """Air du profil à une altitude, interpolé linéairement selon le géopotentiel (story 12.2).

    Température, HR et T - Td suivent la droite entre les deux niveaux qui encadrent l'altitude.
    Au-dessus du dernier niveau, c'est ce niveau : la mesure la plus proche (sommets au-delà de
    700 hPa, ~3000 m). Sous le premier niveau ou profil vide : None, l'appelant décide.
    """
    ordered = sorted(levels, key=lambda lv: lv.altitude_m)
    if not ordered or altitude_m < ordered[0].altitude_m:
        return None
    if altitude_m >= ordered[-1].altitude_m:
        return ordered[-1]
    upper_index = next(i for i, lv in enumerate(ordered) if lv.altitude_m > altitude_m)
    lower, upper = ordered[upper_index - 1], ordered[upper_index]
    fraction = (altitude_m - lower.altitude_m) / (upper.altitude_m - lower.altitude_m)

    def lerp(low: float, high: float) -> float:
        return low + fraction * (high - low)

    return PressureLevelData(
        pressure_hpa=int(round(lerp(lower.pressure_hpa, upper.pressure_hpa))),
        altitude_m=altitude_m,
        temperature_c=lerp(lower.temperature_c, upper.temperature_c),
        relative_humidity=lerp(lower.relative_humidity, upper.relative_humidity),
        dew_point_spread=lerp(lower.dew_point_spread, upper.dew_point_spread),
    )


def summit_in_cloud(summit_cloud_cover_low: float | None) -> bool:
    """Le sommet est pris si les nuages bas de sa maille atteignent 30 %.

    La règle retenue conserve le critère D4 historique, car la maille sommet représente un relief
    lissé mais conserve la couverture nuageuse observée autour du sommet.
    """
    return summit_cloud_cover_low is not None and summit_cloud_cover_low >= SUMMIT_CLOUD_COVER_MAX


def summit_emerges(layer: LowLayer, summit_altitude: int, summit_cloud_cover_low: float) -> bool:
    """D4 : haut de couche <= sommet - 150 m ET nuages bas au sommet < 30 %.

    Un haut de couche inconnu (brouillard au sol, couche ouverte vers le haut) ne permet jamais
    d'affirmer que le sommet émerge.
    """
    if layer.top_m is None:
        return False
    if layer.top_m > summit_altitude - EMERGENCE_MARGIN_M:
        return False
    return summit_cloud_cover_low < SUMMIT_CLOUD_COVER_MAX
