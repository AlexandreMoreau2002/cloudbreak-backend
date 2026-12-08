"""
Vérité terrain du banc (story 12.0) : « mer sûre », « pas de mer sûre » ou « douteux ».

Règle automatique (spec Epic 12, §3), à partir du METAR de l'aéroport du bassin et d'une
station d'altitude, pour un créneau (date, heure locale) :
- mer sûre : plafond (BKN, OVC ou VV) sous min(sommet - marge, station - marge station) ET
  station d'altitude sèche (humidité <= seuil sec) : la couche est sous la station ;
- pas de mer sûre : station dans le nuage (humidité >= seuil nuage), ou aucune couche SCT ou
  plus sous le sommet ;
- douteux : tout le reste (données absentes, ciel non renseigné, cas ambigus).
Une étiquette webcam prime toujours sur la règle automatique. Les seuils d'humidité sont
calibrés contre la webcam (`calibrate`) : au moins 90 % d'accord en gardant au moins la
moitié des cas tranchés par la webcam.
"""

from zoneinfo import ZoneInfo
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from collections.abc import Iterable, Mapping, Sequence

from . import cases
from .truth_sources import MetarReport, StationHour

PARIS = ZoneInfo("Europe/Paris")
SEA = "mer_sure"
NO_SEA = "pas_de_mer_sure"
DOUBT = "douteux"
CEILING_COVERS = ("BKN", "OVC", "VV")
LAYER_COVERS = ("SCT", *CEILING_COVERS)
CLEAR_TOKENS = ("SKC", "CLR", "NSC", "NCD", "CAVOK")
KNOWN_COVERS = ("FEW", *LAYER_COVERS, *CLEAR_TOKENS)
WEBCAM_TO_TRUTH = {
    cases.SEA: SEA,
    cases.IN_CLOUD: NO_SEA,
    cases.CLEAR: NO_SEA,
    cases.UNCERTAIN: DOUBT,
}
MIN_COVERAGE = 0.5
MIN_AGREEMENT = 0.9


@dataclass(frozen=True)
class Thresholds:
    dry_rh: float = 85.0  # station d'altitude « sèche » : au-dessus de la couche
    cloud_rh: float = 97.0  # station d'altitude « dans le nuage »
    margin_m: int = 100  # plafond au moins 100 m sous le sommet
    station_margin_m: int = 50  # plafond au moins 50 m sous la station
    max_age_min: int = 70  # âge maximal du METAR retenu


@dataclass(frozen=True)
class TruthSlot:
    basin: str
    date: str
    hour: int  # heure locale (Europe/Paris), comme les heures rejouées
    label: str
    source: str  # "auto" ou "webcam"
    reason: str


@dataclass(frozen=True)
class CalibrationInput:
    report: MetarReport | None
    station: StationHour | None
    summit_altitude: int
    webcam: str  # étiquette webcam (replay.cases.LABELS)


@dataclass(frozen=True)
class Calibration:
    thresholds: Thresholds
    agree: int
    judged: int  # cas tranchés par la webcam ET par la règle
    total: int  # cas tranchés par la webcam

    @property
    def agreement(self) -> float | None:
        return None if self.judged == 0 else self.agree / self.judged

    @property
    def coverage(self) -> float | None:
        return None if self.total == 0 else self.judged / self.total

    @property
    def accepted(self) -> bool:
        coverage, agreement = self.coverage or 0.0, self.agreement or 0.0
        return coverage >= MIN_COVERAGE and agreement >= MIN_AGREEMENT


def slot_utc(day: str, hour: int) -> datetime:
    local = datetime.combine(date.fromisoformat(day), time(hour), tzinfo=PARIS)
    return local.astimezone(UTC)


def last_report(
    reports: Sequence[MetarReport], when: datetime, max_age_min: int
) -> MetarReport | None:
    """Dernier METAR émis au plus tard à `when`, et pas plus vieux que `max_age_min`."""
    best = None
    for report in reports:
        if report.time > when:
            break
        if when - report.time <= timedelta(minutes=max_age_min):
            best = report
    return best


def station_index(hours: Iterable[StationHour]) -> dict[datetime, StationHour]:
    return {hour.time: hour for hour in hours}


def observe(
    reports: Sequence[MetarReport],
    stations: Mapping[datetime, StationHour],
    day: str,
    hour: int,
    max_age_min: int,
) -> tuple[MetarReport | None, StationHour | None]:
    when = slot_utc(day, hour)
    return last_report(reports, when, max_age_min), stations.get(when)


def _sky_unknown(report: MetarReport) -> bool:
    if any(cover not in KNOWN_COVERS for cover, _ in report.layers):
        return True
    if report.layers:
        return False
    return not any(token in CLEAR_TOKENS for token in report.raw.split())


def classify(
    report: MetarReport | None,
    station: StationHour | None,
    summit_altitude: int,
    thresholds: Thresholds,
) -> tuple[str, str]:
    """Classe d'un créneau et sa raison, dans l'ordre de la spec (§3)."""
    if report is None:
        return DOUBT, "aucun METAR récent"
    if station is None or station.humidity is None:
        return DOUBT, "station d'altitude muette"
    if _sky_unknown(report):
        return DOUBT, "ciel non renseigné"
    humidity = station.humidity
    if humidity >= thresholds.cloud_rh:
        return NO_SEA, f"station dans le nuage ({humidity:.0f} %)"
    layers = [(cover, base) for cover, base in report.layers if cover in LAYER_COVERS]
    if any(base is None for _, base in layers):
        return DOUBT, "couche sans hauteur"
    below = [base for _, base in layers if base is not None and base < summit_altitude]
    if not below:
        return NO_SEA, "aucune couche sous le sommet"
    ceilings = [b for cover, b in layers if cover in CEILING_COVERS and b is not None]
    ceiling = min(ceilings) if ceilings else None
    limit = min(
        summit_altitude - thresholds.margin_m,
        station.altitude_m - thresholds.station_margin_m,
    )
    if ceiling is not None and ceiling <= limit and humidity <= thresholds.dry_rh:
        return SEA, f"plafond {ceiling:.0f} m, station {humidity:.0f} %"
    shown = "absent" if ceiling is None else f"{ceiling:.0f} m"
    return DOUBT, f"plafond {shown}, station {humidity:.0f} %"


def build_slots(
    basin: str,
    summit_altitude: int,
    days: Sequence[str],
    hours: Sequence[int],
    reports: Sequence[MetarReport],
    station_hours: Sequence[StationHour],
    thresholds: Thresholds,
    webcam: Mapping[tuple[str, str, int], str],
) -> list[TruthSlot]:
    """Un créneau par (jour, heure) ; l'étiquette webcam prime sur la règle automatique."""
    stations = station_index(station_hours)
    slots = []
    for day in days:
        for hour in hours:
            label = webcam.get((basin, day, hour))
            if label is not None:
                slots.append(TruthSlot(basin, day, hour, WEBCAM_TO_TRUTH[label], "webcam", label))
                continue
            report, station = observe(reports, stations, day, hour, thresholds.max_age_min)
            truth, reason = classify(report, station, summit_altitude, thresholds)
            slots.append(TruthSlot(basin, day, hour, truth, "auto", reason))
    return slots


def evaluate(inputs: Sequence[CalibrationInput], thresholds: Thresholds) -> Calibration:
    """Accord de la règle avec la webcam pour des seuils donnés (webcam « uncertain » ignorée)."""
    decisive = [item for item in inputs if WEBCAM_TO_TRUTH[item.webcam] != DOUBT]
    agree = judged = 0
    for item in decisive:
        label, _ = classify(item.report, item.station, item.summit_altitude, thresholds)
        if label == DOUBT:
            continue
        judged += 1
        agree += int(label == WEBCAM_TO_TRUTH[item.webcam])
    return Calibration(thresholds, agree, judged, len(decisive))


def calibrate(
    inputs: Sequence[CalibrationInput],
    base: Thresholds = Thresholds(),
    dry_grid: Iterable[int] = range(75, 93),
    cloud_grid: Iterable[int] = range(90, 101),
) -> Calibration:
    """Seuils d'humidité qui maximisent l'accord avec la webcam, à couverture suffisante.

    Départage : accord, puis couverture, puis seuils les plus proches de `base`.
    """
    clouds = list(cloud_grid)
    candidates = [
        evaluate(inputs, replace(base, dry_rh=float(dry), cloud_rh=float(cloud)))
        for dry in dry_grid
        for cloud in clouds
        if cloud > dry
    ]
    return max(
        candidates,
        key=lambda c: (
            (c.coverage or 0.0) >= MIN_COVERAGE,
            c.agreement or 0.0,
            c.coverage or 0.0,
            -abs(c.thresholds.dry_rh - base.dry_rh),
            -abs(c.thresholds.cloud_rh - base.cloud_rh),
        ),
    )


def confusion(
    inputs: Sequence[CalibrationInput], thresholds: Thresholds
) -> Counter[tuple[str, str]]:
    """(étiquette webcam, classe automatique) -> nombre de cas."""
    return Counter(
        (item.webcam, classify(item.report, item.station, item.summit_altitude, thresholds)[0])
        for item in inputs
    )
