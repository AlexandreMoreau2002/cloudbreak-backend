"""
Méthode « J0 observé » du banc (story 12.5) : ce que l'observation récente dit d'un créneau.

La vérité d'un créneau (jour J, heure H) vient du METAR et de la station d'altitude à l'heure
H (truth.py). Lire l'observation de l'heure H recopierait la vérité : chaque méthode ne lit
que des observations antérieures d'au moins `lag` heures (l'observation de 7 h pour le
créneau de 9 h avec un délai de 2 h). Les intervalles horaires de la station (début ou fin
d'heure selon la source) ne se recouvrent donc jamais entre la vérité et l'observation lue.
La persistance de la veille lit l'observation de la même heure, la veille (24 h avant).

Le banc rejoue le code de production : l'observation est classée par
`app.domain.observation.observed_state` (même règle et mêmes seuils que la vérité,
`truth.classify` ; un test vérifie l'accord), et la combinaison avec V1 est
`app.domain.observation.combine`. Méthodes (True = annonce) :
- obs_{L}h     : l'observation de H - L heures est une mer ;
- v1|obs_{L}h  : V1 annonce, ou l'observation de H - L heures est une mer ;
- v1-veto_{L}h : `combine` (règle de production) : une mer observée donne `high`, une
                 observation « pas de mer » ramène V1 à `low` au plus, sinon V1 inchangé ;
- veille       : la même heure, la veille, était une mer sûre ;
- v1|veille    : V1 annonce, ou la même heure, la veille, était une mer sûre.
Une observation ne dit rien de J+1 : le rapport ne juge que J0 (relevés historiques et J+0).
Un créneau sans prévision V1 reste « indisponible » pour toutes les méthodes, afin de les
comparer sur les mêmes créneaux.
"""

from typing import Any
from datetime import date, datetime, timedelta
from dataclasses import asdict, dataclass
from collections.abc import Callable, Mapping, Sequence

from app.domain import observation as domain

from .engine import ReplayRow
from .report import text_table
from .truth_sources import MetarReport, StationHour
from .metrics import DEFAULT_ALERT_MIN, VERDICT_RANK, alert_of
from .truth_metrics import HEADERS, Judged, TruthMetrics, grouped, horizon_label
from .truth import (
    SEA,
    DOUBT,
    NO_SEA,
    CLEAR_TOKENS,
    Thresholds,
    slot_utc,
    last_report,
    station_index,
)

DEFAULT_LAGS = (2, 3)
MIN_LAG_HOURS = 2  # en dessous, l'observation recouvre la vérité du créneau

SlotKey = tuple[str, str, int]  # (bassin, date, heure locale)


@dataclass(frozen=True)
class Observed:
    """Classe de l'observation lue avant un créneau : par délai (heures), et la veille."""

    by_lag: Mapping[int, str]
    yesterday: str


Predictor = Callable[[ReplayRow, Observed, str], bool | None]
TO_DOMAIN = {SEA: domain.SEA, NO_SEA: domain.NO_SEA, DOUBT: domain.UNKNOWN}
FROM_DOMAIN = {state: label for label, state in TO_DOMAIN.items()}


def to_observation(
    report: MetarReport | None, station: StationHour | None, when: datetime
) -> domain.Observation | None:
    """Observation du domaine à partir du METAR et de l'heure de station du banc."""
    if report is None:
        return None
    return domain.Observation(
        observed_at=when,
        layers=tuple(domain.ObservedLayer(cover, base) for cover, base in report.layers),
        sky_clear=any(token in CLEAR_TOKENS for token in report.raw.split()),
        station_altitude_m=None if station is None else station.altitude_m,
        station_humidity=None if station is None else station.humidity,
    )


def observed_label(
    reports: Sequence[MetarReport],
    stations: Mapping[Any, StationHour],
    summit_altitude: int,
    thresholds: Thresholds,
    day: str,
    hour: int,
    lag_hours: int,
) -> str:
    """Classe (SEA, NO_SEA, DOUBT) de l'observation faite `lag_hours` avant le créneau.

    Seul `max_age_min` des seuils du banc sert ici (âge du METAR retenu) : la classe vient du
    domaine, dont les seuils sont ceux de basins.json (vérifié par les tests du banc).
    """
    when = slot_utc(day, hour) - timedelta(hours=lag_hours)
    report = last_report(reports, when, thresholds.max_age_min)
    observation = to_observation(report, stations.get(when), when)
    if observation is None:
        return DOUBT
    return FROM_DOMAIN[domain.observed_state(observation, summit_altitude)]


def observe_basin(
    basin: str,
    summit_altitude: int,
    days: Sequence[str],
    hours: Sequence[int],
    reports: Sequence[MetarReport],
    station_hours: Sequence[StationHour],
    thresholds: Thresholds,
    lags: Sequence[int] = DEFAULT_LAGS,
) -> dict[SlotKey, Observed]:
    """Observations antérieures de chaque créneau ; ValueError pour un délai sous 2 h.

    La veille utilise ici la seule règle automatique ; une priorité webcam changerait les
    chiffres de référence du banc et n'est donc pas appliquée.
    """
    if any(lag < MIN_LAG_HOURS for lag in lags):
        raise ValueError(f"délai d'observation sous {MIN_LAG_HOURS} h : la vérité serait recopiée")
    stations = station_index(station_hours)
    observed: dict[SlotKey, Observed] = {}
    for day in days:
        previous = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        for hour in hours:
            by_lag = {
                lag: observed_label(reports, stations, summit_altitude, thresholds, day, hour, lag)
                for lag in lags
            }
            yesterday = observed_label(
                reports, stations, summit_altitude, thresholds, previous, hour, 0
            )
            observed[(basin, day, hour)] = Observed(by_lag, yesterday)
    return observed


def _ranked(verdict: str, alert_min: str) -> bool:
    return VERDICT_RANK[verdict] >= VERDICT_RANK[alert_min]


def methods(lags: Sequence[int] = DEFAULT_LAGS) -> list[tuple[str, Predictor]]:
    """Méthodes jugées, dans l'ordre du rapport : V1, puis chaque délai, puis la veille."""

    def v1(row: ReplayRow, seen: Observed, alert_min: str) -> bool | None:
        return alert_of(row, "v1", alert_min)

    def obs(lag: int) -> Predictor:
        return lambda row, seen, alert_min: seen.by_lag[lag] == SEA

    def either(lag: int) -> Predictor:
        return lambda row, seen, alert_min: bool(v1(row, seen, alert_min)) or (
            seen.by_lag[lag] == SEA
        )

    def veto(lag: int) -> Predictor:
        def predictor(row: ReplayRow, seen: Observed, alert_min: str) -> bool | None:
            if row.v1_score is None or row.v1_verdict is None:
                return None
            state = TO_DOMAIN[seen.by_lag[lag]]
            return _ranked(domain.combine(row.v1_score, row.v1_verdict, state)[1], alert_min)

        return predictor

    def veille(row: ReplayRow, seen: Observed, alert_min: str) -> bool | None:
        return seen.yesterday == SEA

    def v1_or_veille(row: ReplayRow, seen: Observed, alert_min: str) -> bool | None:
        return bool(v1(row, seen, alert_min)) or seen.yesterday == SEA

    table: list[tuple[str, Predictor]] = [("v1", v1)]
    for lag in lags:
        table += [(f"obs_{lag}h", obs(lag)), (f"v1|obs_{lag}h", either(lag))]
        table.append((f"v1-veto_{lag}h", veto(lag)))
    table += [("veille", veille), ("v1|veille", v1_or_veille)]
    return table


def is_j0(item: Judged) -> bool:
    """Relevé historique (≈ J+0), prévision J+0, ou créneau sans prévision."""
    return item.row is None or item.row.horizon_days in (None, 0)


def predict(
    item: Judged,
    observed: Mapping[SlotKey, Observed],
    predictor: Predictor,
    alert_min: str = DEFAULT_ALERT_MIN,
) -> bool | None:
    """Annonce d'une méthode pour un créneau jugé, None si V1 n'a pas de prévision."""
    if item.row is None or alert_of(item.row, "v1", alert_min) is None:
        return None
    seen = observed[(item.slot.basin, item.slot.date, item.slot.hour)]
    return predictor(item.row, seen, alert_min)


def compute(
    items: Sequence[Judged],
    observed: Mapping[SlotKey, Observed],
    name: str,
    predictor: Predictor,
    alert_min: str = DEFAULT_ALERT_MIN,
) -> TruthMetrics:
    """Mers détectées et annonces justes d'une méthode, comme truth_metrics.compute."""
    counts = dict.fromkeys(
        ("sea", "detected", "alerts", "correct_alerts", "no_sea", "doubtful", "unavailable"), 0
    )
    for item in items:
        if item.slot.label == DOUBT:
            counts["doubtful"] += 1
            continue
        alert = predict(item, observed, predictor, alert_min)
        if alert is None:
            counts["unavailable"] += 1
            continue
        sea = item.slot.label == SEA
        counts["sea" if sea else "no_sea"] += 1
        counts["detected"] += int(sea and alert)
        counts["alerts"] += int(alert)
        counts["correct_alerts"] += int(sea and alert)
    return TruthMetrics(method=name, **counts)


def changes(
    items: Sequence[Judged],
    observed: Mapping[SlotKey, Observed],
    predictor: Predictor,
    alert_min: str = DEFAULT_ALERT_MIN,
) -> dict[str, list[Judged]]:
    """Créneaux tranchés où la méthode change l'annonce de V1 : gagnés ou perdus."""
    result: dict[str, list[Judged]] = {
        "mers_gagnees": [],
        "fausses_alertes_ajoutees": [],
        "mers_perdues": [],
        "fausses_alertes_retirees": [],
    }
    for item in items:
        if item.slot.label == DOUBT or item.row is None:
            continue
        v1 = alert_of(item.row, "v1", alert_min)
        alert = predict(item, observed, predictor, alert_min)
        if v1 is None or alert is None or alert == v1:
            continue
        sea = item.slot.label == SEA
        if alert:
            result["mers_gagnees" if sea else "fausses_alertes_ajoutees"].append(item)
        else:
            result["mers_perdues" if sea else "fausses_alertes_retirees"].append(item)
    return result


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f} %"


def _line(group: str, m: TruthMetrics) -> list[object]:
    return [
        group,
        m.method,
        m.sea,
        m.detected,
        _rate(m.detection_rate),
        m.alerts,
        m.correct_alerts,
        _rate(m.precision),
        m.unavailable,
        m.doubtful,
    ]


def _as_dict(metrics: TruthMetrics) -> dict[str, Any]:
    return {
        **asdict(metrics),
        "detection_rate": metrics.detection_rate,
        "precision": metrics.precision,
    }


def _table(
    items: Sequence[Judged],
    observed: Mapping[SlotKey, Observed],
    key: Callable[[Judged], str],
    table: Sequence[tuple[str, Predictor]],
    alert_min: str,
) -> tuple[str, dict[str, dict[str, Any]]]:
    lines: list[list[object]] = []
    data: dict[str, dict[str, Any]] = {}
    for group, members in grouped(items, key).items():
        data[group] = {}
        for name, predictor in table:
            metrics = compute(members, observed, name, predictor, alert_min)
            lines.append(_line(group, metrics))
            data[group][name] = _as_dict(metrics)
    return text_table(HEADERS, lines), data


def _case(item: Judged, seen: Observed) -> str:
    row = item.row
    lags = ", ".join(f"{lag} h avant : {label}" for lag, label in sorted(seen.by_lag.items()))
    return (
        f"{item.slot.basin} {item.slot.date} {item.slot.hour:02d} h {horizon_label(item)} "
        f"(vérité {item.slot.label}, {item.slot.source} : {item.slot.reason}) ; "
        f"V1 {None if row is None else row.v1_verdict} ; obs. {lags} ; veille {seen.yesterday}"
    )


def observed_report(
    items: Sequence[Judged],
    observed: Mapping[SlotKey, Observed],
    lags: Sequence[int] = DEFAULT_LAGS,
    alert_min: str = DEFAULT_ALERT_MIN,
) -> tuple[str, dict[str, Any]]:
    """Rapport texte et JSON des méthodes observées, sur J0 seulement."""
    j0 = [item for item in items if is_j0(item)]
    table = methods(lags)
    by_name = dict(table)
    horizon_text, by_horizon = _table(j0, observed, horizon_label, table, alert_min)
    basin_text, by_basin = _table(
        j0, observed, lambda i: f"{i.slot.basin} {horizon_label(i)}", table, alert_min
    )
    dataset_text, by_dataset = _table(
        j0, observed, lambda i: f"{i.dataset} {horizon_label(i)}", table, alert_min
    )
    hour_text, by_hour = _table(
        j0, observed, lambda i: f"{i.slot.hour:02d} h {horizon_label(i)}", table, alert_min
    )
    first = min(lags)
    detail: dict[str, dict[str, list[dict[str, Any]]]] = {}
    blocks: list[str] = []
    for name in (f"v1|obs_{first}h", f"v1-veto_{first}h", "v1|veille"):
        found = changes(j0, observed, by_name[name], alert_min)
        detail[name] = {}
        for kind, members in found.items():
            cases = [
                _case(item, observed[(item.slot.basin, item.slot.date, item.slot.hour)])
                for item in members
            ]
            detail[name][kind] = [
                {
                    "basin": item.slot.basin,
                    "date": item.slot.date,
                    "hour": item.slot.hour,
                    "horizon": horizon_label(item),
                    "label": item.slot.label,
                }
                for item in members
            ]
            if cases:
                blocks.append(f"{name} : {kind} ({len(cases)})\n" + "\n".join(cases))
    lag_text = ", ".join(f"{lag} h" for lag in lags)
    text = "\n\n".join(
        [
            f"J0 observé (story 12.5) : observation lue {lag_text} avant le créneau, "
            "jamais à l'heure jugée ; veille = même heure, 24 h avant",
            "Par horizon (J0)\n" + horizon_text,
            "Par bassin\n" + basin_text,
            "Par jeu\n" + dataset_text,
            "Par heure du créneau\n" + hour_text,
            *blocks,
        ]
    )
    structured = {
        "lags_hours": list(lags),
        "by_horizon": by_horizon,
        "by_basin": by_basin,
        "by_dataset": by_dataset,
        "by_hour": by_hour,
        "changes": detail,
    }
    return text, structured
