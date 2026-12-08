"""
Métriques du banc de recette (story 11.5), calculées SEULEMENT sur les cas étiquetés.

Une méthode (V0, V1, repère) prédit une « alerte mer de nuages » ou non :
  - V0 et V1 : alerte si le verdict est au moins `alert_min` (défaut `high`, ordre
    none < low < medium < high) ;
  - repère   : alerte si « couche en vallée et sommet dégagé » (voir replay/reference.py).

Définitions (étiquettes humaines) :
  mer ratée     : étiquette `sea_visible_from_summit` et aucune alerte
  fausse alerte : étiquette `summit_in_cloud` ou `clear` et une alerte
  cas incertain : étiquette `uncertain` ; comptés, jamais jugés
  indisponible  : la méthode n'a pas de prédiction (cellule indisponible, D1) ; compté à part,
                  ni raté ni fausse alerte

Taux : mers ratées / cas `sea` jugés ; fausses alertes / cas `summit_in_cloud` + `clear` jugés.
Aucun seuil « acceptable » n'est fixé ici : il est à décider avec Alex.
"""

from dataclasses import dataclass
from collections import defaultdict
from collections.abc import Callable, Sequence

from .engine import ReplayRow, same_peak
from .cases import CLEAR, IN_CLOUD, SEA, UNCERTAIN, Case

VERDICT_RANK = {"none": 0, "low": 1, "medium": 2, "high": 3}
METHODS = ("v0", "v1", "reference")
DEFAULT_ALERT_MIN = "high"
UNKNOWN_HORIZON = "non renseigné"


@dataclass(frozen=True)
class ResolvedCase:
    """Un cas et l'heure rejouée qui lui correspond (None : aucun relevé pour ce cas)."""

    case: Case
    row: ReplayRow | None


@dataclass(frozen=True)
class MethodMetrics:
    method: str
    judged: int  # cas sea / summit_in_cloud / clear avec une prédiction
    sea_cases: int
    negative_cases: int  # summit_in_cloud + clear
    hits: int
    missed: int
    false_alerts: int
    correct_rejections: int
    uncertain: int
    alerts_on_uncertain: int
    unavailable: int

    @property
    def missed_rate(self) -> float | None:
        return None if self.sea_cases == 0 else self.missed / self.sea_cases

    @property
    def false_alert_rate(self) -> float | None:
        return None if self.negative_cases == 0 else self.false_alerts / self.negative_cases


def alert_of(row: ReplayRow, method: str, alert_min: str = DEFAULT_ALERT_MIN) -> bool | None:
    """Prédiction d'une méthode pour une heure : True/False, ou None si indisponible."""
    if method == "reference":
        return row.ref_alert
    verdict = row.v0_verdict if method == "v0" else row.v1_verdict
    if verdict is None:
        return None
    return VERDICT_RANK[verdict] >= VERDICT_RANK[alert_min]


def compute_metrics(
    resolved: Sequence[ResolvedCase], method: str, alert_min: str = DEFAULT_ALERT_MIN
) -> MethodMetrics:
    """Mers ratées, fausses alertes, incertains pour une méthode, sur les cas étiquetés."""
    counts = defaultdict(int)
    for item in resolved:
        label = item.case.label
        if label is None or item.row is None:
            continue
        alert = alert_of(item.row, method, alert_min)
        if label == UNCERTAIN:
            counts["uncertain"] += 1
            counts["alerts_on_uncertain"] += 1 if alert else 0
        elif alert is None:
            counts["unavailable"] += 1
        elif label == SEA:
            counts["sea_cases"] += 1
            counts["hits" if alert else "missed"] += 1
        elif label in (IN_CLOUD, CLEAR):
            counts["negative_cases"] += 1
            counts["false_alerts" if alert else "correct_rejections"] += 1
    return MethodMetrics(
        method=method,
        judged=counts["sea_cases"] + counts["negative_cases"],
        sea_cases=counts["sea_cases"],
        negative_cases=counts["negative_cases"],
        hits=counts["hits"],
        missed=counts["missed"],
        false_alerts=counts["false_alerts"],
        correct_rejections=counts["correct_rejections"],
        uncertain=counts["uncertain"],
        alerts_on_uncertain=counts["alerts_on_uncertain"],
        unavailable=counts["unavailable"],
    )


def basin_of(item: ResolvedCase) -> str:
    return item.case.basin


def horizon_of(item: ResolvedCase) -> str:
    horizon = item.case.horizon_days
    return UNKNOWN_HORIZON if horizon is None else f"J+{horizon}"


def group_counts(
    resolved: Sequence[ResolvedCase], key: Callable[[ResolvedCase], str]
) -> dict[str, dict[str, int]]:
    """Effectifs de cas étiquetés par groupe (bassin ou horizon), un compteur par étiquette."""
    groups: dict[str, dict[str, int]] = {}
    for item in resolved:
        if item.case.label is None:
            continue
        group = groups.setdefault(
            key(item), {"total": 0, SEA: 0, IN_CLOUD: 0, CLEAR: 0, UNCERTAIN: 0}
        )
        group["total"] += 1
        group[item.case.label] += 1
    return dict(sorted(groups.items()))


def metrics_by_group(
    resolved: Sequence[ResolvedCase],
    method: str,
    key: Callable[[ResolvedCase], str],
    alert_min: str = DEFAULT_ALERT_MIN,
) -> dict[str, MethodMetrics]:
    """Métriques d'une méthode pour chaque groupe (bassin ou horizon)."""
    buckets: dict[str, list[ResolvedCase]] = defaultdict(list)
    for item in resolved:
        buckets[key(item)].append(item)
    return {
        group: compute_metrics(items, method, alert_min) for group, items in sorted(buckets.items())
    }


def resolve_cases(
    cases: Sequence[Case], rows: Sequence[ReplayRow], model: str | None = None
) -> list[ResolvedCase]:
    """Associe chaque cas complet à sa ligne rejouée (même sommet, date, heure, modèle)."""
    resolved = []
    for case in cases:
        if not case.complete:
            continue
        row = next(
            (
                r
                for r in rows
                if same_peak(r.lat, r.lng, case.lat, case.lng)
                and r.date == case.date
                and r.hour == case.hour
                and (model is None or r.variant == model)
            ),
            None,
        )
        resolved.append(ResolvedCase(case=case, row=row))
    return resolved
