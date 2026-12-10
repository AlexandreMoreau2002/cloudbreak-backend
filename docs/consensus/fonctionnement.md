# Consensus du banc de vérité

Le mode `truth --consensus` compare le modèle principal à un second modèle sur les mêmes
créneaux. Le modèle principal reste la base : le second peut rattraper une annonce, la retenir
ou être indisponible sans remplacer le principal.

```text
fixture principal ── replay_all ──┐
                                  ├─ combine ── jointure vérité ── rapport
fixture second ── replay_all ─────┘
                      │
                      └─ sunshine_by_hour : sommet + vallée choisie par le moteur
```

La clé de correspondance est `(round(lat, 3), round(lng, 3), date, heure, horizon_days)`.
L’ensoleillement du second est lu par `(round(lat, 3), round(lng, 3), date, heure)`. Une maille
sans altitude peut disparaître de la réponse normalisée : la vallée est donc retrouvée par ses
coordonnées, jamais par son indice brut dans `response`.

Sans `--consensus`, le comportement de `truth` est inchangé. Avec cette option, le rapport
indique la règle, les deux modèles et le nombre d’heures repliées sur le principal.

## Fichiers

- `scripts/replay/consensus.py` : extraction de l’ensoleillement et combinaison.
- `scripts/replay_score.py` : options et orchestration CLI.
- `app/domain/model_consensus.py` : règles pures existantes, non modifiées.

