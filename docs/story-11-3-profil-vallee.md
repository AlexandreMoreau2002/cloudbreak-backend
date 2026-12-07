# Story 11.3 — Backend : profil de vallée

## Objectif

Le 6/12/2026 au Moucherotte, la V0 annonçait 0 % alors qu'une mer de nuage était visible. Le Skew-T
ne regardait que la colonne d'air au sommet (niveaux 925 à 700 hPa) : la couche saturée se trouvait
sous le niveau le plus bas lu et n'était jamais vue. Cette story **récupère les données** qui
permettront de la voir : la colonne d'air au-dessus de la vallée, avec les basses couches
(1000 à 950 hPa) et la pression au niveau de la mer.

Elle ne change pas la formule, les poids, les seuils ni les plafonds (`app/domain/score*.py`
intouchés). L'usage de ces données dans le score est la story 11.4.

## Ce que livre la story

| Sujet | Avant | Après |
|-------|-------|-------|
| Niveaux de pression lus | 925, 900, 850, 800, 700 hPa | 1000, 975, 950, 925, 900, 850, 800, 700 hPa |
| Variables nouvelles | | `pressure_msl`, `cloud_cover`, point de rosée à 2 m (`dew_point_2m`) |
| Niveau sous le sol | extrapolé et pris en compte | écarté (altitude < altitude DEM du point + 50 m) |
| Appel fournisseur | 1 point (le sommet) | zone : sommet + anneau de 8 points à 8 km, **un seul appel** |
| Vallée | n'existe pas | maille la plus basse de la zone (sommet inclus) |
| Cache | `weather:v2:*`, `weather:week:v2:*` | + `weather:v2:area:*` et `weather:v2:area:week:*` |

## Choix

### Anneau de 8 points à 8 km

`ring_points` (domaine pur) place 8 points sur un cercle de 8 km autour du sommet, le premier au
nord, un tous les 45 degrés. La longitude est corrigée par `cos(latitude)`, arrondie à 4 décimales
(environ 10 m), et ramenée dans [-180, 180[. La zone est donc `[sommet, anneau 1..8]`, 9 mailles.

### Vallée = maille la plus basse

`select_valley` (domaine pur) prend l'altitude renvoyée par Open-Meteo pour chaque point (champ
`elevation` : l'altitude du point sur le modèle numérique de terrain 90 m, celle de la descente
d'échelle, et non le relief lissé du modèle météo) et retient la plus basse. Une maille de
l'anneau sans altitude exploitable est écartée de la zone (journal `area_point_without_elevation`) ;
sans altitude du sommet, la zone entière est indisponible (champ `elevation`). Le sommet est candidat : un sommet isolé en plaine est sa propre vallée. En cas
d'égalité, la première dans l'ordre (le sommet d'abord). La sélection se fait **dans le service**
(`WeatherService`), le fournisseur ne fait que restituer les 9 mailles.

Sur le 6/12 au Moucherotte : mailles à 1862 (sommet), 511, **213**, 228, 251, 508, 989, 1084 et
1186 m. La vallée retenue est la maille de 213 m (anneau n° 3).

### Niveaux sous le sol

Un niveau dont l'altitude géopotentielle est inférieure à `altitude DEM du point + 50 m`
(`UNDERGROUND_MARGIN_M`) est extrapolé par le modèle : on l'écarte. **Ce n'est pas une donnée
manquante** : il n'y a rien à lire sous le sol. Une donnée critique réellement absente (température,
humidité, géopotentiel d'un niveau au-dessus du sol, pression, etc.) reste une
`WeatherDataIncompleteError` (ou une cellule `UnavailableWeather` en semaine). Pas de valeur par
défaut.

**Conséquence pour le sommet seul.** Au Moucherotte (DEM 1862 m), seuls 800 et 700 hPa restent au
sommet : la formule V0, qui cherche la base des nuages sous le sommet dans le profil du sommet, ne
la trouve plus. Les chemins sommet seul (`get_forecast`, `get_week_forecast`) encore appelés par
les endpoints rendraient donc « none » partout. La story 11.4 branche les endpoints sur la zone et
lit la couche dans la vallée : **la 11.3 ne se livre pas sans la 11.4**.

### Point de rosée : Magnus

Le point de rosée aux niveaux de pression est **calculé** par la formule de Magnus (a = 17,62,
b = 243,12) à partir de la température et de l'humidité relative, au lieu de demander
`dew_point_{p}hPa` à Open-Meteo. Raisons :

- **Coût de quota** : 8 variables en moins par point, soit environ 20 % du poids de l'appel
  (voir section Quota).
- **Exactitude suffisante** : sur le relevé du 6/12 (fixture), l'écart maximal entre Magnus et le
  point de rosée Open-Meteo est de 0,126 °C (arrondi entier de l'humidité relative). Le seuil de
  saturation du Skew-T porte sur un écart `T - Td < 2 °C` : l'erreur est sans effet pratique.
- **Cohérence** : la température et l'humidité sont déjà lues pour ces niveaux.

`dew_point_2m` utilise la même formule avec la température et l'humidité à 2 m (humidité 2 m
invalide ou température absente : le champ reste `None`, ce n'est pas une donnée critique).

### Pas de câblage des endpoints (décision)

`/score`, `/score/week` et les alertes favoris continuent d'appeler `get_forecast` /
`get_week_forecast` (un seul point). Les méthodes de zone existent côté fournisseur et service,
testées, **sans appelant en production**. Justification :

1. **Aucun effet sur le score tant que la 11.4 n'est pas faite** : la formule n'utilise pas la
   vallée. Brancher maintenant multiplierait le coût de quota par 9 (voir ci-dessous) sans changer
   un seul score.
2. Le câblage est mieux placé dans la 11.4, qui décide quelle donnée de vallée entre dans quelle
   composante et peut alors mesurer le gain en regard du coût.
3. Réversibilité : aucun contrat d'API ne change, pas de migration, pas de fichier `.http` à
   toucher (`http/score.http` inchangé).

Les deux méthodes de service sont prêtes : `WeatherService.get_forecast_area` et
`get_week_forecast_area`.

## Contrat du fournisseur

`WeatherProvider` gagne deux méthodes abstraites :

- `get_forecast_area(lat, lng, date, hour=6) -> ForecastArea` (`points`, `weather` : une cellule
  par maille, `WeatherData` ou `UnavailableWeather`).
- `get_week_forecast_area(lat, lng, start_date, hours) -> WeekForecastArea` (`points`, `cells` :
  `date -> heure -> liste de cellules`, même ordre que `points`).

Le service réduit la zone à `ZoneForecast(summit_point, valley_point, summit, valley)` :

- Sommet **ou** vallée incomplet : `WeatherDataIncompleteError(champ)` sur une heure, cellule
  `UnavailableWeather` sur la semaine.
- Une maille de l'anneau incomplète **hors vallée** est ignorée (elle n'entre pas dans le score).
- Un nombre de mailles ou une réponse sans bloc `hourly` inattendus : `ValueError` (un appel
  mal formé n'est pas une donnée absente).

## Cache

| Clé | Contenu | TTL |
|-----|---------|-----|
| `weather:v2:area:{lat}:{lng}:{date}:{hour}` | `ZoneForecast` (sommet + vallée seulement) | 1 800 s |
| `weather:v2:area:week:{lat}:{lng}:{start}` | semaine de `ZoneForecast` / cellules indisponibles | 1 800 s, **120 s** si une cellule est indisponible |

On ne met en cache que la zone réduite, pas les 9 mailles. Une entrée illisible ou d'une ancienne
forme (champ absent, mauvaise structure) compte comme un **miss** et est relue chez le fournisseur,
y compris pour les clés `weather:v2:*` du sommet : le format de `WeatherData` a gagné trois champs
et les anciens niveaux n'étaient pas filtrés sous le sol. Aucune action manuelle de purge n'est
nécessaire au déploiement.

## Quota Open-Meteo

Sources officielles :

- Tarifs et limites : <https://open-meteo.com/en/pricing> (gratuit : 600 appels par minute, 5 000
  par heure, 10 000 par jour, 300 000 par mois ; un appel est pondéré s'il demande plus de 10
  variables ou plus de 2 semaines).
- Formule de pondération pour plusieurs points :
  <https://openmeteo.substack.com/p/weather-data-for-multiple-locations> : le poids d'un appel est
  `nombre de points × (jours / 14) × (variables / 10)`, chaque facteur étant au minimum 1 pour les
  appels courts ou à peu de variables.
- Appel multi-points (`latitude=a,b,...&longitude=a,b,...`, réponse en liste) et champ `elevation` :
  <https://open-meteo.com/en/docs>.

| Appel | Points | Variables | Poids |
|-------|--------|-----------|-------|
| Sommet seul, avant (V0 / 11.1) | 1 | 21 | 1 × 2,1 = **2,1** |
| Sommet seul, après (8 niveaux) | 1 | 31 | 1 × 3,1 = **3,1** |
| Zone (sommet + anneau) | 9 | 31 | 9 × 3,1 = **27,9** |

À la limite gratuite de 10 000 par jour, une zone coûtant 27,9 correspond à environ **358** appels
de zone par jour (contre environ 3 200 appels sommet seul après la story), soit environ 13 fois
moins de marge qu'un appel sommet seul. Magnus évite 8 variables par point : sans lui, 39 variables
= 3,9 par point et 35,1 par zone.

Le cache Redis absorbe l'essentiel : une zone n'est rechargée qu'une fois toutes les 30 minutes par sommet,
heure et date.

**Conséquence de conception** : les endpoints ne sont pas câblés sur l'appel de zone (voir plus
haut). Avant la 11.4, évaluer si le gain justifie le coût (zone à 27,9 par miss de cache) ou si la
vallée doit être pré-calculée ou partagée entre sommets proches.

## Effet mesuré

### Table d'or V0 (`tests/fixtures/score_v0_golden.json`, 687 cas)

Aucun écart. `calculate_score` n'est pas modifié et le test d'or construit les `WeatherData`
directement, sans passer par le fournisseur. Les trois nouveaux champs ont une valeur par défaut
`None` qui n'entre dans aucun calcul. Le test d'or passe donc sans toucher à la table.

### Cas du 6/12/2026 au Moucherotte, 12 h (`tests/fixtures/open_meteo_2026-12-06_moucherotte.json`)

Relevé réel de la zone (sommet + 8 points), rejoué par le fournisseur.

| | Sommet (1862 m) | Vallée (213 m) |
|---|---|---|
| Niveaux conservés | 800, 700 hPa (les plus bas sont sous le sol) | 1000, 975, 950, 925, 900, 850, 800, 700 hPa |
| Base des nuages (`cloud_base`) | `None` (aucun niveau saturé) | **294 m** (1000 hPa saturé) |
| `cloud_cover_low` | 0 % | 100 % |
| `pressure_msl` | 1033,6 hPa | 1036,8 hPa |
| Écarts T - Td en vallée | | 1000 hPa : 0,88 ; 975 : 0,14 ; 950 : 0,0 ; 925 : 4,3 |

Le résultat du score **ne change pas** : le sommet donne toujours 0 / `none` /
`score.context.none.clear_sky` avec `cloud_base = None`, parce que la formule ne lit que le sommet.
C'est attendu. Ce que la story apporte, c'est la preuve que la donnée existe : la vallée est
saturée de 294 m jusqu'à environ 700 m (1000, 975 et 950 hPa avec un écart T - Td inférieur à 2 °C, 100 % de nuages bas), sous
le sommet à 1862 m. C'est exactement la mer de nuage vue sur le terrain. Le test
`test_fixture_zone_moucherotte_6_decembre_a_12h` fige ces valeurs ; la 11.4 les consommera.

## Fichiers

| Fichier | Rôle |
|---------|------|
| `app/domain/valley_profile.py` (nouveau) | `ring_points`, `dew_point_magnus`, `is_underground`, `select_valley` : fonctions pures |
| `app/domain/weather_types.py` | `WeatherData` + 3 champs optionnels ; `AreaPoint`, `ForecastArea`, `WeekForecastArea`, `ZoneForecast` ; 2 méthodes abstraites |
| `app/services/weather_providers/open_meteo.py` | 8 niveaux, 31 variables, `elevation` de maille, filtre sous le sol, appel multi-points |
| `app/services/weather.py` | `get_forecast_area`, `get_week_forecast_area`, cache `weather:v2:area:*`, lecture de cache robuste |
| `tests/fixtures/open_meteo_2026-12-06_moucherotte.json` + `generate_open_meteo_area_fixture.py` | relevé réel de la zone du 6/12 |

## Tests

- `tests/test_valley_profile.py` : anneau (distance, cap, longitude, repli ±180), Magnus (valeur
  de référence, saturation, bornes, valeurs invalides), niveau sous le sol, sélection de vallée.
- `tests/test_open_meteo.py` : 8 niveaux, filtre sous le sol (sans valeur par défaut), champ
  critique absent, appel unique à 9 points, semaine 63 cellules par maille, rejeu du 6/12.
- `tests/test_weather.py` : cache hit / miss, clés, TTL, TTL dégradé, sommet ou vallée incomplet,
  maille de l'anneau incomplète ignorée, entrée de cache illisible ou ancienne forme = miss.
- `tests/features/test_feature_score_incomplete_weather_flow.py` : les flux `/score` et
  `/score/week` alimentés par le nouveau payload de 8 niveaux (résultat inchangé).
- Couverture : 100 % sur `valley_profile.py`, `weather_types.py`, `weather.py` et
  `open_meteo.py`.

## Reste pour la story 11.4

- Câbler `/score` et `/score/week` (et les alertes favoris) sur `get_forecast_area` et
  `get_week_forecast_area`, après décision sur le coût de quota (27,9 par miss de cache).
- Faire entrer le profil de vallée dans le calcul (base des nuages vue depuis la vallée, couche
  sous le sommet) : changement métier de la formule, à valider avec Alex avant de coder.
- Mettre à jour la table d'or V0 **délibérément** pour les cas dont le verdict change, avec l'écart
  expliqué ligne à ligne.
- Décider si la vallée doit être pré-calculée ou partagée entre sommets voisins pour réduire
  l'appel.
