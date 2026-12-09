"""
Capture prospective du banc (story 12.0) : la prévision Open-Meteo du jour, de J0 à J+2.

Une prévision ne se rejoue pas après coup (l'API « historical forecast » ne garde que le début
de chaque run) : il faut l'enregistrer le jour même, d'où l'absence d'option de date. Un appel
par sommet, 70 s entre deux appels ; un sommet déjà capturé ce jour-là est sauté. Un sommet en
échec n'arrête pas les autres (sa prévision du jour serait perdue pour eux aussi) : l'erreur est
journalisée et le code de sortie vaut 1 ; une relance le jour même reprend les manquants.

    cd backend && source .venv/bin/activate
    PYTHONPATH=.:scripts python scripts/capture_forecast.py --peak moucherotte \
        belvedere-du-revard cret-de-chatillon la-dole puy-de-dome [--model best_match]

Fichiers : data/bench/forecast/capture_<sommet>_<modèle>_issued-<AAAA-MM-JJ>.json (non
versionné, à ne jamais supprimer : il est impossible de le recréer). `issued` donne au banc
l'horizon de chaque heure (J+0, J+1, J+2).
"""

import sys
import time
import logging
import argparse
from typing import Any
from pathlib import Path
from zoneinfo import ZoneInfo
from collections.abc import Callable
from datetime import date, datetime, timedelta

import httpx
from replay.engine import DEFAULT_MODEL, ROOT, find_peak, load_peaks
from capture_open_meteo import PAUSE_SECONDS, fetch_document, write_document

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HORIZON_DAYS = 2
OUTPUT_DIR = ROOT / "data" / "bench" / "forecast"
PARIS = ZoneInfo("Europe/Paris")


def forecast_path(directory: Path, slug: str, model: str, issued: str) -> Path:
    return directory / f"capture_{slug}_{model}_issued-{issued}.json"


def main(
    argv: list[str] | None = None,
    get: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] | None = None,
    today: date | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--peak", required=True, nargs="+", help="slug(s) de peaks_data.json")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="best_match, meteofrance_seamless")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args(argv)

    peaks = load_peaks()
    selected = []
    for slug in args.peak:
        peak = find_peak(peaks, slug=slug)
        if peak is None:
            logger.error("forecast_unknown_peak", extra={"peak": slug})
            return 1
        selected.append(peak)

    issued = today or datetime.now(PARIS).date()
    end = issued + timedelta(days=HORIZON_DAYS)
    http_get = get or httpx.get
    pause = sleep or time.sleep
    calls = failures = 0
    for peak in selected:
        path = forecast_path(args.output_dir, peak["slug"], args.model, issued.isoformat())
        if path.exists():
            sys.stdout.write(f"déjà capturé aujourd'hui : {path}\n")
            continue
        if calls:
            pause(PAUSE_SECONDS)
        calls += 1
        try:
            document = fetch_document(
                peak, issued.isoformat(), end.isoformat(), args.model, http_get, url=FORECAST_URL
            )
            document["issued"] = issued.isoformat()
            write_document(path, document)
        except (httpx.HTTPError, ValueError, KeyError, OSError) as error:
            failures += 1
            logger.error("forecast_failed", extra={"peak": peak["slug"], "error": str(error)})
            continue
        sys.stdout.write(f"prévision du {issued.isoformat()} écrite dans {path}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
