"""
Bassins du banc de vérité (story 12.0) : sommet, aéroport (METAR), station d'altitude, webcam.

`scripts/replay/basins.json` porte aussi les seuils de la vérité automatique (calibrés par
`replay_score.py truth-check`). Ce module lit ce fichier et les observations téléchargées par
`scripts/fetch_truth.py` dans data/bench/truth/ (non versionné).
"""

import gzip
import json
from typing import Any
from pathlib import Path
from dataclasses import dataclass
from collections.abc import Sequence

from .truth import Thresholds
from .truth_sources import (
    MetarReport,
    StationHour,
    parse_iem_metar,
    parse_meteofrance_hourly,
    parse_meteoswiss_hourly,
)

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_BASINS = Path(__file__).resolve().parent / "basins.json"
TRUTH_DIR = ROOT / "data" / "bench" / "truth"
METEOFRANCE = "meteofrance"
METEOSWISS = "meteoswiss"


@dataclass(frozen=True)
class Station:
    source: str  # meteofrance ou meteoswiss
    id: str  # NUM_POSTE Météo-France, ou abréviation SwissMetNet en minuscules
    name: str
    department: str | None = None  # Météo-France : fichier départemental
    altitude: int | None = None  # MeteoSwiss : absente du fichier


@dataclass(frozen=True)
class Basin:
    id: str
    name: str
    peak: str  # slug de app/db/peaks_data.json
    metar: str  # code OACI de l'aéroport du bassin
    station: Station
    webcam_url: str | None = None  # gabarit {yyyy} {mm} {dd} {hh}


def _station(raw: dict[str, Any], basin: str) -> Station:
    station = Station(
        source=str(raw["source"]),
        id=str(raw["id"]),
        name=str(raw["name"]),
        department=raw.get("department"),
        altitude=raw.get("altitude"),
    )
    if station.source not in (METEOFRANCE, METEOSWISS):
        raise ValueError(f"bassin {basin} : source de station inconnue « {station.source} »")
    if station.source == METEOFRANCE and not station.department:
        raise ValueError(f"bassin {basin} : département requis pour une station Météo-France")
    if station.source == METEOSWISS and station.altitude is None:
        raise ValueError(f"bassin {basin} : altitude requise pour une station MeteoSwiss")
    return station


def load_basins(path: Path = DEFAULT_BASINS) -> tuple[Thresholds, list[Basin]]:
    """Seuils et bassins ; ValueError si la configuration est incohérente."""
    document = json.loads(path.read_text(encoding="utf-8"))
    thresholds = Thresholds(**document.get("thresholds", {}))
    loaded = []
    for raw in document["basins"]:
        basin_id = str(raw["id"])
        metar = str(raw["metar"]).upper()
        if len(metar) != 4 or not metar.isalpha():
            raise ValueError(f"bassin {basin_id} : code METAR invalide « {metar} »")
        loaded.append(
            Basin(
                id=basin_id,
                name=str(raw["name"]),
                peak=str(raw["peak"]),
                metar=metar,
                station=_station(raw["station"], basin_id),
                webcam_url=raw.get("webcam_url"),
            )
        )
    ids = [basin.id for basin in loaded]
    if len(ids) != len(set(ids)):
        raise ValueError("identifiants de bassin en double")
    return thresholds, loaded


def _by_time(items: Sequence[Any]) -> list[Any]:
    """Une entrée par heure (la dernière lue l'emporte), triées."""
    unique = {item.time: item for item in items}
    return [unique[key] for key in sorted(unique)]


def load_basin_observations(
    basin: Basin, truth_dir: Path = TRUTH_DIR
) -> tuple[list[MetarReport], list[StationHour]]:
    """METAR de l'aéroport et heures de la station d'altitude, tels que téléchargés."""
    reports: list[MetarReport] = []
    for path in sorted((truth_dir / "metar").glob(f"{basin.metar}_*.csv")):
        with path.open(encoding="utf-8", newline="") as handle:
            reports.extend(parse_iem_metar(handle))
    hours: list[StationHour] = []
    station = basin.station
    if station.source == METEOFRANCE:
        pattern = f"H_{station.department}_*.csv.gz"
        for path in sorted((truth_dir / "meteofrance").glob(pattern)):
            with gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="") as handle:
                hours.extend(parse_meteofrance_hourly(handle, station.id))
    else:
        altitude = float(station.altitude or 0)
        for path in sorted((truth_dir / "meteoswiss").glob(f"ogd-smn_{station.id}_h_*.csv")):
            with path.open(encoding="utf-8", errors="replace", newline="") as handle:
                hours.extend(parse_meteoswiss_hourly(handle, altitude))
    return _by_time(reports), _by_time(hours)
