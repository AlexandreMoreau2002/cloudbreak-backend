"""
Algorithme de score mer de nuage (story 11.4 : émergence du sommet).

Principe : la mer de nuage se forme en VALLÉE (maille la plus basse de la zone, story 11.3) ; le
sommet la voit s'il émerge au-dessus de la couche. Le profil vertical, l'humidité, le vent et la
pression sont donc lus en vallée ; seuls les nuages bas du sommet (D4) sont lus au sommet. Le
haut de couche est interpolé entre niveaux (story 12.2) ; lire le sommet sur le profil de la
vallée à son altitude réelle a été mesuré et écarté (docs/story-12-2-sommet-altitude.md).

Conditions bloquantes (éliminatoires — verdict "none", score 0) :
  1. cloud_cover_low de la vallée < 45 % → ciel dégagé, pas de couche : none.clear_sky
     (seul cas « soleil »)
  2. pas de couche basse en vallée, couche ouverte vers le haut (saturée jusqu'au dernier niveau)
     ou haut de couche au niveau du sommet ou au-dessus : none.overcast_summit

Couche basse (domain/cloud_layer.py) : niveaux saturés contigus (HR >= 88 % et T - Td < 2 °C),
base et haut (interpolé entre le dernier niveau saturé et le premier non saturé, story 12.2).
Sans niveau saturé, règle du brouillard au sol (D7) : couche présente, épaisseur inconnue, score
plafonné à "medium".

Score conditionnel (si aucune condition bloquante) — 5 composantes, indicateurs honnêtes de
qualité, pas un score de précision calibré :
  cloud_base_score  : HAUT de couche bien sous le sommet → 1.0 (200 m → 1.0, sommet + 500 m → 0)
  humidity_score    : humidité relative 2 m en vallée élevée
  wind_score        : vent 10 m en vallée faible
  inversion_score   : T(niveau au-dessus de la couche) - T(dernier niveau saturé) ; si
                      l'indicateur de vallée T(850 hPa) - T(2 m) dépasse 3 °C, il peut renforcer
  pressure_score    : pressure_msl en vallée élevée

Plafonds (les 4 de la V0, plus un) : pas d'inversion (au-dessus de la couche OU en vallée) → 39 ;
haut de couche à moins de 150 m du sommet → 55 ; nuages bas de la vallée < 55 % → 55 ;
vent de vallée >= 20 km/h → 39 ; sommet pris dans le nuage (nuages bas de sa maille >= 30 %,
D4 conservé en story 12.2) → 39.

Verdicts :
  none   : conditions bloquantes
  high   : score >= 70 ET inversion au-dessus de la couche ET le sommet émerge (haut de couche
           <= sommet - 150 m et nuages bas au sommet < 30 %) ET nuages bas de vallée >= 55 %
  medium : 40 <= score < 70
  low    : score < 40
"""

from app.domain.weather_types import WeatherData
from app.domain.cloud_layer import LowLayer, detect_low_layer, summit_emerges, summit_in_cloud
from app.domain.score_components import (
    ScoreConditions,
    WEIGHT_WIND,
    WEIGHT_HUMIDITY,
    WEIGHT_PRESSURE,
    WEIGHT_INVERSION,
    WEIGHT_CLOUD_BASE,
    HIGH_MIN_LOW_CLOUD_COVER,
    VALLEY_INVERSION_BOOST_ABOVE,
    CLOUD_COVER_LOW_BLOCKING_THRESHOLD,
    _wind_component,
    _zero_conditions,
    inversion_absent,
    _apply_score_caps,
    _pressure_component,
    _humidity_component,
    _inversion_component,
    _cloud_base_component,
    _inversion_component_from_delta,
)
from app.domain.score_context import (
    CloudLayerPoint,
    CloudLayerViz,
    ScorePresentation,
    ScoreResult,
    _context_payload,
    _estimate_stability_hours,
    _estimate_sunrise_minutes,
    _format_minutes,
    _optimal_window_from_sunrise,
    _verdict_label_code,
    build_score_presentation,
    get_score_label_code,
)

# Re-export all public names so existing imports stay valid
__all__ = [
    "ScoreConditions",
    "ScoreResult",
    "CloudLayerPoint",
    "CloudLayerViz",
    "ScorePresentation",
    "get_score_label_code",
    "_verdict_label_code",
    "_context_payload",
    "_apply_score_caps",
    "_cloud_base_component",
    "_humidity_component",
    "_wind_component",
    "_inversion_component",
    "_inversion_component_from_delta",
    "_score_from_layer",
    "_pressure_component",
    "_zero_conditions",
    "_estimate_stability_hours",
    "_estimate_sunrise_minutes",
    "_optimal_window_from_sunrise",
    "_format_minutes",
    "build_score_presentation",
    "calculate_score",
]


# ── Fonction principale ───────────────────────────────────────────────────────


def _blocked(layer: LowLayer | None, valley_inversion_c: float) -> ScoreResult:
    """Résultat bloqué : score 0, verdict none, composantes à zéro."""
    return ScoreResult(
        score=0,
        verdict="none",
        cloud_base=layer.base_m if layer is not None else None,
        layer_top=layer.top_m if layer is not None else None,
        summit_emerges=False,
        ground_fog=False,
        inversion_delta_c=layer.inversion_c if layer is not None else None,
        valley_inversion_c=valley_inversion_c,
        conditions=_zero_conditions(),
    )


def _score_from_layer(
    layer: LowLayer | None,
    in_cloud: bool,
    valley: WeatherData,
    valley_inversion_c: float,
    peak_altitude: int,
    summit_cloud_cover_low: float | None = None,
) -> ScoreResult:
    """Cœur du score, à partir de la couche déjà détectée (couture des tests de non-régression).

    `in_cloud` : le sommet est dans le nuage (cloud_layer.summit_in_cloud).
    `valley_inversion_c` : T(850 hPa) - T(2 m en vallée). Entre 0 et 3 °C il est neutre.
    """
    if valley.cloud_cover_low < CLOUD_COVER_LOW_BLOCKING_THRESHOLD:
        return _blocked(layer, valley_inversion_c)
    if layer is None or layer.kind == "unbounded":
        return _blocked(layer, valley_inversion_c)
    if layer.top_m is not None and layer.top_m >= peak_altitude:
        return _blocked(layer, valley_inversion_c)

    # Haut de couche inconnu (brouillard au sol) : aucune marge démontrable, composante nulle.
    cb = _cloud_base_component(layer.top_m, peak_altitude) if layer.top_m is not None else 0.0
    hum = _humidity_component(valley.humidity)
    wind = _wind_component(valley.wind_speed)
    inv = (
        _inversion_component_from_delta(layer.inversion_c) if layer.inversion_c is not None else 0.0
    )
    if valley_inversion_c > VALLEY_INVERSION_BOOST_ABOVE:
        inv = max(inv, _inversion_component_from_delta(valley_inversion_c))
    pres = _pressure_component(valley.pressure_msl)

    raw_score = (
        WEIGHT_CLOUD_BASE * cb
        + WEIGHT_HUMIDITY * hum
        + WEIGHT_WIND * wind
        + WEIGHT_INVERSION * inv
        + WEIGHT_PRESSURE * pres
    )

    final_score = int(round(min(1.0, raw_score) * 100))
    final_score = _apply_score_caps(
        final_score,
        inversion_absent=inversion_absent(layer.inversion_c, valley_inversion_c),
        layer_top=layer.top_m,
        cloud_cover_low=valley.cloud_cover_low,
        wind_speed=valley.wind_speed,
        peak_altitude=peak_altitude,
        summit_in_cloud=in_cloud,
    )

    summit_cover = 100.0 if in_cloud else 0.0
    if summit_cloud_cover_low is not None:
        summit_cover = summit_cloud_cover_low
    emerges = summit_emerges(layer, peak_altitude, summit_cover)
    if (
        final_score >= 70
        and not inversion_absent(layer.inversion_c, valley_inversion_c)
        and emerges
        and valley.cloud_cover_low >= HIGH_MIN_LOW_CLOUD_COVER
    ):
        verdict = "high"
    elif final_score >= 40:
        verdict = "medium"
    else:
        verdict = "low"

    return ScoreResult(
        score=final_score,
        verdict=verdict,
        cloud_base=layer.base_m,
        layer_top=layer.top_m,
        summit_emerges=emerges,
        ground_fog=layer.kind == "ground_fog",
        inversion_delta_c=layer.inversion_c,
        valley_inversion_c=valley_inversion_c,
        conditions=ScoreConditions(
            cloud_base_score=round(cb, 3),
            humidity_score=round(hum, 3),
            wind_score=round(wind, 3),
            inversion_score=round(inv, 3),
            pressure_score=round(pres, 3),
        ),
    )


def calculate_score(summit: WeatherData, valley: WeatherData, peak_altitude: int) -> ScoreResult:
    """
    Calcule le score de probabilité de mer de nuage (story 11.4).

    Args:
        summit        : météo de la maille du sommet (seuls ses nuages bas sont lus, D4)
        valley        : météo de la maille la plus basse de la zone (profil, humidité, vent,
                        pression, nuages bas)
        peak_altitude : altitude du sommet en mètres

    Returns:
        ScoreResult : score (0-100), verdict, couche basse de la vallée et composantes
    """
    layer = detect_low_layer(valley)
    valley_inversion_c = valley.temperature_850hpa - valley.temperature_2m
    in_cloud = summit_in_cloud(summit.cloud_cover_low)
    return _score_from_layer(
        layer,
        in_cloud,
        valley,
        valley_inversion_c,
        peak_altitude,
        summit_cloud_cover_low=summit.cloud_cover_low,
    )
