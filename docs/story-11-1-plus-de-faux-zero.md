# Story 11.1 — Backend : plus de faux zéro

## Objectif

Le score V0 fabriquait des valeurs : `cloud_base = 5000` quand aucun niveau n'était saturé, et des
valeurs par défaut (0, etc.) quand Open-Meteo ne renvoyait pas un champ. Un trou de données
devenait un « 0 % » crédible. Cette story supprime ces inventions : une donnée absente est dite
absente.

Rupture de contrat assumée (décision D2, aucune compatibilité). Les poids, seuils, plafonds et la
formule ne changent pas (décision D1 : deux sorties visibles, une cellule technique « indisponible »).

## Avant / après

| Sujet | Avant (V0, 1.2.0) | Après (1.3.0) |
|-------|-------------------|---------------|
| Aucun niveau saturé | `cloud_base = 5000` | `cloud_base = null` |
| Champ Open-Meteo absent ou null | valeur par défaut silencieuse | `WeatherDataIncompleteError(champ)` |
| `/score` donnée critique manquante | score calculé sur du faux | 503 `WEATHER_UNAVAILABLE` |
| `/score/week` donnée manquante | cellule calculée sur du faux | cellule `available: false`, `score: null` |
| Code `none.cloud_base_above_summit` | unique | `none.clear_sky` / `none.overcast_summit` |
| Clés Redis | `weather:*`, `weather:week:*` | `weather:v2:*`, `weather:week:v2:*` |
| `predictions.cloud_base` | NOT NULL | nullable |

## Contrat

Cellule disponible (`/score`, ou cellule de `/score/week`) : mêmes champs qu'avant, plus
`"available": true`, et `cloud_base` / `conditions.cloud_base_m` / `cloud_layer_viz.cloud_base`
peuvent valoir `null`.

```json
{ "available": true, "score": 0, "verdict": "none",
  "reason_code": "score.context.none.clear_sky",
  "conditions": { "cloud_base_m": null } }
```

Cellule indisponible (uniquement dans `/score/week`, sans ligne `predictions`) :

```json
{ "available": false, "score": null,
  "reason_code": "score.unavailable.weather_incomplete",
  "missing_field": "cloud_cover_low" }
```

`/score` : même cas = HTTP 503, `{"detail": "...", "code": "WEATHER_UNAVAILABLE"}`.

## Quels champs sont critiques

Un champ « critique » absent, hors tableau, `null`, booléen ou non numérique rend la cellule
indisponible (`WeatherDataIncompleteError(champ)`). Un horodatage manquant pour (date, heure)
la rend aussi indisponible, avec `missing_field = "time"` (seule cette cellule, pas la semaine) ;
un horodatage `null` dans la liste est ignoré, ce qui ramène au même cas. Seule l'absence totale
de la liste `time` fait échouer la requête (503).

**Heure lue par son horodatage, y compris pour `/score`.** `get_forecast` ne prend plus l'heure
comme index : un jour de changement d'heure compte 23 ou 25 valeurs (Europe/Paris). Avant, le
25/10 à 6 h, `/score` lisait 5 h et pouvait contredire `/score/week` ; le 28/03 à 23 h, il
renvoyait un 503. `/score` et `/score/week` lisent maintenant la même cellule.

- **`temperature_2m` n'est plus critique.** Il n'entre pas dans le calcul :
  `WeatherData.temperature_2m: float | None`, lu sans erreur s'il manque. Il redeviendra critique
  quand une story l'utilisera (sans doute 11.4, profil de vallée).
- **Niveaux 800 et 700 hPa : comportement strict conservé.** Ils servent au balayage Skew-T. Un
  niveau manquant pourrait masquer une couche saturée et fabriquer un faux « aucun niveau
  saturé » (`cloud_base = null`) : mieux vaut une cellule indisponible qu'un faux zéro.

## Codes de raison (barrière « aucun nuage sous le sommet »)

- `none.clear_sky` : `cloud_cover_low < 45` (prioritaire, y compris si `cloud_base` est null).
- `none.overcast_summit` : `cloud_cover_low >= 45` et (`cloud_base` null ou `>= altitude du sommet`).
- Supprimés : `none.cloud_base_above_summit` et `low_cloud_cover` (fusionné dans `clear_sky`).

Scores et verdicts numériques inchangés : test de non-régression sur une table de 672 cas V0
(`tests/fixtures/score_v0_golden.json`, où `None` remplace 5000). Le 6/12 au Moucherotte donne
toujours 0 / `none`, mais avec `clear_sky` ; la vraie correction viendra en 11.3 / 11.4.

## Cache

Nouvelles clés `weather:v2:{lat}:{lng}:{date}:{hour}` et `weather:week:v2:{lat}:{lng}:{start}` :
aucune ancienne entrée contenant 5000 n'est relue (les anciennes expirent seules, TTL 30 min).
Une cellule indisponible est sérialisée (`missing_field`) et restaurée à la lecture.

TTL de la semaine (`app/services/weather.py`) :

- semaine complète : `WEEK_CACHE_TTL` = 1 800 s (inchangé) ;
- au moins une cellule `UnavailableWeather` : `WEEK_CACHE_TTL_DEGRADED` = 120 s, pour qu'un trou
  fournisseur transitoire ne soit pas servi 30 minutes à tous les utilisateurs du sommet (revue
  sécurité). Le TTL d'une heure seule (`weather:v2:*`) reste 1 800 s : une heure incomplète lève
  une erreur et n'est jamais mise en cache.

## Analytics

L'événement PostHog `score_week_calculated` garde `cell_count`, qui compte désormais les cellules
calculées (63 moins les indisponibles), et ajoute `unavailable_count` (0..63, autorisé dans la
liste blanche de `app/services/analytics.py`). Le suivi du taux de cellules indisponibles se fait
donc dans PostHog, pas seulement dans les logs.

## Migration

`alembic/versions/f3a4b5c6d7e8_make_prediction_cloud_base_nullable.py` (après `e7f8a9b0c1d2`) :
`predictions.cloud_base` devient nullable. Downgrade : les NULL reprennent l'ancienne sentinelle 5000 puis NOT NULL.
Vérifiée sur base vide (Postgres 16 : upgrade head, downgrade -1, upgrade head).

## Fichiers touchés

`app/domain/{weather_types,score,score_context,score_components}.py`,
`app/services/weather_providers/open_meteo.py`, `app/services/weather.py`,
`app/schemas/score.py` (union discriminée par `Field(discriminator="available")` : une cellule sans `available` est rejetée à la validation), `app/api/v1/endpoints/score.py`, `app/models/prediction.py`, migration,
`http/score.http`.

## Tests

`test_score` (nullable ; non-régression V0 sur 687 cas : grille de 672 + 15 cas limites de seuils
autour de 44,9/45/45,1/54,9/55/55,1 % de couverture, sommet - 151/-150/-149/-1/0, vent 19,9/20/20,1,
inversion nulle ; table régénérable avec `tests/fixtures/generate_score_v0_golden.py`, à exécuter
contre le code de `develop`), `test_score_context_*`, `test_open_meteo` (champs critiques
absents/null, tableau court, non numérique, semaine avec une cellule cassée, fixture Moucherotte),
`test_weather` (clés v2, aller-retour cache, TTL 1 800 s / 120 s), `test_schemas_score` (union discriminée sur `available`, visible dans l'OpenAPI), `test_api_score` (503, semaine
partielle), `test_prediction_model`, `test_migration_prediction_cloud_base_nullable`,
`tests/features/test_feature_score_incomplete_weather_flow.py`.
