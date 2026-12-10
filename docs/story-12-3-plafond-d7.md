# Story 12.3 : plafond D7 revu (couvercle au-dessus de la couche)

## Pourquoi

En V1, le score est plafonné à `low` 39 (et ne peut pas être `high`) quand il n'y a « pas
d'inversion ». La règle demandait deux choses à la fois :

1. un air plus chaud au-dessus de la couche : `T(850 hPa) − T(dernier niveau saturé) > 0` ;
2. une inversion de vallée : `T(850 hPa) − T(2 m en vallée) > 0`.

La seconde condition est fausse sous un stratus. L'air sous la couche est brassé, il suit un
gradient proche de l'adiabatique, et `T850 − T2m` est négatif sur 6 des 8 mers vues à la webcam
(étude Epic 12, section 2, point 3). Sur le jeu de réglage, la porte `C_pas_inversion` (seule ou
combinée) bloquait 37 des 110 mers ratées.

## Règle retenue

**Il y a un couvercle si l'air à 850 hPa est au moins 1 °C plus chaud que le haut de la couche.**

- Mesure : `LowLayer.inversion_c` (inchangée), soit `T(850 hPa) − T(dernier niveau saturé)`, ou
  le premier niveau au-dessus si 850 hPa n'est pas au-dessus de la couche. Brouillard au sol :
  `T850 − T2m`, la seule mesure disponible (le brouillard n'est jamais `high`).
- Seuil : `LID_INVERSION_MIN_C = 1.0` (`app/domain/score_components.py`) ;
  `inversion_absent(inversion_delta_c)` ne prend plus l'indicateur de vallée.
- `T850 − T2m` n'est plus exigé. Il reste dans la réponse de l'API (`valley_inversion_c`) et
  renforce toujours la composante inversion au-delà de 3 °C.

**Raison physique.** Entre le haut de la couche et 850 hPa (300 à 1000 m), un air saturé et
brassé se refroidit de 2 à 6 °C. Si l'air y est au contraire au moins 1 °C plus chaud, une vraie
inversion couvre la couche et l'empêche de monter. Un écart plus faible reste dans le bruit du
modèle, et une inversion aussi faible est rompue par le brassage de la journée.

## Variantes écartées (simulées sur le banc, mêmes créneaux)

| Variante | Réglage : détectées, justes | Validation : détectées, justes |
|---|---|---|
| V1 | 39/149, 39/48 (81 %) | 38/118, 38/51 (75 %) |
| C4 : aucune inversion exigée | 50/149, 50/69 (72 %) | 51/118, 51/74 (69 %) |
| Couche > 0 °C, sans la vallée | 45/149, 45/58 (78 %) | 48/118, 48/64 (75 %) |
| Couche >= 0,5 °C | 45/149, 45/57 (79 %) | 47/118, 47/63 (75 %) |
| 1er niveau au-dessus > 0 °C (« juste au-dessus ») | 45/149, 45/57 (79 %) | 47/118, 47/67 (70 %) |
| Maximum jusqu'à 850 hPa >= 1 °C | 44/149, 44/53 (83 %) | 43/118, 43/61 (70 %) |
| **Couche >= 1 °C (retenue)** | **44/149, 44/53 (83 %)** | **43/118, 43/56 (77 %)** |
| Couche >= 1,5 °C | 41/149, 41/48 (85 %) | 36/118, 36/48 (75 %) |
| V1 ou couche >= 1 °C | 45/149, 45/55 (82 %) | 45/118, 45/59 (76 %) |
| Couche >= 1 °C et 850 hPa sec (HR <= 80 %) | identique à la règle retenue | identique |

- **Mesurer « juste au-dessus » du haut de couche** (premier niveau, ou maximum jusqu'à 850 hPa)
  ajoute des fausses alertes en validation, à Chambéry : couche à 975 hPa, air plus chaud juste
  au-dessus, puis refroidissement normal jusqu'à 850 hPa. C'est une inversion de surface mince,
  qui ne couvre pas la couche jusqu'au relief. La différence à 850 hPa reste le meilleur témoin.
- **Seuil à 0 ou 0,5 °C** : les annonces justes du réglage passent sous 81 %.
- **Seuil à 1,5 °C** : la validation perd des mers par rapport à V1.
- **Garder la voie par la vallée** (« V1 ou couche >= 1 °C ») détecte une ou deux mers de plus,
  mais réintroduit `T850 − T2m` et coûte en annonces justes sur les deux jeux.
- **Critère « plus sec au-dessus »** : sans effet mesurable sur les deux jeux (le niveau
  au-dessus d'une couche est déjà non saturé par construction). Non ajouté.

## Chiffres avant et après (banc, alerte = `high`, 9 h, 12 h, 15 h)

À compléter avec la mesure réelle du banc (`replay_score.py truth`) après implémentation.

## Limites connues

- Le seuil de 1 °C est réglé sur 1020 créneaux d'octobre à décembre 2026 et vérifié sur
  915 créneaux de novembre et décembre 2025 : à confirmer sur d'autres saisons.
- La mesure dépend de la résolution verticale du profil (8 niveaux, 450 m entre 900 et
  850 hPa). La 12.2 ajoute le niveau 875 hPa : la référence reste 850 hPa, la règle ne change
  pas, mais une couche dont le haut passe à 875 hPa mesure son couvercle sur une épaisseur plus
  faible.
- Les fausses alertes restent surtout à 9 h (stratus matinal mal placé par le modèle) : la
  règle ne les traite pas.
- `docs/contexte/score.md` (repo racine) décrit encore l'ancienne règle (lignes D7, cap n° 1,
  verdict `high`) : à mettre à jour au moment de la combinaison des branches.
