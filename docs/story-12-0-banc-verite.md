# Story 12.0 — Banc de vérité

## Pourquoi

Le banc 11.5 comparait V1 à des étiquettes posées à la main sur une poignée de jours. Pour
viser 75 % de mers détectées et 85 % d'annonces justes (seuil de MEP, Epic 12), il faut juger
le score sur des centaines de créneaux, bassin par bassin et horizon par horizon (J0 à J+2).

## Ce que fait le banc

1. **Vérité** (`scripts/replay/truth.py`) : pour chaque créneau (bassin, jour, heure locale),
   « mer sûre », « pas de mer sûre » ou « douteux », à partir du METAR de l'aéroport et d'une
   station d'altitude. Une étiquette webcam (`docs/fiabilite-meteo/suivi/cas.csv`) prime.
2. **Prévisions** : captures historiques longues (`capture_open_meteo.py --output-dir`) et
   capture prospective du jour (`capture_forecast.py`, J0 → J+2), avec le niveau 875 hPa.
3. **Jugement** (`replay_score.py truth`) : V0, V1 et le repère simple, par horizon, bassin et
   jeu ; pour chaque mer ratée, la porte de la chaîne V1 qui a bloqué (`replay/gates.py`).
   La commande évalue **un modèle à la fois** : elle refuse deux prévisions au même horizon
   pour un même créneau.
4. **Calibrage** (`replay_score.py truth-check`) : accord de la règle automatique avec la
   webcam ; la vérité automatique n'est retenue que si l'accord atteint 90 % en gardant au
   moins la moitié des cas.

## Seuil de mise en production

Le seuil (75 % des mers détectées, 85 % d'annonces justes) se lit **par horizon** (J0, J+1,
J+2), **sur le jeu de test et sur le direct seulement**. Les jeux de réglage et de validation
servent à régler et à vérifier : on n'y lit jamais le seuil.

Le jeu de test est dans le passé : il n'a que des relevés « historical forecast » (premières
heures de chaque run), donc il ne juge qu'un horizon proche de J+0, affiché « test historique
(≈ J+0) ». J+1 et J+2 ne se jugent que sur le direct, et seulement sur les prévisions capturées
le jour même (`capture_forecast.py`) : un relevé historique du direct ne compte pas pour le seuil.

## Règle anti-triche

| Jeu | Dates | Usage |
|---|---|---|
| réglage | 2026-10-01 → 2026-12-07 | on règle ici |
| validation | 2025-11-01 → 2025-12-31 | on vérifie ici |
| test | 2026-01-01 → 2026-03-31 | `--final --version`, tracé dans `suivi/usage-jeu-test.csv` |
| direct | depuis 2026-12-08 | captures prospectives, protocole bihebdomadaire |

## Bassins

Grenoble (Moucherotte, LFLS, Chamrousse), Chambéry (Revard, LFLB, Mont du Chat), Annecy
(Crêt de Châtillon, LFLP, Mont du Chat), Genève (La Dôle, LSGG, La Dôle MeteoSwiss),
Clermont (Puy de Dôme, LFLC, Chastreix). Configuration : `scripts/replay/basins.json`.

## Données

Tout ce qui est téléchargé ou capturé va dans `data/bench/` (non versionné). Les captures de
prévision (`data/bench/forecast/`) ne se recréent pas : ne jamais les supprimer.

## Premiers chiffres

Premier passage complet le 2026-12-09, alerte à partir de `high`, créneaux de 9, 12 et 15 h.

### Calibrage

`replay_score.py truth-check` compare la règle automatique aux 43 étiquettes webcam.

| Webcam \ règle automatique | mer sûre | pas de mer sûre | douteux |
|---|---|---|---|
| mer visible du sommet | 6 | 1 | 1 |
| sommet dans le nuage | 0 | 9 | 2 |
| ciel dégagé | 2 | 13 | 2 |
| incertain | 1 | 2 | 4 |

Avec les seuils retenus (sec ≤ 85 %, nuage ≥ 97 %), la règle tranche 31 des 36 cas nets et
s'accorde avec la webcam sur 28 d'entre eux (90 %). Elle passe donc la règle d'acceptation (90 %
d'accord, 50 % de couverture). Quand une étiquette webcam existe, c'est elle qui fait foi.

### Réglage (2026-10-01 → 2026-12-07)

1020 créneaux : 149 mers sûres, 703 pas de mer sûres, 168 douteux.

| Méthode | Mers détectées | Annonces justes |
|---|---|---|
| V0 (score d'avant l'Epic 11) | 0 / 149 (0 %) | aucune annonce |
| V1 (score actuel) | 39 / 149 (26 %) | 39 / 48 (81 %) |
| Repère (méthode de l'étude) | 60 / 149 (40 %) | 60 / 94 (64 %) |

V1 par bassin : Annecy 45 %, Genève 33 %, Clermont 32 %, Chambéry 15 %, Grenoble 9 %. Les 9
fausses alertes tombent toutes à 9 h.

### Validation (2025-11-01 → 2025-12-31)

915 créneaux : 118 mers sûres, 625 pas de mer sûres, 172 douteux.

| Méthode | Mers détectées | Annonces justes |
|---|---|---|
| V0 | 0 / 118 (0 %) | 0 / 1 |
| V1 | 38 / 118 (32 %) | 38 / 51 (75 %) |
| Repère | 67 / 118 (57 %) | 67 / 103 (65 %) |

V1 par bassin : Genève 42 %, Annecy 38 %, Chambéry 33 %, Clermont 17 %, Grenoble 6 %. Sur les 13
fausses alertes, 7 tombent à Chambéry et 8 à 9 h.

### Pourquoi V1 rate des mers

La porte est la première condition qui bloque l'alerte, dans l'ordre de `scripts/replay/gates.py`.
Quand deux plafonds tombent sur le même créneau, la ligne les nomme tous les deux.

| Porte | Réglage (110 ratées) | Validation (80 ratées) | Story |
|---|---|---|---|
| G1 maille de vallée sans nuages bas | 38 | 37 | 12.1 |
| Plafond « pas d'inversion », seul | 13 | 17 | 12.3 |
| Plafonds « pas d'inversion » et « sommet dans le nuage » | 22 | 3 | 12.2, 12.3 |
| Plafond « sommet dans le nuage », seul | 4 | 1 | 12.2 |
| G2 aucune couche saturée | 20 | 12 | 12.2 (875 hPa), 12.4, 12.5 |
| G4 couche au-dessus du sommet | 7 | 2 | 12.2 (haut interpolé) |
| Autres (G3, vallée < 55 %, marge D4, score brut) | 6 | 8 | — |

La vallée lue sur une seule maille, souvent un lac ou un fond sans nuage dans le modèle, explique
à elle seule un tiers des mers ratées sur les deux jeux. Le jeu de test (2026-01-01 → 2026-03-31)
est capturé mais reste fermé jusqu'à la recette (12.7).
