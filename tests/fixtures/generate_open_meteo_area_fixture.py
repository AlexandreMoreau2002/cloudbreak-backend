"""
Génère `open_meteo_2026-12-06_moucherotte.json` : la zone du Moucherotte le 6/12/2026 (story 11.3).

UN seul appel à l'API publique Open-Meteo « historical forecast » (sans clé) : le sommet puis
l'anneau de 8 points à 8 km, mêmes variables que le provider. Ne pas relancer en boucle
(rate-limit Open-Meteo) ; la réponse brute est commitée, les tests ne font aucun appel réseau.

    cd backend && source .venv/bin/activate
    PYTHONPATH=. python tests/fixtures/generate_open_meteo_area_fixture.py \
        tests/fixtures/open_meteo_2026-12-06_moucherotte.json

Le fichier contient `request` (paramètres), `retrieved_at`, `points` (coordonnées demandées,
indice 0 = sommet) et `response` : la liste brute renvoyée par Open-Meteo, une entrée par point
(altitude de la maille dans `elevation`, vecteurs horaires dans `hourly`).
"""

import json
import sys
from datetime import UTC, datetime

import httpx

from app.domain.valley_profile import ring_points
from app.services.weather_providers.open_meteo import OpenMeteoProvider

URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
SUMMIT = (45.147603, 5.639453)  # Moucherotte, 1 901 m
DATE = "2026-12-06"


def main(output: str) -> None:
    points = [SUMMIT, *ring_points(*SUMMIT)]
    params = {
        "latitude": ",".join(str(lat) for lat, _ in points),
        "longitude": ",".join(str(lng) for _, lng in points),
        "hourly": OpenMeteoProvider._hourly_variables(),
        "start_date": DATE,
        "end_date": DATE,
        "wind_speed_unit": "kmh",
        "timezone": "Europe/Paris",
    }
    response = httpx.get(URL, params=params, timeout=30.0)
    response.raise_for_status()
    document = {
        "incident": "Moucherotte 2026-12-06",
        "source": URL,
        "request": params,
        "retrieved_at": datetime.now(UTC).isoformat(),
        "points": [{"lat": lat, "lng": lng} for lat, lng in points],
        "response": response.json(),
    }
    with open(output, "w") as fh:
        json.dump(document, fh, indent=1)
    print(f"{len(document['response'])} mailles écrites dans {output}")


if __name__ == "__main__":
    main(sys.argv[1])
