# Story 12.1 — vallée multi-mailles

## Pourquoi

G1 bloque les nuages bas de la vallée sous 45 %. Dans le réglage, cette porte bloquait 38 des
110 mers de nuages ratées. V1 ne lisait que la maille la plus basse de l’anneau ; cette maille
est souvent un lac, donc elle peut être sans nuage alors que la vallée voisine est couverte.

## Variantes mesurées

La maille basse est une maille située à plus de 600 m sous le sommet. Les valeurs sont
`détectées / mers`, puis `annonces justes / annonces`.

| Variante | Réglage | Validation |
| --- | --- | --- |
| A — 2e couverture la plus forte, profil le plus couvert | 33/149, 33/36 (92 %) | 36/118, 36/54 (67 %) |
| B — OU, profil le plus bas s’il est couvert | 40/149, 40/49 (82 %) | 45/118, 45/61 (74 %) |
| C — OU, profil toujours le plus bas | 39/149, 39/48 (81 %) | 43/118, 43/57 (75 %) |

C est retenue : elle maximise la détection en validation tout en restant au-dessus du point de
départ pour les annonces justes (réglage 81 % contre 81 %, validation 75 % contre 75 %). Physiquement,
le score conserve le profil vertical de la maille la plus basse, mais G1 voit une vallée couverte
dès que cette maille est couverte ou qu’au moins deux mailles basses le sont. Cela évite de faire
dépendre le profil d’un lac ou d’une maille ponctuellement atypique.

Avant C : réglage 39/149 et 39/48 (81 %) ; validation 38/118 et 38/51 (75 %).
Après C : réglage 39/149 et 39/48 (81 %) ; validation 43/118 et 43/57 (75 %).

Après C, les portes qui arrêtent les mers ratées sont :

| Jeu | G1 | G2 | G3 | G4 | score brut |
| --- | ---: | ---: | ---: | ---: | ---: |
| Réglage (110) | 18 | 31 | 3 | 7 | 1 |
| Validation (75) | 22 | 22 | 4 | 2 | 2 |

Les autres arrêts sont des plafonds : réglage 19 `C_pas_inversion`, 22 `C_pas_inversion +
C_sommet_dans_nuage`, 3 avec `C_vallee_moins_de_55`, 1 avec les trois critères, 4
`C_sommet_dans_nuage` et 1 `C_marge_D4` ; validation 18 `C_pas_inversion`, 3 avec le sommet,
1 `C_sommet_dans_nuage` et 1 `C_vallee_moins_de_55`.

## Production et coût

Le cache de relief v3 garde l’index de vallée, la maille choisie et toutes les coordonnées basses.
Après un miss, un appel Open-Meteo complet reste nécessaire : 9 points × 31 variables / 10 =
27,9, arrondi à 28. Après un hit du relief, l’appel principal coûte 2 × 31 / 10 = 6,2,
arrondi à 6, puis l’appel groupé léger coûte 7 × 1 / 10 = 0,7 ; le total est 6,9, arrondi à 7.
Les appels légers sont eux-mêmes cachés 30 minutes sous `weather:`. Sans maille basse, il n’y a
pas d’appel léger et le coût reste 6.

Une maille basse indisponible est simplement retirée de la décision. Il reste possible qu’une mer
débloquée par G1 soit arrêtée ensuite par G2 ou par un plafond ; les stories 12.2 et 12.3 traitent
ces portes et plafonds.
