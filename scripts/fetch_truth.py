"""
Télécharge les observations de vérité du banc (story 12.0) dans data/bench/truth/ (non versionné).

    cd backend && source .venv/bin/activate
    PYTHONPATH=.:scripts python scripts/fetch_truth.py --start 2026-10-01 --end 2026-12-07 \
        [--basins scripts/replay/basins.json] [--truth-dir data/bench/truth] [--refresh]

Trois sources publiques, sans clé :
- METAR des aéroports : Iowa Environmental Mesonet, un fichier par aéroport et par mois ;
- stations Météo-France : fichier horaire du département (toutes ses stations, 2025-2026) ;
- stations MeteoSwiss : SwissMetNet horaire, années passées (historical) et en cours (recent).

Un fichier déjà présent n'est sauté que s'il a été écrit après `complete_after`, l'instant où sa
période est close et publiée (fin de période plus délai de publication) ; sinon il est
retéléchargé, tout comme avec --refresh. Une période encore ouverte est donc retéléchargée à
chaque passage. Le début du contenu est vérifié (`header`) avant toute écriture, et un `.csv.gz`
est toujours écrit compressé. Pause de 5 s entre deux téléchargements. Un téléchargement en
échec est journalisé sans arrêter les autres, et le code de sortie vaut alors 1. Le fichier
Météo-France ne couvre que 2025-2026 : une période hors de ces années est refusée.
"""

import io
import sys
import gzip
import time
import logging
import argparse
from typing import Any
from pathlib import Path
from zoneinfo import ZoneInfo
from dataclasses import dataclass
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta

import httpx
from replay.basins import DEFAULT_BASINS, METEOFRANCE, TRUTH_DIR, Basin, load_basins

logger = logging.getLogger(__name__)

IEM_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
METEOFRANCE_URL = (
    "https://meteofrance.s3.sbg.io.cloud.ovh.net/data/synchro_ftp/BASE/HOR/"
    "H_{department}_{period}.csv.gz"
)
METEOFRANCE_PERIOD = "latest-2025-2026"
METEOFRANCE_YEARS = (2025, 2026)  # années couvertes par ce fichier : à suivre au changement d'année
METEOSWISS_URL = (
    "https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/{abbr}/ogd-smn_{abbr}_h_{period}.csv"
)
METEOSWISS_HISTORICAL = "historical_2020-2029"
METEOSWISS_RECENT = "recent"
PAUSE_SECONDS = 5
IEM_DELAY = timedelta(hours=2)  # délai de mise à disposition des METAR d'un mois clos
PUBLICATION_DELAY = timedelta(days=1)  # délai de publication Météo-France et MeteoSwiss
GZIP_MAGIC = b"\x1f\x8b"
UTF8_BOM = b"\xef\xbb\xbf"
METAR_HEADER = b"station,"
METEOFRANCE_HEADER = b"NUM_POSTE;"
METEOSWISS_HEADER = b"station_abbr;"
PARIS = ZoneInfo("Europe/Paris")
METAR_DATA = ["metar", "tmpf", "dwpf", "relh"]
METAR_DATA += [f"sky{kind}{index}" for index in range(1, 5) for kind in ("c", "l")]


@dataclass(frozen=True)
class Download:
    url: str
    path: Path
    complete_after: datetime  # un fichier écrit avant cet instant (UTC) est retéléchargé
    header: bytes  # début attendu du contenu (décompressé pour un .gz)
    params: tuple[tuple[str, str], ...] = ()


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def _after_end(end: date) -> datetime:
    return _midnight(end + timedelta(days=1)) + PUBLICATION_DELAY


def metar_downloads(
    icao: str, start: date, end: date, today: date, truth_dir: Path
) -> list[Download]:
    """Un fichier par mois touché par [start, end] (fin bornée à aujourd'hui)."""
    downloads = []
    month = start.replace(day=1)
    while month <= min(end, today):
        following = _next_month(month)
        params = (
            ("station", icao),
            *(("data", name) for name in METAR_DATA),
            ("sts", f"{month.isoformat()}T00:00Z"),
            ("ets", f"{following.isoformat()}T00:00Z"),
            ("tz", "Etc/UTC"),
            ("format", "onlycomma"),
            ("latlon", "yes"),
            ("elev", "yes"),
            ("missing", "M"),
            ("report_type", "3"),
            ("report_type", "4"),
        )
        path = truth_dir / "metar" / f"{icao}_{month:%Y-%m}.csv"
        complete_after = _midnight(min(following, end + timedelta(days=1))) + IEM_DELAY
        downloads.append(Download(IEM_URL, path, complete_after, METAR_HEADER, params))
        month = following
    return downloads


def station_downloads(
    basin: Basin, start: date, end: date, today: date, truth_dir: Path
) -> list[Download]:
    station = basin.station
    if station.source == METEOFRANCE:
        name = f"H_{station.department}_{METEOFRANCE_PERIOD}.csv.gz"
        url = METEOFRANCE_URL.format(department=station.department, period=METEOFRANCE_PERIOD)
        path = truth_dir / "meteofrance" / name
        return [Download(url, path, _after_end(end), METEOFRANCE_HEADER)]
    year_start = date(today.year, 1, 1)
    periods = []
    if start.year < today.year:
        closed = _midnight(min(end + timedelta(days=1), year_start)) + PUBLICATION_DELAY
        periods.append((METEOSWISS_HISTORICAL, closed))
    if end.year >= today.year:
        periods.append((METEOSWISS_RECENT, _after_end(end)))
    return [
        Download(
            METEOSWISS_URL.format(abbr=station.id, period=period),
            truth_dir / "meteoswiss" / f"ogd-smn_{station.id}_h_{period}.csv",
            complete_after,
            METEOSWISS_HEADER,
        )
        for period, complete_after in periods
    ]


def plan_downloads(
    basins: Sequence[Basin], start: date, end: date, today: date, truth_dir: Path
) -> list[Download]:
    """Tous les fichiers des bassins, sans doublon (deux bassins peuvent partager un fichier)."""
    unique: dict[Path, Download] = {}
    for basin in basins:
        for download in [
            *metar_downloads(basin.metar, start, end, today, truth_dir),
            *station_downloads(basin, start, end, today, truth_dir),
        ]:
            unique.setdefault(download.path, download)
    return list(unique.values())


def _is_fresh(download: Download) -> bool:
    written = datetime.fromtimestamp(download.path.stat().st_mtime, UTC)
    return written >= download.complete_after


def _check_content(download: Download, content: bytes) -> None:
    if download.path.name.endswith(".gz") and content.startswith(GZIP_MAGIC):
        head = gzip.GzipFile(fileobj=io.BytesIO(content)).read(64)
    else:
        head = content[:64]
    if not head.removeprefix(UTF8_BOM).startswith(download.header):
        raise ValueError(f"contenu inattendu pour {download.url} : {content[:80]!r}")


def fetch_one(download: Download, get: Callable[..., Any]) -> None:
    """Un téléchargement vérifié, écrit atomiquement via un fichier `.part`."""
    params = list(download.params) or None
    response = get(download.url, params=params, timeout=120.0, follow_redirects=True)
    response.raise_for_status()
    content = response.content
    _check_content(download, content)
    if download.path.name.endswith(".gz") and not content.startswith(GZIP_MAGIC):
        content = gzip.compress(content)
    download.path.parent.mkdir(parents=True, exist_ok=True)
    partial = download.path.with_name(download.path.name + ".part")
    partial.write_bytes(content)
    partial.replace(download.path)


def fetch(
    downloads: Sequence[Download],
    refresh: bool,
    get: Callable[..., Any],
    sleep: Callable[[float], None],
) -> tuple[int, int, int]:
    """(téléchargés, ignorés, en échec) ; un échec est journalisé et n'arrête pas les autres."""
    fetched = skipped = failed = 0
    for download in downloads:
        if download.path.exists() and not refresh and _is_fresh(download):
            skipped += 1
            continue
        if fetched or failed:
            sleep(PAUSE_SECONDS)
        try:
            fetch_one(download, get)
        except (httpx.HTTPError, ValueError, OSError) as error:
            failed += 1
            logger.error("truth_download_failed", extra={"url": download.url, "error": str(error)})
            continue
        fetched += 1
    return fetched, skipped, failed


def main(
    argv: list[str] | None = None,
    get: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] | None = None,
    today: date | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--start", required=True, help="premier jour (AAAA-MM-JJ)")
    parser.add_argument("--end", required=True, help="dernier jour (AAAA-MM-JJ)")
    parser.add_argument("--basins", type=Path, default=DEFAULT_BASINS)
    parser.add_argument("--truth-dir", type=Path, default=TRUTH_DIR)
    parser.add_argument("--refresh", action="store_true", help="tout retélécharger")
    args = parser.parse_args(argv)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    if end < start:
        parser.error("la date de fin précède la date de début")
    current = today or datetime.now(PARIS).date()
    _, basins = load_basins(args.basins)
    first, last = METEOFRANCE_YEARS
    meteofrance = any(basin.station.source == METEOFRANCE for basin in basins)
    if meteofrance and (start.year < first or end.year > last):
        parser.error(
            f"le fichier Météo-France {METEOFRANCE_PERIOD} ne couvre que {first}-{last} : "
            "mettre à jour METEOFRANCE_PERIOD et METEOFRANCE_YEARS"
        )
    downloads = plan_downloads(basins, start, end, current, args.truth_dir)
    fetched, skipped, failed = fetch(downloads, args.refresh, get or httpx.get, sleep or time.sleep)
    sys.stdout.write(
        f"{fetched} téléchargés, {skipped} déjà présents, {failed} en échec, "
        f"dans {args.truth_dir}\n"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
