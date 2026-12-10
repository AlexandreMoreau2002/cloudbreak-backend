"""
Capture un relevé Open-Meteo « historical forecast » (sommet + anneau de 8 points) pour le banc
de recette (stories 11.5 et 12.0), avec le modèle de son choix (`models`).

Variables : celles du provider de production, plus le niveau 875 hPa (lu par le plan 2).
Deux modes :
- `--output FICHIER` : un sommet, 1 à 31 jours, UN appel réseau ;
- `--output-dir DOSSIER` : un ou plusieurs sommets, période découpée en tranches de 31 jours,
  un appel par tranche, 70 s entre deux appels ; une tranche déjà présente est sautée, donc
  une capture interrompue (429, coupure) reprend là où elle s'était arrêtée.
Les tests ne font aucun appel réseau.

    cd backend && source .venv/bin/activate
    PYTHONPATH=.:scripts python scripts/capture_open_meteo.py --peak moucherotte \
        --start 2026-11-23 --end 2026-12-06 --model meteofrance_seamless \
        --output tests/fixtures/replay/capture_moucherotte_meteofrance_seamless_2026-11-23.json
    PYTHONPATH=.:scripts python scripts/capture_open_meteo.py --peak moucherotte la-dole \
        --start 2026-10-01 --end 2026-12-07 --output-dir data/bench/captures
    # story 12.4 : second modèle, avec l'ensoleillement (signal du consensus)
    PYTHONPATH=.:scripts python scripts/capture_open_meteo.py --peak moucherotte \
        --start 2025-11-01 --end 2025-12-31 --model meteoswiss_icon_ch2 \
        --extra-variables sunshine_duration --output-dir data/bench/captures

Le format est celui de tests/fixtures/generate_open_meteo_area_fixture.py, plus `peak` (nom,
slug, altitude) et `request.models` quand le modèle n'est pas `best_match`.
"""

import sys
import json
import time
import logging
import argparse
from typing import Any
from pathlib import Path
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta

import httpx
from replay.engine import DEFAULT_MODEL, find_peak, load_peaks

from app.domain.valley_profile import ring_points
from app.services.weather_providers.open_meteo import OpenMeteoProvider

logger = logging.getLogger(__name__)

URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
MAX_DAYS = 31
PAUSE_SECONDS = 70
EXTRA_LEVELS = (875,)
LEVEL_VARIABLES = ("temperature", "relative_humidity", "geopotential_height")


def capture_variables(extra: Sequence[str] = ()) -> str:
    """Variables du provider, plus celles des niveaux qu'il ne lit pas encore et les variables
    `extra` demandées (story 12.4 : `sunshine_duration` du second modèle), sans doublon."""
    names = OpenMeteoProvider._hourly_variables().split(",")
    for level in EXTRA_LEVELS:
        names += [f"{name}_{level}hPa" for name in LEVEL_VARIABLES]
    return ",".join(dict.fromkeys([*names, *extra]))


def build_params(
    points: list[tuple[float, float]],
    start: str,
    end: str,
    model: str,
    extra: Sequence[str] = (),
) -> dict[str, str]:
    """Paramètres de la requête : variables de capture ; `models` hors best_match."""
    if (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 > MAX_DAYS:
        raise ValueError(f"plage trop longue (maximum {MAX_DAYS} jours par appel)")
    if end < start:
        raise ValueError("la date de fin précède la date de début")
    params = {
        "latitude": ",".join(str(lat) for lat, _ in points),
        "longitude": ",".join(str(lng) for _, lng in points),
        "hourly": capture_variables(extra),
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
    source: str = URL,
) -> dict[str, Any]:
    """Document de relevé : requête, sommet, points (indice 0 = sommet) et réponse brute."""
    return {
        "incident": f"{peak['name']} {params['start_date']} -> {params['end_date']}",
        "source": source,
        "request": params,
        "retrieved_at": retrieved_at,
        "peak": {"name": peak["name"], "slug": peak["slug"], "altitude": peak["altitude"]},
        "points": [{"lat": lat, "lng": lng} for lat, lng in points],
        "response": response,
    }


def split_range(start: str, end: str, max_days: int = MAX_DAYS) -> list[tuple[str, str]]:
    """Tranches consécutives d'au plus `max_days` jours couvrant [start, end]."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < first:
        raise ValueError("la date de fin précède la date de début")
    slices = []
    while first <= last:
        stop = min(first + timedelta(days=max_days - 1), last)
        slices.append((first.isoformat(), stop.isoformat()))
        first = stop + timedelta(days=1)
    return slices


def slice_path(directory: Path, slug: str, model: str, start: str, end: str) -> Path:
    return directory / f"capture_{slug}_{model}_{start}_{end}.json"


def fetch_document(
    peak: dict[str, Any],
    start: str,
    end: str,
    model: str,
    get: Callable[..., Any],
    *,
    url: str = URL,
    extra: Sequence[str] = (),
) -> dict[str, Any]:
    """UN appel réseau : sommet + anneau de 8 points, de `start` à `end`."""
    points = [(peak["lat"], peak["lng"])]
    points += ring_points(peak["lat"], peak["lng"])
    params = build_params(points, start, end, model, extra)
    response = get(url, params=params, timeout=60.0)
    response.raise_for_status()
    retrieved_at = datetime.now(UTC).isoformat()
    return build_document(peak, points, params, response.json(), retrieved_at, source=url)


def write_document(path: Path, document: dict[str, Any]) -> None:
    """Écriture atomique : une capture interrompue ne laisse jamais de fichier tronqué."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")
    partial.replace(path)


def main(
    argv: list[str] | None = None,
    get: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--peak", required=True, nargs="+", help="slug(s) de peaks_data.json")
    parser.add_argument("--start", required=True, help="date de début (AAAA-MM-JJ)")
    parser.add_argument("--end", required=True, help="date de fin (AAAA-MM-JJ)")
    parser.add_argument(
        "--model", default=DEFAULT_MODEL, help="best_match, meteoswiss_icon_ch2, ..."
    )
    parser.add_argument(
        "--extra-variables",
        nargs="+",
        default=[],
        help="variables horaires en plus (ex. sunshine_duration)",
    )
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--output", type=Path, help="un fichier : un sommet, 31 jours au plus")
    output.add_argument("--output-dir", type=Path, help="un dossier : tranches de 31 jours")
    args = parser.parse_args(argv)
    if args.output is not None and len(args.peak) > 1:
        parser.error("--output n'accepte qu'un sommet (utiliser --output-dir)")

    peaks = load_peaks()
    selected = []
    for slug in args.peak:
        peak = find_peak(peaks, slug=slug)
        if peak is None:
            logger.error("capture_unknown_peak", extra={"peak": slug})
            return 1
        selected.append(peak)

    if args.output is not None:
        jobs = [(selected[0], args.start, args.end, args.output)]
    else:
        jobs = [
            (peak, first, last, slice_path(args.output_dir, peak["slug"], args.model, first, last))
            for peak in selected
            for first, last in split_range(args.start, args.end)
        ]

    http_get = get or httpx.get
    pause = sleep or time.sleep
    calls = 0
    for peak, first, last, path in jobs:
        if args.output_dir is not None and path.exists():
            sys.stdout.write(f"déjà présent, ignoré : {path}\n")
            continue
        if calls:
            pause(PAUSE_SECONDS)
        document = fetch_document(
            peak, first, last, args.model, http_get, extra=args.extra_variables
        )
        calls += 1
        write_document(path, document)
        sys.stdout.write(f"{len(document['response'])} mailles écrites dans {path}\n")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
