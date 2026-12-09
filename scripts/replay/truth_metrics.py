"""
Métriques du banc contre la vérité terrain (story 12.0) : mers détectées, annonces justes.

Une « annonce » est un verdict au moins égal à --alert-min (high par défaut), comme au banc
11.5. Les créneaux « douteux » ne comptent ni pour ni contre ; un créneau tranché sans
prévision exploitable est compté à part (indisponible). Les chiffres sont donnés par horizon
(historique, J+0, J+1, J+2), car un même créneau est jugé une fois par prévision.
Seuil MEP (spec Epic 12, §1) : au moins 75 % des mers sûres détectées et au moins 85 %
d'annonces justes. Il se lit par horizon sur le jeu de test et sur le direct seulement : les
jeux de réglage et de validation ont servi à régler le score, ils ne peuvent pas le juger.
Le jeu de test, passé, n'a que des relevés historiques (premières heures de chaque run, proches
de J+0) : J+1 et J+2 ne se jugent que sur le direct, et seulement sur ses prévisions capturées.
"""

from typing import Any
from dataclasses import asdict, dataclass
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence

from .engine import ReplayRow
from .report import text_table
from .datasets import LIVE, TEST, dataset_of
from .truth import DOUBT, NO_SEA, SEA, TruthSlot
from .metrics import DEFAULT_ALERT_MIN, METHODS, alert_of

RELEASE_DETECTION = 0.75
RELEASE_PRECISION = 0.85
DECISION_DATASETS = (TEST, LIVE)
HISTORICAL = "historique"
NO_FORECAST = "sans_prevision"
HEADERS = [
    "groupe",
    "méthode",
    "mers sûres",
    "détectées",
    "détection",
    "annonces",
    "justes",
    "annonces justes",
    "indisp.",
    "douteux",
]


@dataclass(frozen=True)
class Judged:
    slot: TruthSlot
    row: ReplayRow | None
    dataset: str


@dataclass(frozen=True)
class TruthMetrics:
    method: str
    sea: int  # mers sûres avec une prévision exploitable
    detected: int
    alerts: int  # annonces sur des créneaux tranchés
    correct_alerts: int
    no_sea: int
    doubtful: int
    unavailable: int  # créneaux tranchés sans prévision exploitable

    @property
    def detection_rate(self) -> float | None:
        return None if self.sea == 0 else self.detected / self.sea

    @property
    def precision(self) -> float | None:
        return None if self.alerts == 0 else self.correct_alerts / self.alerts


def _key(lat: float, lng: float, day: str, hour: int) -> tuple[float, float, str, int]:
    return (round(lat, 3), round(lng, 3), day, hour)


def join(
    slots: Sequence[TruthSlot],
    rows: Sequence[ReplayRow],
    peak_coords: Mapping[str, tuple[float, float]],
) -> list[Judged]:
    """Une entrée par (créneau, ligne rejouée) ; une entrée sans ligne si aucune prévision.

    Un créneau a au plus une prévision par horizon : deux lignes au même horizon viennent de
    modèles ou de variantes mélangés, et chaque créneau serait compté plusieurs fois.
    """
    index: dict[tuple[float, float, str, int], list[ReplayRow]] = defaultdict(list)
    for row in rows:
        index[_key(row.lat, row.lng, row.date, row.hour)].append(row)
    judged: list[Judged] = []
    for slot in slots:
        lat, lng = peak_coords[slot.basin]
        matches = index.get(_key(lat, lng, slot.date, slot.hour), [])
        dataset = dataset_of(slot.date)
        horizons = [row.horizon_days for row in matches]
        if len(set(horizons)) != len(horizons):
            raise ValueError(
                f"plusieurs prévisions pour {slot.basin} {slot.date} {slot.hour} h au même "
                "horizon (modèles ou variantes mélangés) : évaluer un modèle à la fois"
            )
        if not matches:
            judged.append(Judged(slot, None, dataset))
        for row in matches:
            judged.append(Judged(slot, row, dataset))
    return judged


def horizon_label(item: Judged) -> str:
    if item.row is None:
        return NO_FORECAST
    return HISTORICAL if item.row.horizon_days is None else f"J+{item.row.horizon_days}"


def release_group(item: Judged) -> str | None:
    """Groupe du seuil MEP, ou None : hors jeu de décision, sans prévision, ou relevé
    historique du direct (le direct se juge sur ses vraies prévisions, J+0 à J+2)."""
    if item.row is None or item.dataset not in DECISION_DATASETS:
        return None
    if item.dataset == LIVE and item.row.horizon_days is None:
        return None
    label = horizon_label(item)
    return f"{item.dataset} {label} (≈ J+0)" if label == HISTORICAL else f"{item.dataset} {label}"


def _alert(item: Judged, method: str, alert_min: str) -> bool | None:
    return None if item.row is None else alert_of(item.row, method, alert_min)


def compute(
    items: Sequence[Judged], method: str, alert_min: str = DEFAULT_ALERT_MIN
) -> TruthMetrics:
    counts = dict.fromkeys(
        ("sea", "detected", "alerts", "correct_alerts", "no_sea", "doubtful", "unavailable"), 0
    )
    for item in items:
        if item.slot.label == DOUBT:
            counts["doubtful"] += 1
            continue
        alert = _alert(item, method, alert_min)
        if alert is None:
            counts["unavailable"] += 1
            continue
        sea = item.slot.label == SEA
        counts["sea" if sea else "no_sea"] += 1
        counts["detected"] += int(sea and alert)
        counts["alerts"] += int(alert)
        counts["correct_alerts"] += int(sea and alert)
    return TruthMetrics(method=method, **counts)


def missed(
    items: Sequence[Judged], method: str = "v1", alert_min: str = DEFAULT_ALERT_MIN
) -> list[Judged]:
    return [i for i in items if i.slot.label == SEA and _alert(i, method, alert_min) is False]


def false_alerts(
    items: Sequence[Judged], method: str = "v1", alert_min: str = DEFAULT_ALERT_MIN
) -> list[Judged]:
    return [i for i in items if i.slot.label == NO_SEA and _alert(i, method, alert_min) is True]


def grouped(items: Sequence[Judged], key: Callable[[Judged], str]) -> dict[str, list[Judged]]:
    groups: dict[str, list[Judged]] = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    return dict(sorted(groups.items()))


def meets_release(metrics: TruthMetrics) -> bool:
    return (metrics.detection_rate or 0.0) >= RELEASE_DETECTION and (
        metrics.precision or 0.0
    ) >= RELEASE_PRECISION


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


def _case(item: Judged) -> dict[str, Any]:
    row = item.row
    return {
        "basin": item.slot.basin,
        "date": item.slot.date,
        "hour": item.slot.hour,
        "horizon": horizon_label(item),
        "source": item.slot.source,
        "reason": item.slot.reason,
        "gate": None if row is None else row.v1_gate,
        "v1_score": None if row is None else row.v1_score,
        "v1_verdict": None if row is None else row.v1_verdict,
    }


def _case_line(case: dict[str, Any]) -> str:
    return (
        f"{case['basin']} {case['date']} {case['hour']:02d} h {case['horizon']} "
        f"({case['source']} : {case['reason']}) -> porte {case['gate'] or 'inconnue'}, "
        f"V1 {case['v1_score']} {case['v1_verdict']}"
    )


def _v1_table(
    items: Sequence[Judged], key: Callable[[Judged], str], alert_min: str
) -> tuple[str, dict[str, Any]]:
    lines, data = [], {}
    for name, group in grouped(items, key).items():
        metrics = compute(group, "v1", alert_min)
        lines.append(_line(name, metrics))
        data[name] = _as_dict(metrics)
    return text_table(HEADERS, lines), data


def truth_report(
    items: Sequence[Judged], alert_min: str = DEFAULT_ALERT_MIN
) -> tuple[str, dict[str, Any]]:
    """Rapport texte et structure JSON : par horizon, par bassin, par jeu, cas ratés."""
    slots = list({(i.slot.basin, i.slot.date, i.slot.hour): i.slot for i in items}.values())
    labels = Counter(slot.label for slot in slots)
    webcam = sum(slot.source == "webcam" for slot in slots)
    header = (
        f"Vérité terrain : {len(slots)} créneaux — mer sûre {labels[SEA]}, "
        f"pas de mer sûre {labels[NO_SEA]}, douteux {labels[DOUBT]} (webcam : {webcam})"
    )

    horizon_lines: list[list[object]] = []
    by_horizon: dict[str, dict[str, Any]] = {}
    for horizon, group in grouped(items, horizon_label).items():
        by_horizon[horizon] = {}
        for method in METHODS:
            metrics = compute(group, method, alert_min)
            horizon_lines.append(_line(horizon, metrics))
            by_horizon[horizon][method] = _as_dict(metrics)
    decisive = [i for i in items if release_group(i) is not None]
    release = {
        name: meets_release(compute(group, "v1", alert_min))
        for name, group in grouped(decisive, lambda i: str(release_group(i))).items()
    }
    release_text = " ; ".join(
        f"{name} {'atteint' if ok else 'non atteint'}" for name, ok in release.items()
    )

    basin_text, by_basin = _v1_table(
        items, lambda i: f"{i.slot.basin} {horizon_label(i)}", alert_min
    )
    dataset_text, by_dataset = _v1_table(
        items, lambda i: f"{i.dataset} {horizon_label(i)}", alert_min
    )
    missed_cases = [_case(item) for item in missed(items, "v1", alert_min)]
    false_cases = [_case(item) for item in false_alerts(items, "v1", alert_min)]

    text = "\n\n".join(
        [
            header,
            "Par horizon\n" + text_table(HEADERS, horizon_lines),
            f"Seuil MEP (V1 : détection >= {RELEASE_DETECTION * 100:.0f} %, annonces justes "
            f">= {RELEASE_PRECISION * 100:.0f} %, sur le jeu de test et les prévisions du "
            "direct ; J+1 et J+2 ne se jugent que sur le direct) : "
            + (release_text or "aucune donnée du jeu de test ni du direct"),
            "Par bassin (V1)\n" + basin_text,
            "Par jeu (V1)\n" + dataset_text,
            f"Mers ratées par V1 ({len(missed_cases)})\n"
            + ("\n".join(map(_case_line, missed_cases)) or "aucune"),
            f"Fausses alertes de V1 ({len(false_cases)})\n"
            + ("\n".join(map(_case_line, false_cases)) or "aucune"),
        ]
    )
    structured = {
        "slots": {
            "total": len(slots),
            "sea": labels[SEA],
            "no_sea": labels[NO_SEA],
            "doubtful": labels[DOUBT],
            "webcam": webcam,
        },
        "by_horizon": by_horizon,
        "by_basin": by_basin,
        "by_dataset": by_dataset,
        "release": release,
        "missed": missed_cases,
        "false_alerts": false_cases,
    }
    return text, structured
