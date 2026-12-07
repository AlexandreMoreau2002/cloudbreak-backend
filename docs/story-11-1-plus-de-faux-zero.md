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

## Migration

`alembic/versions/f3a4b5c6d7e8_make_prediction_cloud_base_nullable.py` (après `e7f8a9b0c1d2`) :
`predictions.cloud_base` devient nullable. Downgrade : les NULL passent à 0.0 puis NOT NULL.
Vérifiée sur base vide (Postgres 16 : upgrade head, downgrade -1, upgrade head).

## Fichiers touchés

`app/domain/{weather_types,score,score_context,score_components}.py`,
`app/services/weather_providers/open_meteo.py`, `app/services/weather.py`,
`app/schemas/score.py`, `app/api/v1/endpoints/score.py`, `app/models/prediction.py`, migration,
`http/score.http`.

## Tests

`test_score` (nullable, non-régression V0), `test_score_context_*`, `test_open_meteo` (21 champs
absents/null, tableau court, non numérique, semaine avec une cellule cassée, fixture Moucherotte),
`test_weather` (clés v2, aller-retour cache), `test_schemas_score`, `test_api_score` (503, semaine
partielle), `test_prediction_model`, `test_migration_prediction_cloud_base_nullable`,
`tests/features/test_feature_score_incomplete_weather_flow.py`.
