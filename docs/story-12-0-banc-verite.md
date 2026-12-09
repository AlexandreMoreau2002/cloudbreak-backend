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

Renseignés après le premier passage complet (tâche 13 du plan) : calibrage, puis V0 / V1 /
repère sur le réglage et la validation, avec la répartition des mers ratées par porte.
