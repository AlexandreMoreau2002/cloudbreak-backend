"""
Consensus entre deux modèles météo (story 12.4). Fonctions pures, sans I/O.

Pourquoi : le modèle principal (`best_match`, ICON-D2 sur les Alpes) dissipe parfois trop tôt
les stratus de vallée et ne voit pas la couche (biais connu des modèles sur les lacs d'air
froid). ICON-CH2 (MeteoSwiss, maille 2 km, environ 5 jours d'échéance) en voit une partie.

Ce que le second modèle peut dire : Open-Meteo ne publie pour ICON-CH2 aucune variable sur les
niveaux de pression (température, humidité, géopotentiel : toutes nulles), seulement la surface.
La chaîne V1 (profil vertical, couche, inversion) ne peut donc pas tourner sur lui : son avis se
lit sur la surface de la maille du sommet et de celle de la vallée (même vallée que le principal).
Le signal le plus net de l'étude Epic 12 (§3) est le contraste d'ensoleillement : un sommet au
soleil au-dessus d'une vallée à l'ombre sous des nuages bas, c'est la définition même d'une mer
de nuages, et il ne dépend pas du profil vertical, là où les modèles divergent le plus.

Règles (`RULES`) :
  principal            : le verdict du principal seul (V1, référence).
  ensoleillement       : « high » si le principal annonce « high », ou si le second voit un
                         contraste d'ensoleillement franc (sommet au soleil au moins la moitié de
                         l'heure écoulée, vallée au soleil au plus 6 minutes, nuages bas de
                         vallée >= 55 %, seuil du verdict « high ») alors que le principal ne met
                         pas le sommet dans le nuage (nuages bas au sommet < 30 %, seuil D1).
  ensoleillement_veto  : comme ensoleillement, et une annonce du principal est retenue
                         (« medium ») si le second met le sommet dans le nuage (nuages bas au
                         sommet >= 30 %) : une mer vue d'un sommet exige que le sommet émerge ;
                         si l'un des deux modèles l'enveloppe, l'émergence n'est pas sûre.

Repli : si le second modèle est indisponible (hors de son domaine, au-delà de son échéance,
donnée manquante), le verdict est celui du principal. Si le principal est indisponible, il n'y a
pas de verdict (None) : le second ne le remplace jamais, il n'a pas de profil vertical.
"""

from dataclasses import dataclass

from app.domain.cloud_layer import SUMMIT_CLOUD_COVER_MAX
from app.domain.score_components import HIGH_MIN_LOW_CLOUD_COVER

PRIMARY_ONLY = "principal"
SUNSHINE = "ensoleillement"
SUNSHINE_VETO = "ensoleillement_veto"
RULES = (PRIMARY_ONLY, SUNSHINE, SUNSHINE_VETO)

HIGH = "high"
VETO_VERDICT = "medium"  # annonce retenue : on ne la présente plus comme sûre
HOUR_S = 3600.0
SUMMIT_SUNNY_MIN_S = 0.5 * HOUR_S  # sommet au soleil au moins la moitié de l'heure
VALLEY_SHADED_MAX_S = 0.1 * HOUR_S  # vallée au soleil au plus 6 minutes


@dataclass(frozen=True)
class ModelOpinion:
    """Avis d'un modèle sur une heure.

    verdict                : verdict V1 (principal) ; None pour un modèle sans profil vertical
                             ou une cellule indisponible
    *_cloud_cover_low      : nuages bas (%) des mailles du sommet et de la vallée
    *_sunshine_s           : ensoleillement de l'heure écoulée (s)
    Un champ None est une donnée absente : jamais remplacée par une valeur inventée.
    """

    verdict: str | None = None
    summit_cloud_cover_low: float | None = None
    valley_cloud_cover_low: float | None = None
    summit_sunshine_s: float | None = None
    valley_sunshine_s: float | None = None

    @property
    def summit_in_cloud(self) -> bool:
        """Sommet dans le nuage selon ce modèle (même seuil que le plafond D1)."""
        return (
            self.summit_cloud_cover_low is not None
            and self.summit_cloud_cover_low >= SUMMIT_CLOUD_COVER_MAX
        )

    @property
    def has_surface(self) -> bool:
        """Les quatre données de surface du consensus sont connues."""
        return None not in (
            self.summit_cloud_cover_low,
            self.valley_cloud_cover_low,
            self.summit_sunshine_s,
            self.valley_sunshine_s,
        )


def sunshine_contrast(opinion: ModelOpinion) -> bool:
    """Sommet au soleil au-dessus d'une vallée à l'ombre sous des nuages bas.

    Faux dès qu'une donnée manque : sans ensoleillement connu, pas de contraste démontrable.
    """
    if (
        opinion.summit_sunshine_s is None
        or opinion.valley_sunshine_s is None
        or opinion.valley_cloud_cover_low is None
    ):
        return False
    return (
        opinion.summit_sunshine_s >= SUMMIT_SUNNY_MIN_S
        and opinion.valley_sunshine_s <= VALLEY_SHADED_MAX_S
        and opinion.valley_cloud_cover_low >= HIGH_MIN_LOW_CLOUD_COVER
    )


def consensus_verdict(primary: ModelOpinion, second: ModelOpinion, rule: str) -> str | None:
    """Verdict combiné des deux modèles selon `rule` (voir RULES).

    Le principal sans verdict n'en donne aucun ; un second sans ses données de surface rend la
    main au principal (repli). ValueError pour une règle inconnue.
    """
    if rule not in RULES:
        raise ValueError(f"règle de consensus inconnue : {rule}")
    if primary.verdict is None:
        return None
    if rule == PRIMARY_ONLY or not second.has_surface:
        return primary.verdict
    if primary.verdict == HIGH:
        if rule == SUNSHINE_VETO and second.summit_in_cloud:
            return VETO_VERDICT
        return HIGH
    if sunshine_contrast(second) and not primary.summit_in_cloud:
        return HIGH
    return primary.verdict
