# Story 12.1 — Vallée multi-mailles

## Idée

La zone contient le sommet puis les mailles de l’anneau. Une maille basse est une maille de
l’anneau située strictement 600 m sous le sommet. Ce seuil écarte les pentes : leur couverture
nuageuse indique si la pente est dans le nuage, pas si le bassin est rempli.

```text
points[0] sommet
    |
    +-- anneau : elevation < sommet - 600 m ?
             |
             +-- aucune maille basse -> select_valley (repli V1)
             |
             +-- mailles disponibles -> couverture = 2e plus forte
                                      -> max(couverture de la plus basse, 2e plus forte)
                                      -> profil = maille la plus basse
```

## Flux

`choose_valley` calcule le relief sans météo, écarte les cellules indisponibles, puis retient la
`required`-ième couverture la plus forte (`required = min(2, nombre disponible)`). La couverture
effective est le maximum entre cette valeur et celle de la maille basse la plus basse. Le profil
vertical reste toujours celui de cette maille la plus basse : une maille atypique (par exemple un
lac sans nuage) ne peut donc pas imposer à elle seule une vallée dégagée.

`effective_valley` conserve le profil vertical, la température, le vent, l’humidité et la
pression de la maille retenue. Il remplace seulement `cloud_cover_low` par la valeur de zone.
Ainsi `calculate_score`, G1, les plafonds et la présentation lisent tous la même couverture.

Le replay passe par `_zone_from_area`, comme la future source commune de l’API. Son repère
`reference_alert` reste volontairement calculé avec `select_valley`, sur la maille la plus basse,
pour conserver une comparaison stable entre stories.

## Fichiers impactés

- `app/domain/valley_profile.py` : règles pures et `ValleyChoice`.
- `app/services/weather.py` : réduction pure d’une `ForecastArea`.
- `app/domain/weather_types.py` : contrat documentaire de `ZoneForecast`.
- `scripts/replay/engine.py` et `scripts/replay/gates.py` : replay et lecture de G1.
- `tests/` : cas limites du domaine, du service, du score et du replay.

La phase 1 ne modifie ni le provider, ni les méthodes async de `WeatherService`, ni Redis.
