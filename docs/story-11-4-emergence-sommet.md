# Story 11.4 — Backend : émergence du sommet

## Objectif

Le 6/12/2026 au Moucherotte, la V0 annonçait 0 % alors qu'une mer de nuage était visible depuis le
sommet. La couche se forme **en vallée** ; la V0 la cherchait dans le profil du sommet (où elle
n'est pas). Depuis la 11.3, le service sait lire la vallée (maille la plus basse de la zone). Cette
story **change la formule** (feu vert explicite de D5) pour que le score réponde à la vraie
question : *existe-t-il une couche basse en vallée, et le sommet la domine-t-il ?*

Décisions appliquées : D4 (émergence = haut de couche ≤ sommet − 150 m ET nuages bas au sommet
< 30 %), D5 (humidité, vent, pression lus en vallée ; blocage « ciel dégagé » lu en vallée ;
inversion mesurée au-dessus de la couche), D7 (indicateur d'inversion de vallée, règle du brouillard
au sol). Rien d'autre n'est rouvert.

## Ce que livre la story

| Sujet | Avant (V0 / 11.3) | Après (V1) |
|-------|-------------------|------------|
| Où est lue la couche | profil du sommet | profil de la **vallée** (`app/domain/cloud_layer.py`) |
| « Base » de la composante cloud_base | base des nuages sous le sommet | **haut** de la couche de vallée |
| Humidité, vent, pression | au sommet (`surface_pressure`) | en vallée (HR 2 m, vent 10 m, `pressure_msl`) |
| Bloc `cloud_cover_low` < 45 % | au sommet | en **vallée** → `none.clear_sky` |
| Inversion | T850 − T925 | T(niveau au-dessus de la couche) − T(dernier niveau saturé) ; indicateur de vallée T850 − T(2 m) |
| Verdict `high` | score ≥ 70, inversion, base ≤ sommet − 150, nuages bas ≥ 55 | idem **+ le sommet émerge** (D4) |
| Appelants du score | `/score`, `/score/week`, alertes favoris : sommet seul | les trois lisent la **zone** (sommet + vallée) |
| Données critiques | `temperature_2m`, `pressure_msl`, point de rosée facultatifs | **requis** : absent = `WeatherDataIncompleteError` (503 / cellule indisponible) |

## Détection de la couche basse (`app/domain/cloud_layer.py`, pur)

Niveau saturé : `HR >= 88 %` ET `T − Td < 2 °C` (même critère que le Skew-T de la V0).
Niveaux lus : 1000, 975, 950, 925, 900, 850, 800, 700 hPa, ceux sous le sol de la maille (altitude
DEM + 50 m) étant déjà écartés par le fournisseur (11.3).

`detect_low_layer(valley)` renvoie un `LowLayer` ou `None` :

| `kind` | Condition | `base_m` | `top_m` | `inversion_c` |
|--------|-----------|----------|---------|---------------|
| `levels` | un ou plusieurs niveaux saturés contigus (le premier tronçon) | altitude du 1er niveau saturé | altitude du **premier niveau non saturé** au-dessus (borne haute prudente) | T(850 hPa si au-dessus de la couche, sinon 1er niveau au-dessus) − T(dernier niveau saturé) |
| `unbounded` | saturé jusqu'au dernier niveau lu | idem | `None` | `None` |
| `ground_fog` | aucun niveau saturé ET T − Td (2 m) < 1 °C ET HR > 95 % ET vent < 10 km/h (D7) | `None` | `None` | T850 − T(2 m) |
| `None` | aucun niveau saturé et pas de brouillard (dont brouillard + vent ≥ 10 km/h) | | | |

`summit_emerges(layer, altitude_sommet, nuages_bas_sommet)` : `top_m` connu ET
`top_m <= sommet − 150 m` ET nuages bas du sommet `< 30 %`. Un haut inconnu n'émerge jamais.

## Formule V1 (`app/domain/score.py`, `score_components.py`)

Blocages (score 0, verdict `none`, composantes à zéro) :

1. `cloud_cover_low` de la vallée < 45 % → `score.context.none.clear_sky`.
2. Pas de couche, couche `unbounded`, ou `top_m >= altitude du sommet` →
   `score.context.none.overcast_summit`.

Composantes (poids inchangés : 0,35 / 0,20 / 0,15 / 0,20 / 0,10) :

- **cloud_base** : lue sur le **haut** de couche, mêmes constantes (1,0 si haut ≤ sommet − 200 m,
  0 à sommet + 500 m). Brouillard au sol : haut inconnu, composante 0.
- **humidité** : HR 2 m de la vallée (60 → 0, 95 → 1).
- **vent** : vent 10 m de la vallée (5 km/h → 1, 30 km/h → 0).
- **inversion** : `(delta − (−3)) / 8` borné, `delta` = inversion au-dessus de la couche. Si
  l'indicateur de vallée `T850 − T(2 m)` dépasse **3 °C**, la composante prend le maximum des deux
  (renfort).
- **pression** : `pressure_msl` de la vallée (1010 → 0, 1025 → 1).

Plafonds (les 4 existants, lus sur les nouvelles grandeurs, plus le sommet pris, ajouté à la revue) :

| Plafond | Condition | Cap | Facteur |
|---------|-----------|-----|---------|
| Pas d'inversion | pas d'inversion au-dessus de la couche (`None` ou ≤ 0) **ou** indicateur de vallée ≤ 0 °C (D7) | 39 | ×0,55 |
| Haut de couche proche | haut > sommet − 150 m | 55 | ×0,78 |
| Nuages bas de vallée | < 55 % | 55 | ×0,82 |
| Vent de vallée | ≥ 20 km/h | 39 | ×0,60 |
| Sommet pris dans le nuage (D1) | nuages bas au sommet ≥ 30 % (seuil d'émergence) | 39 | — |

Le dernier plafond vient de la revue de la PR : sans lui, un sommet dans le nuage perdait le
verdict `high` mais pouvait afficher 95 en `medium`. Il couvre aussi le sommet isolé qui est
sa propre vallée : son brouillard l'enveloppe et ne donne plus `medium.ground_fog`. Effet nul
sur les 120 heures des cinq jours de recette.

Verdicts : `high` ⇔ score ≥ 70 ET inversion présente (au-dessus de la couche et en vallée) ET le
sommet émerge ET nuages bas de vallée ≥ 55 % ; `medium` ⇔ score ≥ 40 ; `low` sinon.

Brouillard au sol (D7) : la couche est présente mais son épaisseur est inconnue, donc l'émergence
n'est jamais démontrable. Le score ne peut pas être `high` (pas d'émergence) : il reste dans
`medium`/`low`, avec le code `score.context.medium.ground_fog` quand il est `medium`. Avec un vent
fort le brouillard n'est pas retenu (pas de couche → `none.overcast_summit`).

## Contrat API et base

### Nouveaux codes de contexte (à traiter côté mobile, story 11.2)

| Code | Quand | Paramètres |
|------|-------|-----------|
| `score.context.high.summit_emerges` | verdict `high` | `layer_top_m`, `margin_m` (= sommet − haut de couche) |
| `score.context.medium.ground_fog` | brouillard au sol, verdict `medium` | aucun |

Retirés : `score.context.high.stable_window` et `score.context.high.favorable_window` (le verdict
`high` a désormais un seul code). Inchangés : `none.clear_sky`, `none.overcast_summit`,
`medium.no_inversion`, `medium.cloud_base_close`, `medium.wind_fragile`,
`medium.borderline_window`, `low.*`. Le paramètre `cloud_base_gap_m` de
`medium.cloud_base_close` est maintenant l'écart au **haut** de couche.

### Champs de réponse

`conditions` gagne deux champs (contrat cassé sans compatibilité, D2) :

- `layer_top_m` : haut estimé (interpolé entre niveaux de pression) de la couche basse de la vallée (`null` si absent ou inconnu) ;
- `valley_inversion_c` : T(850 hPa) − T(2 m en vallée).

`conditions.cloud_base_m` et `cloud_base` (racine) valent désormais la **base de la couche de
vallée** (`null` sans couche ni brouillard au sol). `conditions.humidity_pct`, `wind_speed_kmh`,
`pressure_hpa` (= `pressure_msl`) et `cloud_cover_low_pct` sont ceux de la **vallée**.

`cloud_layer_viz` garde son schéma (`summit_altitude`, `cloud_base`, `pressure_levels`) mais est
rempli depuis la vallée : `cloud_base` = base de la couche de vallée, `pressure_levels` = profil
de la vallée (jusqu'à 8 niveaux). Le mobile qui dessine le profil le voit désormais en altitude
absolue sous le sommet.

Colonne `predictions.cloud_base` : conservée, contient la base de la couche de vallée
(`None` possible : ciel dégagé, couche absente, brouillard au sol). Aucune migration.

## Quota Open-Meteo

Poids d'un appel = points × max(1, jours / 14) × max(1, variables / 10), avec 31 variables.

| Appel | Points | Poids |
|-------|--------|-------|
| Zone complète (vallée inconnue) | 9 (sommet + anneau) | ≈ 27,9 |
| Sommet + vallée (vallée connue) | 2 | ≈ 6,2 |
| Sommet seul (sommet = sa propre vallée) | 1 | ≈ 3,1 |

La vallée d'un sommet (relief, donc stable) est mémorisée **30 jours** sous
`weather:v2:valley:{lat}:{lng}` (`VALLEY_CACHE_TTL`). Au premier appel (miss) on interroge les 9
points ; ensuite 2 points. Une entrée de vallée illisible est un miss (journal
`weather_valley_cache_unreadable`) et est réécrite. Une ancienne entrée de zone
(`weather:v2:area:*`) sans `temperature_2m` / `pressure_msl` / `dew_point_2m` est aussi un miss.
Un appel à 2 points exige l'altitude de la vallée : absente, `WeatherDataIncompleteError("elevation")`.

## Table d'or V0

La table `tests/fixtures/score_v0_golden.json` (687 cas) est **inchangée** : le test
`TestNonRegressionV0` la rejoue à travers la couture `_score_from_layer` avec une couche
d'épaisseur nulle à `cloud_base` (haut = base), inversion = T850 − T925, nuages bas du sommet à
0 % et indicateur de vallée neutre. Les 687 scores, verdicts et composantes sont identiques :
aucun cas de la table n'est modifié par la story. Les changements délibérés (lecture en vallée,
émergence, brouillard, indicateur de vallée) ne passent pas par ce mapping : ils sont couverts par
`TestCalculateScoreV1` (`tests/test_score.py`) et la recette ci-dessous.

Le générateur `tests/fixtures/generate_score_v0_golden.py` reste écrit pour le `WeatherData` V0 :
il ne s'exécute que sur l'archive de `develop` d'avant la 11.1.

## Recette (relevés Open-Meteo réels du Moucherotte, sommet 1901 m)

Rejeu hors réseau (`tests/test_score_recette.py`, fixtures `tests/fixtures/open_meteo_*_moucherotte.json`,
9 mailles chacune). Chaque date coûte **un seul appel** Open-Meteo.

| Cas | Score | Verdict | Code | Haut de couche | Marge |
|-----|-------|---------|------|----------------|-------|
| 6/12 9 h | 95 | high | `high.summit_emerges` | 925 m | 976 m |
| **6/12 12 h** (mer de nuage confirmée) | **95** | **high** | `high.summit_emerges` | 925 m | 976 m |
| 6/12 15 h | 92 | high | `high.summit_emerges` | 919 m | 982 m |
| 26/11 9 h et 12 h (couvert) | 0 | none | `none.overcast_summit` (couche ouverte) | — | — |
| 29/11 12 h (ciel clair) | 0 | none | `none.clear_sky` | — | — |
| 28/11 9 h (faux positif potentiel) | 39 | low | `low.no_inversion` | 839 m | — |
| 28/11 12 h | 0 | none | `none.clear_sky` | — | — |
| 05/12 12 h | 0 | none | `none.overcast_summit` | — | — |
| 05/12 20 h | 92 | high | `high.summit_emerges` | 901 m | 1000 m |

Exemple chiffré du 6/12 12 h : vallée à 213 m, HR 89 %, vent 2,1 km/h, `pressure_msl` 1036,8 hPa,
nuages bas 100 % (sommet 0 %). Niveaux saturés : 1000, 975, 950 hPa (294 à 708 m) ; 925 hPa
(925 m) ne l'est plus : haut de couche 925 m, base 294 m. Composantes : cloud_base 1,0 ;
humidité 0,829 ; vent 1,0 ; inversion 0,925 (delta 4,4 °C) ; pression 1,0. Score
0,35 + 0,166 + 0,15 + 0,185 + 0,10 = 0,951 → **95**. Indicateur de vallée : T850 5,1 − T2m 4,8 =
0,3 °C (ni renfort ni plafond). Le sommet émerge (925 ≤ 1901 − 150).

### 28/11 9 h : le faux positif est bloqué par D7

Couche de 417 à 839 m, sommet dégagé. Sans le plafond de vallée le score serait voisin de 82
(high), à tort : T850 − T(2 m) = −2,4 °C, il n'y a pas d'inversion en vallée. Le plafond D7 le
ramène à 39 (`low.no_inversion`). Résultat noté sans forçage.

### 05/12 12 h : écart avec l'attente du plan

Le plan attendait « brouillard au sol ⇒ ≤ medium, couche présente ». Les données ne remplissent
pas la règle D7 : nuages bas de vallée 61 %, aucun niveau saturé, T − Td = 2,29 °C (≥ 1 °C),
HR 85 % (≤ 95 %). Il n'y a donc ni couche saturée ni brouillard au sol selon les seuils figés :
la formule rend `none.overcast_summit`, sans inventer de seuil. Le cas du brouillard est couvert
par des tests synthétiques (`TestGroundFog` dans `tests/test_cloud_layer.py`,
`test_ground_fog_is_a_layer_of_unknown_thickness_capped_at_medium` et
`test_fog_with_strong_wind_is_not_fog` dans `tests/test_score.py`). Le 05/12 à 20 h donne un cas
exploitable (92, high).

## Fichiers touchés

- `app/domain/cloud_layer.py` (nouveau) — détection de la couche, émergence.
- `app/domain/score.py`, `score_components.py`, `score_context.py` — formule V1, plafonds, codes.
- `app/domain/weather_types.py` — champs critiques requis, `valley` sur les méthodes de zone.
- `app/services/weather.py` — cache de vallée 30 jours, appel à 2 points.
- `app/services/weather_providers/open_meteo.py` — champs requis, paire sommet + vallée.
- `app/services/favorite_alerts.py`, `app/api/v1/endpoints/score.py`, `app/schemas/score.py` —
  câblage sur la zone, nouveaux champs.
- Tests : `test_cloud_layer.py`, `test_score.py` (`TestCalculateScoreV1`), `test_score_recette.py`,
  `test_weather.py` (`TestValleyCache`), `test_open_meteo.py`, `test_api_score.py`,
  `features/test_feature_score_zone_wiring.py` (garde-fou : aucun appelant de production du profil
  sommet seul) et les flux `features/`.

## Validation

`ruff check`, `ruff format --check`, `mypy app/` (strict) et `pytest --cov=app` verts. Les fichiers
touchés sont à 100 % de couverture ; les lignes non couvertes restantes (admin, abonnement, Apple,
rollback de persistance du score) préexistent à la story.

## Reste ouvert

- Mobile (story 11.2) : afficher `high.summit_emerges` et `medium.ground_fog`, retirer les deux
  anciens codes `high.*`, lire `conditions.layer_top_m` et `valley_inversion_c`.
- Tester sur plus de jours que la recette (surtout les journées à couche de vallée mince ou au-dessus
  du sommet) avant de figer D4/D7 ; le 28/11 montre que le plafond de vallée est décisif.
- Le brouillard au sol à épaisseur inconnue ne peut jamais être `high` : décision produit à
  confirmer si des sorties de brouillard réussies sont observées.
