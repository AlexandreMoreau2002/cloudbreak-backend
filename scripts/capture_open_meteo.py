"""
Capture un relevé Open-Meteo « historical forecast » (sommet + anneau de 8 points) pour le banc
de recette de la story 11.5, avec le modèle de son choix (`models`).

UN SEUL appel réseau par exécution, sur 1 à 31 jours (une seule requête, pas de boucle) :
l'API publique Open-Meteo est sans clé mais limitée en débit. Pour comparer deux modèles,
lancer deux fois la commande en laissant passer au moins une minute. Les tests ne font aucun
appel réseau ; le relevé obtenu est commité.

    cd backend && source .venv/bin/activate
    PYTHONPATH=.:scripts python scripts/capture_open_meteo.py --peak moucherotte \
        --start 2026-11-23 --end 2026-12-06 --model meteofrance_seamless \
        --output tests/fixtures/replay/capture_moucherotte_meteofrance_seamless_2026-11-23.json

Le format est celui de tests/fixtures/generate_open_meteo_area_fixture.py, plus `peak` (nom, slug,
altitude) et `request.models` quand le modèle n'est pas `best_match`.
"""

import sys
import json
import logging
import argparse
from typing import Any
from pathlib import Path
from datetime import UTC, date, datetime

import httpx
from replay.engine import DEFAULT_MODEL, find_peak, load_peaks

from app.domain.valley_profile import ring_points
from app.services.weather_providers.open_meteo import OpenMeteoProvider

logger = logging.getLogger(__name__)

URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
MAX_DAYS = 31


def build_params(
    points: list[tuple[float, float]], start: str, end: str, model: str
) -> dict[str, str]:
    """Paramètres de la requête : mêmes variables que le provider ; `models` hors best_match."""
    if (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 > MAX_DAYS:
        raise ValueError(f"plage trop longue (maximum {MAX_DAYS} jours par appel)")
    if end < start:
        raise ValueError("la date de fin précède la date de début")
    params = {
        "latitude": ",".join(str(lat) for lat, _ in points),
        "longitude": ",".join(str(lng) for _, lng in points),
        "hourly": OpenMeteoProvider._hourly_variables(),
        "start_date": start,
        "end_date": end,
        "wind_speed_unit": "kmh",
        "timezone": "Europe/Paris",
    }
    if model != DEFAULT_MODEL:
        params["models"] = model
    return params


def build_document(
    peak: dict[str, Any],
    points: list[tuple[float, float]],
    params: dict[str, str],
    response: object,
    retrieved_at: str,
) -> dict[str, Any]:
    """Document de relevé : requête, sommet, points (indice 0 = sommet) et réponse brute."""
    return {
        "incident": f"{peak['name']} {params['start_date']} -> {params['end_date']}",
        "source": URL,
        "request": params,
        "retrieved_at": retrieved_at,
        "peak": {"name": peak["name"], "slug": peak["slug"], "altitude": peak["altitude"]},
        "points": [{"lat": lat, "lng": lng} for lat, lng in points],
        "response": response,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--peak", required=True, help="slug dans app/db/peaks_data.json")
    parser.add_argument("--start", required=True, help="date de début (AAAA-MM-JJ)")
    parser.add_argument("--end", required=True, help="date de fin (AAAA-MM-JJ)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="best_match, meteofrance_seamless")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    peak = find_peak(load_peaks(), slug=args.peak)
    if peak is None:
        logger.error("capture_unknown_peak", extra={"peak": args.peak})
        return 1
    points = [(peak["lat"], peak["lng"])]
    points += ring_points(peak["lat"], peak["lng"])
    params = build_params(points, args.start, args.end, args.model)

    response = httpx.get(URL, params=params, timeout=60.0)
    response.raise_for_status()
    document = build_document(peak, points, params, response.json(), datetime.now(UTC).isoformat())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")
    sys.stdout.write(f"{len(document['response'])} mailles écrites dans {args.output}\n")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
