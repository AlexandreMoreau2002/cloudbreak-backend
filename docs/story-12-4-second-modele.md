# Story 12.4 — second modèle

## Pourquoi

Le but était de mieux détecter une mer de nuages vue depuis un sommet. Le modèle principal
(`best_match`) reste la source de V1 : il possède le profil vertical. ICON-CH2 peut seulement
apporter des données de surface, notamment `cloud_cover_low` et `sunshine_duration`.

Le signal essayé est simple : le sommet reçoit au moins 30 minutes de soleil, la vallée au plus
6 minutes, et la vallée a au moins 55 % de nuages bas. Cela correspond physiquement à un sommet
émergé au-dessus d'une couche nuageuse de vallée.

## Cause du bug

Les captures ICON-CH2 étaient bien chargées : mêmes sommets, mêmes dates locales
(`Europe/Paris`) et `sunshine_duration` était présent. Le problème venait du rejeu :

```text
capture ICON-CH2
    -> replay V1 avec niveaux de pression
    -> niveaux ICON-CH2 absents/nulls
    -> v1_verdict = None
    -> ligne déclarée indisponible
    -> repli sur le principal
```

Le consensus utilisait `v1_verdict` pour savoir si le second modèle était disponible. C'était
incorrect : ICON-CH2 n'a justement pas de verdict V1. Le rejeu possède maintenant une voie
« surface uniquement ». Le repli dépend des quatre données nécessaires au consensus : nuages bas
au sommet, nuages bas en vallée et ensoleillement aux deux points.

Un test vérifie qu'une ligne secondaire avec `v1_verdict=None` mais une surface complète est
utilisée. D'autres tests couvrent l'heure absente, l'ensoleillement nul/manquant et le sommet
dans le nuage selon le second modèle.

## Mesures

Les chiffres sont `détection / cas mer` et `annonces justes / annonces`.

| Règle | Réglage | Validation | Repli |
|---|---:|---:|---:|
| principal | 39/149 ; 39/48 (81 %) | 38/118 ; 38/51 (75 %) | 0 |
| ensoleillement | 51/149 ; 51/70 (73 %) | 53/118 ; 53/72 (74 %) | 0 |
| ensoleillement_veto | 50/149 ; 50/69 (72 %) | 53/118 ; 53/72 (74 %) | 0 |

## Résultat

Aucune règle ne respecte simultanément les contraintes : au moins 81 % d'annonces justes sur le
réglage et 75 % sur la validation. Le résultat est donc négatif : aucune règle secondaire n'est
retenue en production. La règle `ensoleillement_veto` ne gagne pas non plus : elle réduit une
détection sur le réglage sans améliorer la validation.

## Coût et limites

En production, un second modèle demande un appel Open-Meteo supplémentaire pour la même zone.
Dans ce code, cet appel porte sur les 9 points de l'anneau et ajoute `sunshine_duration` aux
variables horaires ; si la vallée est déjà en cache, la voie deux points reste possible. Le
poids exact de quota Open-Meteo n'est pas calculable de façon fiable depuis le dépôt seul : il
dépend de la formule et des limites actuelles du service, et doit être vérifié sur les réponses
et les en-têtes de quota en production.

ICON-CH2 est limité à environ cinq jours et ne fournit pas les niveaux de pression nécessaires à
V1. Une capture hors domaine, une heure absente ou une donnée de surface nulle doit donc rester
un repli sûr vers le principal. Les seuils mesurés ici ne doivent pas être ajustés au cas par cas.
