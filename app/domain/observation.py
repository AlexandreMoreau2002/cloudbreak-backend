"""Observation du jour (story 12.5) : combine une observation récente avec le verdict V1.

Raison physique : la mer de nuages est un stratus pris sous une inversion ; il persiste
plusieurs heures, alors que les modèles le dissipent trop tôt ou ne le voient pas (aucune
couche saturée certains jours). Une observation récente le voit directement :
- le METAR de l'aéroport du bassin donne le plafond (BKN, OVC ou VV) ;
- une station d'altitude sèche prouve que la couche s'arrête sous elle, donc sous le sommet ;
  une station saturée prouve qu'elle est dans le nuage.
La règle est celle de la vérité du banc (``scripts/replay/truth.py``, seuils calibrés contre
les webcams). Au banc, une observation de 2 h avant le créneau rend la plupart des mers
ratées par V1 ; à 3 h, la justesse tombe sous celle de V1 (l'après-midi, le stratus se
dissipe) : l'observation n'est appliquée que jusqu'à ``MAX_LEAD`` (2 h).

Les constantes ``DRY_RH``, ``CLOUD_RH``, ``SUMMIT_MARGIN_M`` et ``STATION_MARGIN_M`` doivent
suivre les valeurs de ``scripts/replay/basins.json`` ; après toute recalibration, relancer le
test de parité entre le domaine et la vérité du banc.

Fonctions pures, non branchées en production : la source d'observation reste à choisir
(``docs/story-12-5-observation-j0.md``).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

SEA = "sea"
NO_SEA = "no_sea"
UNKNOWN = "unknown"
CEILING_COVERS = ("BKN", "OVC", "VV")
LAYER_COVERS = ("SCT", "BKN", "OVC", "VV")
KNOWN_COVERS = ("FEW", "SCT", "BKN", "OVC", "VV")
DRY_RH = 85.0  # % : station d'altitude sèche, donc au-dessus de la couche
CLOUD_RH = 97.0  # % : station d'altitude dans le nuage
SUMMIT_MARGIN_M = 100  # plafond au moins 100 m sous le sommet
STATION_MARGIN_M = 50  # plafond au moins 50 m sous la station
MAX_LEAD = timedelta(hours=2)  # au-delà, le stratus a pu se dissiper (justesse mesurée au banc)
OBSERVED_SEA_MIN_SCORE = 80  # mer observée : verdict high (seuil 70 dans score.py)
OBSERVED_NO_SEA_MAX_SCORE = 39  # pas de mer observée : verdict low au plus


@dataclass(frozen=True)
class ObservedLayer:
    """Couverture et altitude de base d'une couche observée."""

    cover: str
    base_m: float | None


@dataclass(frozen=True)
class Observation:
    """Observation METAR et mesure de la station d'altitude."""

    observed_at: datetime
    layers: tuple[ObservedLayer, ...]
    sky_clear: bool
    station_altitude_m: float | None
    station_humidity: float | None


@dataclass(frozen=True)
class ObservedScore:
    """Résultat du score après prise en compte de l'observation."""

    score: int
    verdict: str
    state: str
    applied: bool


def observed_state(observation: Observation, summit_altitude: int) -> str:
    """Déduit l'état de la mer de nuages à partir de l'observation."""
    if observation.station_humidity is None or observation.station_altitude_m is None:
        return UNKNOWN

    if any(layer.cover not in KNOWN_COVERS for layer in observation.layers) or (
        not observation.layers and not observation.sky_clear
    ):
        return UNKNOWN

    if observation.station_humidity >= CLOUD_RH:
        return NO_SEA

    layers = tuple(layer for layer in observation.layers if layer.cover in LAYER_COVERS)
    if any(layer.base_m is None for layer in layers):
        return UNKNOWN

    if not any(layer.base_m < summit_altitude for layer in layers if layer.base_m is not None):
        return NO_SEA

    ceiling_bases = [
        layer.base_m
        for layer in layers
        if layer.cover in CEILING_COVERS and layer.base_m is not None
    ]
    ceiling = min(ceiling_bases) if ceiling_bases else None
    limit = min(
        summit_altitude - SUMMIT_MARGIN_M,
        observation.station_altitude_m - STATION_MARGIN_M,
    )
    if ceiling is not None and ceiling <= limit and observation.station_humidity <= DRY_RH:
        return SEA
    return UNKNOWN


def combine(score: int, verdict: str, state: str) -> tuple[int, str]:
    """Combine un score V1 et un état observé.

    Mer observée : high, score au moins 80. Pas de mer observée (station dans le nuage ou
    aucune couche sous le sommet) : low au plus, l'annonce de V1 est retirée. État inconnu :
    V1 inchangé.
    """
    if state == SEA:
        return max(score, OBSERVED_SEA_MIN_SCORE), "high"
    if state == NO_SEA:
        return (
            min(score, OBSERVED_NO_SEA_MAX_SCORE),
            verdict if verdict in ("none", "low") else "low",
        )
    if state == UNKNOWN:
        return score, verdict
    raise ValueError(f"État observé inconnu : {state}")


def apply_observation(
    score: int,
    verdict: str,
    observation: Observation | None,
    target: datetime,
    summit_altitude: int,
) -> ObservedScore:
    """Applique une observation récente au score, si elle est exploitable."""
    if observation is None:
        return ObservedScore(score, verdict, UNKNOWN, False)
    if target.tzinfo is None or observation.observed_at.tzinfo is None:
        raise ValueError("Les dates cible et d'observation doivent avoir un fuseau")

    lead = target - observation.observed_at
    state = observed_state(observation, summit_altitude)
    if lead < timedelta(0) or lead > MAX_LEAD or state == UNKNOWN:
        return ObservedScore(score, verdict, state, False)

    observed_score, observed_verdict = combine(score, verdict, state)
    return ObservedScore(observed_score, observed_verdict, state, True)
