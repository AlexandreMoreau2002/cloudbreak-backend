# Story 12.2 — Sommet à sa vraie altitude

## Pourquoi

Le sommet réel peut être plusieurs centaines de mètres au-dessus de la maille météo qui le
représente. Une règle qui lit uniquement cette maille peut donc dire « sommet dans le nuage »
alors que le sommet domine la couche. Le haut de la couche est aussi mesuré par niveaux espacés :
prendre directement le premier niveau clair surestime le haut réel.

La story mesure donc deux idées séparément :

1. interpoler le haut entre le dernier niveau saturé et le premier niveau clair ;
2. comparer l'air du profil à l'altitude réelle du sommet.

## Règle retenue

La meilleure variante conforme aux garde-fous est V-a :

- le haut de couche est le premier franchissement interpolé de HR 88 % ou de T - Td = 2 °C ;
- D4 conserve le signal historique : le sommet émerge si le haut est au moins 150 m sous lui et
  si les nuages bas de la maille du sommet sont strictement inférieurs à 30 % ;
- une couche saturée jusqu'au dernier niveau reste `unbounded` ; un profil vide ne crée pas de
  couche.

L'interpolation est physiquement justifiée : HR et T - Td sont traités comme des variations
locales continues entre deux niveaux du profil. Le premier franchissement est retenu, ce qui
évite de laisser un critère déjà sec masquer l'autre.

## Mesure des variantes

Les quatre règles ont été sélectionnées temporairement par variable d'environnement pendant les
replays. Aucun réseau n'a été appelé et aucun jeu de test ni étiquette n'a été utilisé.

| Variante | Règle | Réglage | Validation |
| --- | --- | ---: | ---: |
| V1 départ | haut discret + nuages bas sommet | 39/149, 39/48 justes (81 %) | 38/118, 38/51 (75 %) |
| V-a | haut interpolé seul, D4 historique | 40/149, 40/49 (82 %) | 40/118, 40/53 (75 %) |
| V-b | air saturé à l'altitude réelle seul, haut discret | 44/149, 44/55 (80 %) | 41/118, 41/56 (73 %) |
| V-c | haut interpolé + air saturé à l'altitude réelle | 44/149, 44/55 (80 %) | 41/118, 41/56 (73 %) |
| V-d | haut interpolé + air saturé et couverture >= 30 % | 44/149, 44/55 (80 %) | 41/118, 41/56 (73 %) |

V-a est retenue malgré une détection validation inférieure à V-b/V-c/V-d : c'est la seule
variante qui ne baisse pas les annonces justes sous 81 % sur réglage et 75 % sur validation.
L'air interpolé à l'altitude réelle a donc été écarté comme critère de D4 : dans ces jeux, il
dégrade la précision des annonces sans respecter le garde-fou.

## Mers ratées après V-a

Répartition des premières portes dans la section « Mers ratées » du replay :

| Porte | Réglage | Validation |
| --- | ---: | ---: |
| G1_vallee_sans_nuages_bas | 38 | 37 |
| C_pas_inversion+C_sommet_dans_nuage | 26 | 5 |
| C_pas_inversion | 14 | 18 |
| G2_aucune_couche_saturee | 12 | 8 |
| G4_couche_au_dessus_du_sommet | 5 | 0 |
| C_sommet_dans_nuage | 4 | 1 |
| C_vallee_moins_de_55 | 4 | 3 |
| C_pas_inversion+C_vallee_moins_de_55 | 4 | 0 |
| G3_couche_ouverte | 2 | 3 |
| C_pas_inversion+C_marge_D4+C_sommet_dans_nuage | 2 | 0 |
| score_brut_sous_le_seuil | 1 | 2 |
| C_pas_inversion+C_vallee_moins_de_55+C_sommet_dans_nuage | 1 | 0 |
| C_pas_inversion+C_vent+C_sommet_dans_nuage | 0 | 1 |
| **Total mers ratées** | **109** | **78** |

Les nombres de réglage ci-dessus proviennent du replay V-a final ; le replay de validation
contient 78 mers sûres non détectées.

## Limites connues

- Le modèle fournit des niveaux de pression discrets : l'interpolation reste une approximation
  locale, pas une observation directe du sommet.
- La couverture basse de la maille du sommet est encore issue d'un relief lissé ; elle peut être
  trop basse ou trop haute de 100 à 500 m selon le sommet.
- Une couche ouverte vers le haut ne permet toujours pas d'affirmer une émergence.
- Les seuils de saturation et de couverture sont des règles physiques générales, pas une
  calibration par bassin, sommet ou date.
