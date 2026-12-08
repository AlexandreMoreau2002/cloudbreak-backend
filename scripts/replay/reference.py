"""
Repère simple du banc de recette : « couche en vallée et sommet dégagé ».

Définition (volontairement naïve, sans profil vertical ni inversion) :

    alerte = nuages bas de la vallée >= 55 %  ET  nuages bas du sommet < 30 %

- « vallée » : la maille la plus basse de la zone (anneau de 8 points à 8 km), la même que celle
  du score V1 ;
- 55 % : seuil `HIGH_MIN_LOW_CLOUD_COVER` du score (couche qui couvre la vallée) ;
- 30 % : seuil D4 de l'émergence du sommet (`SUMMIT_CLOUD_COVER_MAX`).

Ce repère répond à la question : un score plus fin que « il y a des nuages bas en vallée et pas
au sommet » apporte-t-il quelque chose ? Il ne remplace pas la formule.
"""

VALLEY_COVER_MIN = 55.0
SUMMIT_COVER_MAX = 30.0


def reference_alert(valley_cloud_cover_low: float, summit_cloud_cover_low: float) -> bool:
    """Vrai quand une couche basse couvre la vallée et que le sommet est dégagé."""
    return valley_cloud_cover_low >= VALLEY_COVER_MIN and summit_cloud_cover_low < SUMMIT_COVER_MAX
