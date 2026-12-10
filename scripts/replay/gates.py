"""
Porte de la chaîne V1 qui empêche une annonce (story 12.0) : pourquoi une heure n'est pas
« high ».

Suit l'ordre exact de `_score_from_layer` (app/domain/score.py) : d'abord les blocages
(score 0), puis les plafonds appliqués au score brut, enfin le score brut lui-même. Lecture
seule : les seuils viennent du domaine, aucun n'est redéfini ici (sauf le vent fort, écrit en
dur dans `_apply_score_caps`).
"""

from app.domain.cloud_layer import SUMMIT_CLOUD_COVER_MAX, detect_low_layer
from app.domain.score_components import (
    CLOUD_COVER_LOW_BLOCKING_THRESHOLD,
    HIGH_MIN_LOW_CLOUD_COVER,
    HIGH_MIN_MARGIN_BELOW_SUMMIT,
    inversion_absent,
)
from app.domain.weather_types import WeatherData

OK = "OK"
G1 = "G1_vallee_sans_nuages_bas"
G2 = "G2_aucune_couche_saturee"
G3 = "G3_couche_ouverte"
G4 = "G4_couche_au_dessus_du_sommet"
RAW_SCORE = "score_brut_sous_seuil"
STRONG_WIND_KMH = 20.0  # valeur écrite en dur dans _apply_score_caps


def gate_of(summit: WeatherData, valley: WeatherData, peak_altitude: int, verdict: str) -> str:
    """Première porte bloquante, plafonds cumulés (« + »), ou score brut sous le seuil.

    G1 lit la vallée effective : elle est bloquante si sa couverture représentative est sous le
    seuil, valeur déjà projetée dans `valley.cloud_cover_low` par la règle multi-mailles retenue.
    """
    if verdict == "high":
        return OK
    # G1 lit la couverture effective calculée par le domaine de vallée multi-mailles.
    if valley.cloud_cover_low < CLOUD_COVER_LOW_BLOCKING_THRESHOLD:
        return G1
    layer = detect_low_layer(valley)
    if layer is None:
        return G2
    if layer.kind == "unbounded":
        return G3
    if layer.top_m is not None and layer.top_m >= peak_altitude:
        return G4
    valley_inversion_c = valley.temperature_850hpa - valley.temperature_2m
    caps = []
    if inversion_absent(layer.inversion_c, valley_inversion_c):
        caps.append("C_pas_inversion")
    # haut inconnu (brouillard au sol) : le domaine n'applique pas ce plafond
    if layer.top_m is not None and layer.top_m > peak_altitude - HIGH_MIN_MARGIN_BELOW_SUMMIT:
        caps.append("C_marge_D4")
    if valley.cloud_cover_low < HIGH_MIN_LOW_CLOUD_COVER:
        caps.append("C_vallee_moins_de_55")
    if valley.wind_speed >= STRONG_WIND_KMH:
        caps.append("C_vent")
    if summit.cloud_cover_low >= SUMMIT_CLOUD_COVER_MAX:
        caps.append("C_sommet_dans_nuage")
    return "+".join(caps) if caps else RAW_SCORE
