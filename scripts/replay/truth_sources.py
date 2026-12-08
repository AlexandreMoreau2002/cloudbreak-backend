"""
Sources de vérité du banc (story 12.0) : lecture des observations téléchargées, sans réseau.

- METAR des aéroports (Iowa Environmental Mesonet, CSV `onlycomma`) : couches nuageuses ;
- stations d'altitude Météo-France (fichiers horaires départementaux, séparateur `;`) ;
- stations MeteoSwiss (SwissMetNet horaire, séparateur `;`) ;
- étiquettes webcam (`docs/fiabilite-meteo/suivi/cas.csv`, à la racine du projet).

Toutes les heures sont en UTC ; les bases des couches sont ramenées au niveau de la mer.
"""

import csv
from pathlib import Path
from datetime import UTC, datetime
from dataclasses import dataclass
from collections.abc import Iterable

from .cases import LABELS

FEET = 0.3048
MISSING = ("", "M")


@dataclass(frozen=True)
class MetarReport:
    time: datetime
    elevation_m: float
    layers: tuple[tuple[str, float | None], ...]  # (couverture, base en m au-dessus de la mer)
    raw: str


@dataclass(frozen=True)
class StationHour:
    time: datetime
    humidity: float | None
    temperature: float | None
    altitude_m: float


def _float(value: str | None) -> float | None:
    if value is None or value.strip() in MISSING:
        return None
    try:
        return float(value.strip().replace(",", "."))
    except ValueError:
        return None


def parse_iem_metar(lines: Iterable[str]) -> list[MetarReport]:
    """METAR IEM, triés par heure ; une couche sans hauteur garde une base None."""
    reports = []
    for row in csv.DictReader(lines):
        elevation = float(row["elevation"])
        layers: list[tuple[str, float | None]] = []
        for index in range(1, 5):
            cover = (row.get(f"skyc{index}") or "M").strip()
            if cover in MISSING:
                continue
            height = _float(row.get(f"skyl{index}"))
            base = None if height is None else round(elevation + height * FEET, 1)
            layers.append((cover, base))
        time = datetime.strptime(row["valid"].strip(), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        reports.append(MetarReport(time, elevation, tuple(layers), row["metar"]))
    return sorted(reports, key=lambda report: report.time)


def parse_meteofrance_hourly(lines: Iterable[str], station_id: str) -> list[StationHour]:
    """Heures d'un poste Météo-France (AAAAMMJJHH en UTC, altitude lue dans ALTI)."""
    hours = []
    for row in csv.DictReader(lines, delimiter=";"):
        if row["NUM_POSTE"].strip() != station_id:
            continue
        time = datetime.strptime(row["AAAAMMJJHH"].strip(), "%Y%m%d%H").replace(tzinfo=UTC)
        hours.append(
            StationHour(time, _float(row.get("U")), _float(row.get("T")), float(row["ALTI"]))
        )
    return sorted(hours, key=lambda hour: hour.time)


def parse_meteoswiss_hourly(lines: Iterable[str], altitude_m: float) -> list[StationHour]:
    """Heures d'une station SwissMetNet (reference_timestamp en UTC, « JJ.MM.AAAA HH:MM »)."""
    hours = []
    for row in csv.DictReader(lines, delimiter=";"):
        stamp = row["reference_timestamp"].strip()
        time = datetime.strptime(stamp, "%d.%m.%Y %H:%M").replace(tzinfo=UTC)
        hours.append(
            StationHour(
                time, _float(row.get("ure200h0")), _float(row.get("tre200h0")), float(altitude_m)
            )
        )
    return sorted(hours, key=lambda hour: hour.time)


def load_webcam_labels(path: Path) -> dict[tuple[str, str, int], str]:
    """Étiquettes webcam par (bassin, date, heure locale) ; fichier absent : aucune étiquette."""
    if not path.exists():
        return {}
    labels: dict[tuple[str, str, int], str] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            label = row["etiquette"].strip()
            if label not in LABELS:
                raise ValueError(f"{path.name} ligne {line} : étiquette inconnue « {label} »")
            labels[(row["bassin"].strip(), row["date"].strip(), int(row["heure"]))] = label
    return labels
