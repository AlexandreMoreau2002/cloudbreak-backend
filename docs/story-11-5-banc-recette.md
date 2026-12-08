# Story 11.5 — Backend : banc de recette

## Objectif

Mesurer la fiabilité du score avec des chiffres, pas avec une impression : rejouer des relevés
météo réels heure par heure, comparer la V0 (avant l'Epic 11, en production), la V1 (formule
courante) et un repère très simple, puis calculer mers ratées et fausses alertes **dès qu'Alex aura
étiqueté des observations** (webcams datées, terrain). C'est de l'outillage : **aucune modification
de la formule ni de `app/`**.

## Ce que livre la story

| Fichier | Rôle |
|---------|------|
| `scripts/replay_score.py` | Commande : `rows` (heure par heure), `cases` (métriques), `models` (D6) |
| `scripts/capture_open_meteo.py` | Capture UN relevé Open-Meteo (zone sommet + anneau, 1 à 31 jours, un modèle au choix) |
| `scripts/replay/v0.py` | Copie **figée** de la V0 (origine : `develop`, 2026-12-07), autonome |
| `scripts/replay/reference.py` | Le repère simple |
| `scripts/replay/engine.py`, `metrics.py`, `report.py`, `models.py`, `cases.py` | Rejeu, métriques, rendu, comparaison de modèles, cas |
| `scripts/replay/cases.json` | Gabarit de cas observés, **étiquettes vides** |
| `tests/fixtures/replay/capture_moucherotte_*_2026-11-23_2026-12-06.json` | Deux relevés de 14 jours (`best_match`, `meteofrance_seamless`) |
| `tests/test_replay_score.py`, `tests/test_capture_open_meteo.py` | Tests, sans réseau |

## Utilisation

```bash
cd backend && source .venv/bin/activate && export PYTHONPATH=.:scripts

python scripts/replay_score.py rows                       # tableau V0 / V1 / repère
python scripts/replay_score.py rows --format csv --output /tmp/rows.csv   # ou json
python scripts/replay_score.py cases                      # métriques sur scripts/replay/cases.json
python scripts/replay_score.py models --fixtures tests/fixtures/replay    # best_match vs autre modèle

# un relevé de plus (UN appel réseau ; attendre au moins une minute entre deux appels)
python scripts/capture_open_meteo.py --peak mont-revard --start 2026-12-01 --end 2026-12-14 \
    --output tests/fixtures/replay/capture_mont-revard_best_match_2026-12-01_2026-12-14.json
```

Options communes : `--fixtures` (fichiers ou dossiers ; défaut `tests/fixtures` et
`tests/fixtures/replay`), `--hours` (défaut 6 9 12 15 18), `--model` (`best_match` par défaut, ou
`all`), `--alert-min` (verdict à partir duquel on parle d'« alerte » : `high` par défaut, ou
`medium`, `low`), `--format table|json|csv` (`csv` pour `rows` seulement), `--output`.

Relevés qui se recouvrent : une heure n'est comptée qu'une fois par sommet, variante, date et heure.
Les captures (`capture_*`) passent en premier et font foi ; les relevés d'incident d'un jour
(`tests/fixtures/open_meteo_*`) ne comptent que pour les jours qu'aucune capture ne couvre. La
commande `cases` rejoue aussi l'heure de chaque cas étiqueté, même hors `--hours`.

Le rejeu fait passer le relevé par le vrai `OpenMeteoProvider` (faux client HTTP), puis le choix de
vallée de production et `calculate_score` : c'est la chaîne de l'API. V0 est rejouée depuis le seul
point du sommet par `scripts/replay/v0.py`.

## Le repère simple

`alerte = nuages bas de la vallée >= 55 %  ET  nuages bas du sommet < 30 %`. Aucun profil vertical,
aucune inversion. Il sert à vérifier qu'un score plus fin apporte quelque chose par rapport à
« il y a des nuages bas en vallée et pas au sommet ». La vallée est la même maille que pour la V1.

## Format des cas observés (`scripts/replay/cases.json`, JSON, `version: 1`)

```json
{"id": "moucherotte-2026-12-06-12h",
 "summit": {"name": "Moucherotte", "slug": "moucherotte", "lat": 45.147603, "lng": 5.639453, "altitude": 1901},
 "date": "2026-12-06", "hour": 12,
 "basin": "Grésivaudan / Grenoble",
 "horizon_days": null,
 "source": {"type": "webcam", "reference": "URL ou description datée"},
 "label": null}
```

- `label` : `sea_visible_from_summit`, `summit_in_cloud`, `clear` ou `uncertain` ; `null` = pas
  encore étiqueté, ignoré. **À poser en regardant l'image, sans connaître le score.**
- `source.type` : `webcam`, `terrain` ou `other`.
- `horizon_days` : jours entre l'émission de la prévision et la date visée. Les relevés
  « historical forecast » rejouent des jours passés, donc `null` (« non renseigné ») tant qu'on ne
  rejoue pas de vraies prévisions anciennes.
- `date` ou `hour` à `null` : gabarit « à compléter », listé mais sans métrique.
- Un cas n'est évalué que s'il existe un relevé du même sommet (coordonnées à 0,0005° près) qui
  couvre sa date : sinon il est compté « sans relevé » et il faut lancer `capture_open_meteo.py`.

Gabarit fourni : cinq dates du Moucherotte (26/11, 28/11, 29/11, 5/12, 6/12 à 12 h, relevés déjà
présents) et un cas vide à compléter pour Revard (`mont-revard`, 1538 m), Chamechaude (2082 m),
Le Reculet (Jura, 1717 m) et Col Tournerond (Vercors sud, 1641 m, proposé comme « col isolé »).
Aucun sommet ne manque dans `peaks_data.json`. Remarques : le plan relève que le Revard est à
1 506 m dans l'app et 1 530 m chez Grand Lac ; la base a deux entrées (`mont-revard` 1538 m,
`belvedere-du-revard` 1506 m) : choisir la bonne. Le choix du Jura et du col isolé est une
proposition, à confirmer.

## Définitions des métriques (seulement sur les cas étiquetés)

Une méthode (V0, V1, repère) « alerte » si son verdict est au moins `--alert-min` (repère : sa
définition ci-dessus).

- **mer ratée** : étiquette `sea_visible_from_summit` sans alerte ;
- **fausse alerte** : étiquette `summit_in_cloud` ou `clear` avec alerte ;
- **cas incertain** : étiquette `uncertain`, compté (avec le nombre d'alertes émises dessus), jamais jugé ;
- **indisponible** : la méthode n'a pas de prédiction (cellule indisponible, D1) ; compté à part,
  ni raté ni fausse alerte ;
- taux de mers ratées = ratées / cas `sea` jugés ; taux de fausses alertes = fausses alertes / cas
  `summit_in_cloud` + `clear` jugés ;
- effectifs et métriques **par bassin** et **par horizon** (`J+n` ou « non renseigné »).

Aucun seuil de mers ratées « acceptable » n'est fixé : c'est à décider avec Alex quand des chiffres
existeront.

## Résultats sur les relevés existants (sans étiquettes : accords entre méthodes, pas de justesse)

Moucherotte, 14 jours (23/11 → 6/12/2026), `best_match`, 70 heures (6, 9, 12, 15, 18 h) :

| Méthode | Alertes (verdict `high`) | Heures concernées |
|---------|--------------------------|-------------------|
| V0 | 0 | aucune |
| V1 | 6 | 5/12 18 h (88), 6/12 à 6, 9, 12, 15, 18 h (92 à 98) |
| Repère | 11 | 28/11 et 1/12 à 6 et 9 h, 5/12 12 h et 18 h, 6/12 les cinq heures |

V1 et V0 n'ont aucune alerte commune (V0 ne donne `high` à aucune heure). V1 inclut les 6 alertes
du repère qui sont aussi les siennes ; les 5 autres alertes du repère sont V1 `low 39` (28/11 et
1/12 à 6 et 9 h : couche en vallée mais pas d'inversion de vallée, plafond D7) ou V1 `none 0` (5/12
12 h : 61 % de nuages bas en vallée, aucun niveau saturé, pas de brouillard au sol). Sur les cinq
jours de la recette 11.4 (9, 12, 15, 20 h, 20 heures) : V0 0 alerte, V1 5, repère 7.

Le 6/12, jour où une mer était visible (webcam), la V0 donne `none 0` aux cinq heures
(niveaux de pression du sommet extrapolés sous le sol), la V1 `high`. Cette observation n'est pas
encore dans `cases.json` : à étiqueter par Alex.

## Comparaison `best_match` contre `meteofrance_seamless` (D6)

Capture : `historical-forecast-api.open-meteo.com`, paramètre `models`, mêmes 31 variables, zone du
Moucherotte, 14 jours, deux appels réseau. Les noms de variables ne sont pas suffixés par le modèle
quand un seul modèle est demandé.

**Ce qui manque** : `meteofrance_seamless` renvoie `null` pour **tout le niveau 975 hPa**
(`temperature_975hPa`, `relative_humidity_975hPa`, `geopotential_height_975hPa`), sur tous les
points et toutes les heures. Les 28 autres variables sont présentes (niveaux 1000, 950, 925, 900,
850, 800, 700 hPa, `cloud_cover_low`, `pressure_msl`, etc.).

| Variante | Heures dispo. | Alertes V1 | Écart moyen de score |
|----------|---------------|------------|----------------------|
| `best_match` | 70/70 | 6 | 0 |
| `meteofrance_seamless`, provider actuel (strict) | **0/70** | 0 | n/a |
| `meteofrance_seamless`, sans le niveau 975 hPa | 70/70 | 4 | 6,9 points |

- Avec le provider tel quel, **chaque cellule serait indisponible** (champ `geopotential_height_975hPa`) :
  basculer sur ce modèle exigerait que le provider accepte un profil de 7 niveaux. Ce n'est pas fait ;
  la production reste sur `best_match`.
- Variante tolérante : 3 alertes communes, 1 alerte propre à `meteofrance_seamless`, 3 alertes de
  `best_match` manquées. Sans étiquettes, on ne sait pas lequel a raison : la comparaison de
  justesse attend les cas étiquetés. Quinze jours ne suffisent pas à conclure (une seule vraie mer).

## Limites

- Un seul sommet capturé (Moucherotte) ; les autres sommets demandent un appel de capture chacun.
- Les relevés « historical forecast » sont des analyses/prévisions courtes rejouées, pas les
  prévisions à J+3 ou J+7 que voit l'utilisateur : l'horizon reste « non renseigné ».
- V0 rejouée avec T - Td par Magnus (le relevé n'a pas `dew_point_{p}hPa`) ; la table d'or
  `score_v0_golden.json` vérifie la formule V0, pas l'extraction.
- Le repère et les seuils d'alerte sont des conventions de lecture, pas des décisions produit.
- `capture_*.json` pèse environ 0,5 Mo par relevé de 14 jours.

## Défauts de formule repérés (non corrigés, hors périmètre)

1. **5/12 12 h** : 61 % de nuages bas en vallée mais aucun niveau saturé : la V1 répond
   `none.overcast_summit`, un code qui parle d'un sommet couvert alors que la vraie raison est
   « aucune couche détectée ». Le libellé est trompeur et le repère alerte ici : à trancher avec une
   observation.
2. **28/11 et 1/12 (6 et 9 h)** : 100 % de nuages bas en vallée, sommet dégagé, mais inversion de vallée
   négative (T 850 hPa - T 2 m de -2,4 à -3,0 °C) : plafonné à `low 39`. Si une mer était visible ces
   jours-là, ce sont des mers ratées. À vérifier sur webcam avant de toucher au plafond D7.

## Ce qui attend Alex

1. Étiqueter les cas de `scripts/replay/cases.json` (webcam datée, sans regarder le score), en
   commençant par les cinq dates du Moucherotte, puis compléter Revard, Chamechaude, un sommet du
   Jura et un col isolé (10 à 20 cas au total), avec leurs dates, et demander les captures
   correspondantes (`capture_open_meteo.py`).
2. Fixer le taux de mers ratées acceptable.
3. Décider si une bascule vers `meteofrance_seamless` mérite d'être étudiée (le provider devrait
   alors accepter un niveau de pression absent).
