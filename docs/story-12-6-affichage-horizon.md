# Story 12.6 — Backend : affichage selon l'horizon

## Pourquoi

Le banc de vérité (story 12.0) ne valide le score que de J0 à J+2 : au-delà, les modèles météo
perdent la couche basse et l'inversion, deux entrées décisives de la formule. Décision
d'Alexandre (2026-12-09) : le score est fiable de J0 à J+2 ; au-delà, l'app avertit.

La règle D1 interdit un verdict « incertain » : le verdict reste celui de la formule à tout
horizon. On ajoute seulement une information d'horizon que l'app affiche.

## Règle retenue

Module pur `app/domain/forecast_horizon.py` :

| Élément | Valeur |
|---|---|
| `FULL_RELIABILITY_MAX_DAYS` | `2` (constante serveur : modifiable sans mise à jour de l'app) |
| `horizon_days(target_date, now)` | écart en jours **calendaires Europe/Paris** entre aujourd'hui et la date demandée ; 0 = aujourd'hui, négatif pour un jour passé |
| `forecast_reliability(days)` | `"full"` si `days <= 2` (jour passé compris), `"trend"` au-delà |

Le jour calendaire est celui de Paris, comme les alertes push (`favorite_alerts.target_alert_date`)
et la présentation du score : à 00 h 30 à Paris (23 h 30 UTC la veille), « aujourd'hui » est déjà
le nouveau jour.

## Contrat (additif)

Chaque cellule calculée, dans `/score` et dans `/score/week`, gagne deux champs :

```json
{ "available": true, "score": 72, "verdict": "high", "...": "...",
  "horizon_days": 3, "forecast_reliability": "trend" }
```

- Le verdict, le score et les codes i18n ne changent pas avec l'horizon (test de flux : même météo
  chaque jour, même verdict chaque jour).
- Les cellules indisponibles de `/score/week` (`available: false`) sont inchangées : elles
  n'affichent aucun verdict, donc aucun avertissement.
- **Compatibilité avec l'app 1.0.2 en prod** : vérifiée dans `origin/main` du mobile.
  `normalizeWeekPayload` ne contrôle que les clés de dates et d'heures ; `normalizeScoreResponse`
  recopie les champs connus et ignore les autres. Les deux nouveaux champs sont donc ignorés par
  1.0.2, sans erreur. Le test de flux vérifie aussi que toutes les clés lues par 1.0.2 restent là.

## Autre changement : date impossible sur `/score`

`date` est contrôlée par un motif `AAAA-MM-JJ`, mais `2026-02-30` le respecte. Avant, une telle date
partait chez le fournisseur et finissait en 503 `WEATHER_UNAVAILABLE`. Elle est maintenant
refusée avant tout calcul : **422 `VALIDATION_ERROR`**, et le check du jour est rendu
(`refund_quota`), comme pour un 404 ou un 503.

## Alertes push

Les alertes favoris portent sur le lendemain 6 h (J+1) : toujours `full`. Aucun changement, mais
un test de garde (`test_alerts_only_announce_a_fully_reliable_day`) échouera si la cible des
alertes passe un jour au-delà de la limite.

## Fichiers

| Fichier | Rôle |
|---|---|
| `app/domain/forecast_horizon.py` | constante, `horizon_days`, `forecast_reliability` |
| `app/schemas/score.py` | `ScoreResponse.horizon_days`, `ScoreResponse.forecast_reliability` |
| `app/api/v1/endpoints/score.py` | calcul de l'horizon par requête (`/score`) et par jour (`/score/week`), 422 sur date impossible |
| `tests/test_forecast_horizon.py` | jour Paris, jour passé, limite J+2 / J+3 |
| `tests/test_schemas_score.py` | champs requis, valeur hors `full`/`trend` refusée |
| `tests/test_api_score.py` | J0 et J+2 `full`, J+3 `trend` avec le même verdict, 422 + remboursement, semaine |
| `tests/features/test_feature_score_horizon_flow.py` | flux semaine complet (vrai provider, vrai service) |
| `tests/test_domain_favorite_alerts.py` | garde : une alerte ne porte jamais sur une tendance |
| `http/score.http` | requêtes J0, J+2, J+3, semaine, date impossible |

## Tester à la main

`http/score.http`, section 12.6 (dates calculées par REST Client avec `$localDatetime`) :

1. J0 et J+2 : `"forecast_reliability": "full"`.
2. J+3 : `"forecast_reliability": "trend"`, verdict calculé normalement.
3. Semaine : J0 à J+2 en `full`, J+3 à J+6 en `trend`.
4. `date=2026-02-30` : 422 `VALIDATION_ERROR`, le quota du jour n'est pas consommé.

## Limites connues

- La limite J+2 vient de la décision produit et du banc (validé de J0 à J+2), pas d'une mesure de
  la justesse au-delà : le banc ne capture pas encore J+3 et plus.
- `horizon_days` dépend de l'heure du serveur : un client qui garde une réponse en cache (cache
  offline mobile, 3 h) peut afficher un horizon d'un jour de trop juste après minuit. Sans effet
  sur la sécurité : l'avertissement apparaît au pire un jour plus tôt qu'il ne faudrait.
