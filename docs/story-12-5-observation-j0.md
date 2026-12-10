# Story 12.5 — Observation J0

## Pourquoi

V1 voit parfois trop tard une mer de nuages qui existe déjà. Une observation récente du
plafond METAR de l'aéroport du bassin et de l'humidité de la station d'altitude peut donc
confirmer la situation avant le créneau du sommet.

L'observation est une aide au verdict V1, pas une nouvelle vérité indépendante :

```text
METAR + station d'altitude, avant H
              |
              v
       mer / pas de mer / doute
              |
              +----> combinaison avec V1 ----> annonce J0
```

## Règle

`MAX_LEAD = 2 h` : une observation ne peut être utilisée que si elle est faite au plus deux
heures avant le créneau jugé. Le banc refuse un délai inférieur à 2 h, car il risquerait de
lire la vérité du créneau lui-même. Les variantes à 3 h sont conservées comme comparaison,
mais elles sont moins fiables et ne sont pas la règle de production.

Les tests vérifient explicitement l'absence de fuite temporelle : pour le créneau de 12 h,
le METAR de 12 h (et sa station) est ignoré ; seule l'observation de 10 h est classée.
Une observation est classée avec les mêmes seuils que la vérité automatique.

## Résultats

Compteurs : `détectées / mers sûres`, puis `annonces justes / annonces`. Les résultats portent
sur les créneaux historiques J0, avec `--hours 9 12 15`.

| Jeu | V1 | obs_2h | v1-veto_2h | obs_3h | veille |
|---|---:|---:|---:|---:|---:|
| réglage (149 mers) | 39/149 ; 39/48 | 111/149 ; 111/129 | 111/149 ; 111/132 | 104/149 ; 104/138 | 59/149 ; 59/122 |
| validation (118 mers) | 38/118 ; 38/51 | 93/118 ; 93/112 | 95/118 ; 95/117 | 89/118 ; 89/117 | 51/118 ; 51/100 |

| Heure | Jeu | V1 | obs_2h | v1-veto_2h | obs_3h | veille |
|---:|---|---:|---:|---:|---:|---:|
| 9 h | réglage | 16/46 ; 16/25 | 32/46 ; 32/36 | 32/46 ; 32/39 | 32/46 ; 32/40 | 19/46 ; 19/37 |
| 12 h | réglage | 12/54 ; 12/12 | 39/54 ; 39/44 | 39/54 ; 39/44 | 36/54 ; 36/44 | 22/54 ; 22/46 |
| 15 h | réglage | 11/49 ; 11/11 | 40/49 ; 40/49 | 40/49 ; 40/49 | 36/49 ; 36/54 | 18/49 ; 18/39 |
| 9 h | validation | 20/44 ; 20/28 | 34/44 ; 34/37 | 36/44 ; 36/41 | 35/44 ; 35/42 | 21/44 ; 21/36 |
| 12 h | validation | 11/44 ; 11/15 | 32/44 ; 32/43 | 32/44 ; 32/43 | 30/44 ; 30/38 | 19/44 ; 19/38 |
| 15 h | validation | 7/30 ; 7/8 | 27/30 ; 27/32 | 27/30 ; 27/33 | 24/30 ; 24/37 | 11/30 ; 11/26 |

Le gain `obs_2h` tient donc dans les deux jeux et aux trois heures. Il est meilleur que V1
sur la détection, mais sa précision baisse parfois ; `v1-veto_2h` retire davantage de
fausses alertes sur la validation.

## Honnêteté et biais des étiquettes

La vérité automatique et l'observation utilisent volontairement les mêmes familles de
capteurs : le METAR de l'aéroport et la station d'altitude du bassin. Cela rend la mesure
utile pour vérifier la cohérence de la règle, mais peut favoriser l'observation : elle
rejoue une partie des mêmes signaux que l'étiquette automatique.

Contrôle contre les étiquettes webcam (`docs/fiabilite-meteo/suivi/cas.csv`, 2026-12-10) :
35 créneaux de 12 h tranchés sur photo (novembre et décembre 2026, jeu de réglage ;
« uncertain » écarté ; « clear » et « summit_in_cloud » comptés sans mer), comparés à la
classe de l'observation faite 2 h avant :

| Photo \ observation | mer | pas de mer | douteux |
|---|---:|---:|---:|
| mer visible (8) | 5 | 2 | 1 |
| pas de mer (27) | 2 | 19 | 6 |

Soit 5/8 mers détectées (63 %) et 5/7 annonces justes (71 %), contre 74 % et 89 % sur le banc
au même créneau. L'écart va dans le sens d'un biais favorable à l'observation, mais
l'échantillon est trop petit pour le chiffrer : à refaire quand les étiquettes webcam auront
grossi (protocole `docs/fiabilite-meteo/suivi/protocole.md`).

## Sources lues par `fetch_truth.py`

Les bassins sont configurés dans `scripts/replay/basins.json` :

- METAR : IEM (Iowa Environmental Mesonet), endpoint ASOS CSV ; `LFLS` Grenoble, `LFLB`
  Chambéry, `LFLP` Annecy, `LSGG` Genève et `LFLC` Clermont. Le code indique un délai de
  publication de 2 h pour un mois clos. Accès sans clé dans le code ; licence non indiquée.
- Stations françaises : fichiers horaires départementaux Météo-France sur le stockage S3
  public ; Chamrousse (38), Mont du Chat (73, partagé par Chambéry et Annecy) et Chastreix
  (63). Le fichier référencé couvre 2025–2026 et le code attend un délai de publication d'un
  jour. Accès sans clé dans le code ; licence non indiquée dans le dépôt.
- Station suisse : SwissMetNet / MeteoSwiss via `data.geo.admin.ch`, station `dol` (La
  Dôle) pour Genève, avec périodes `historical_2020-2029` ou `recent`. Le code attend un
  délai de publication d'un jour. Accès public sans clé dans le code ; licence non indiquée.

Ces sources servent au banc historique. Elles ne constituent pas encore une source temps
réel de production garantie.

## Proposition d'intégration production (non codée)

1. Choisir une source temps réel autorisée et stable pour chaque bassin, après validation de
   sa licence, de son délai et de ses limites de débit.
2. Normaliser une observation par bassin et heure, puis la mettre en cache Redis avec des
   clés `weather:{basin}:{timestamp}` et un TTL court adapté au délai de publication.
3. Au calcul du score, charger l'observation la plus récente qui respecte `MAX_LEAD = 2 h`.
4. Si la source, le cache ou la normalisation échoue, appliquer V1 seul : l'observation ne
   doit jamais rendre le score indisponible.

Fichiers concernés par le travail de cette story : `app/domain/observation.py`,
`scripts/replay/observed.py`, `scripts/replay_score.py`, les tests associés et ce document.
