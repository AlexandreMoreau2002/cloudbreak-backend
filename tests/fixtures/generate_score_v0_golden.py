"""
Génère `score_v0_golden.json`, la table de non-régression du score V0.

À EXÉCUTER CONTRE LE CODE V0 (branche `develop`, avant la story 11.1), jamais contre la branche
de la story : les valeurs attendues doivent venir de l'ancienne implémentation.

    git worktree interdit depuis le submodule : copier `app/` de `develop` dans un dossier
    temporaire (ex. `git archive develop app | tar -x -C /tmp/v0`), puis, depuis ce dossier :

    PYTHONPATH=/tmp/v0 python <chemin>/tests/fixtures/generate_score_v0_golden.py <sortie.json>

En V0, l'absence de base nuageuse était la sentinelle 5000 ; la table la note `null`, comme le
fait la 11.1 (`cloud_base = None`). Contenu : une grille (672 cas) puis les cas limites des
seuils (couverture basse 45/55, base à sommet - 150, vent 20, inversion nulle).

Story 11.4 : ce script reste volontairement écrit pour le `WeatherData` V0 (sans `pressure_msl` ni
`dew_point_2m`) ; il n'est plus exécutable sur la branche courante, seulement sur l'archive de
`develop` d'avant la 11.1. La table produite est rejouée via `tests/weather_helpers.v0_score`.
"""

import itertools
import json
import sys

from app.domain.score import calculate_score
from app.domain.weather_types import WeatherData

PEAK = 1500
V0_SENTINEL = 5000


def _row(cb, cov, hum, wind, t925, t850, pres):  # type: ignore[no-untyped-def]
    weather = WeatherData(
        cloud_base=cb,
        humidity=hum,
        wind_speed=wind,
        temperature_2m=5.0,
        temperature_850hpa=t850,
        temperature_925hpa=t925,
        pressure=pres,
        cloud_cover_low=cov,
        month=3,
    )
    result = calculate_score(weather, PEAK)
    return {
        "cloud_base": None if cb == V0_SENTINEL else cb,
        "cloud_cover_low": cov,
        "humidity": hum,
        "wind_speed": wind,
        "temperature_925hpa": t925,
        "temperature_850hpa": t850,
        "pressure": pres,
        "score": result["score"],
        "verdict": result["verdict"],
        "conditions": dict(result["conditions"]),
    }


def build_cases():  # type: ignore[no-untyped-def]
    rows = [
        _row(cb, cov, hum, wind, t925, t850, pres)
        for cb, cov, hum, wind, t925, t850, pres in itertools.product(
            [200, 800, 1300, 1400, 1500, 1800, V0_SENTINEL],
            [0.0, 44.0, 45.0, 54.0, 60.0, 93.0],
            [50.0, 85.0],
            [5.0, 25.0],
            [5.0, 12.0],
            [8.0],
            [1000.0, 1020.0],
        )
    ]
    # Cas limites : un seul paramètre varie autour de son seuil, le reste est favorable.
    base = dict(cb=1300, cov=93.0, hum=85.0, wind=5.0, t925=5.0, t850=8.0, pres=1020.0)

    def edge(**override):  # type: ignore[no-untyped-def]
        p = {**base, **override}
        return _row(p["cb"], p["cov"], p["hum"], p["wind"], p["t925"], p["t850"], p["pres"])

    rows += [edge(cov=c) for c in (44.9, 45.0, 45.1, 54.9, 55.0, 55.1)]
    rows += [edge(cb=PEAK - d) for d in (151, 150, 149, 1, 0)]
    rows += [edge(wind=w) for w in (19.9, 20.0, 20.1)]
    rows += [edge(t850=5.0, t925=5.0)]
    return rows


if __name__ == "__main__":
    cases = build_cases()
    with open(sys.argv[1], "w") as fh:
        json.dump({"peak_altitude": PEAK, "cases": cases}, fh, indent=1)
    print(len(cases))
