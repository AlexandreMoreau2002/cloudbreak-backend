"""
Comparaison de modèles météo (décision D6, story 11.5) : `best_match` contre un autre modèle.

Deux relevés du même sommet et des mêmes jours, demandés avec des `models` différents, sont
rejoués par la V1. Pour le modèle comparé, deux variantes :
  - stricte    : le provider de production tel quel. Une variable absente rend la cellule
                 indisponible (jamais de valeur inventée) ;
  - tolérante  : les niveaux de pression entièrement absents du relevé sont retirés du profil
                 (ex. 975 hPa chez meteofrance_seamless). Mesure ce que vaudrait le modèle si le
                 provider acceptait un profil à 7 niveaux ; ce n'est PAS le comportement actuel.
"""

from pathlib import Path
from collections import Counter
from dataclasses import dataclass
from collections.abc import Sequence

from .metrics import alert_of
from .report import text_table
from .engine import DEFAULT_MODEL, Fixture, ReplayRow, replay_fixture, same_peak


@dataclass(frozen=True)
class VariantSummary:
    """Résumé d'une variante de modèle face à `best_match` sur les mêmes heures."""

    variant: str
    hours: int
    available: int
    unavailable_fields: dict[str, int]
    alerts: int
    compared: int  # heures disponibles dans les deux relevés
    both_alert: int
    only_variant: int
    only_baseline: int
    neither: int
    mean_abs_score_gap: float | None


def pair_fixtures(fixtures: Sequence[Fixture]) -> list[tuple[Fixture, Fixture]]:
    """Couples (best_match, autre modèle) pour le même sommet et les mêmes jours."""
    baselines = [f for f in fixtures if f.model == DEFAULT_MODEL]
    pairs: list[tuple[Fixture, Fixture]] = []
    seen: set[tuple[Path, Path]] = set()
    for other in (f for f in fixtures if f.model != DEFAULT_MODEL):
        for base in baselines:
            key = (base.path.resolve(), other.path.resolve())
            if key in seen:
                continue
            if same_peak(base.lat, base.lng, other.lat, other.lng) and base.dates == other.dates:
                seen.add(key)
                pairs.append((base, other))
    return pairs


def summarize_variant(
    variant_rows: Sequence[ReplayRow], baseline_rows: Sequence[ReplayRow], alert_min: str
) -> VariantSummary:
    """Compare deux listes de lignes alignées (mêmes dates et heures dans le même ordre)."""
    unavailable = Counter(r.unavailable_field for r in variant_rows if r.unavailable_field)
    gaps: list[int] = []
    both = only_variant = only_baseline = neither = 0
    for mine, ref in zip(variant_rows, baseline_rows, strict=True):
        a, b = alert_of(mine, "v1", alert_min), alert_of(ref, "v1", alert_min)
        if a is None or b is None:
            continue
        both += a and b
        only_variant += a and not b
        only_baseline += b and not a
        neither += not a and not b
        assert mine.v1_score is not None and ref.v1_score is not None
        gaps.append(abs(mine.v1_score - ref.v1_score))
    return VariantSummary(
        variant=variant_rows[0].variant if variant_rows else "",
        hours=len(variant_rows),
        available=sum(1 for r in variant_rows if r.v1_verdict is not None),
        unavailable_fields=dict(unavailable),
        alerts=sum(1 for r in variant_rows if alert_of(r, "v1", alert_min)),
        compared=len(gaps),
        both_alert=both,
        only_variant=only_variant,
        only_baseline=only_baseline,
        neither=neither,
        mean_abs_score_gap=None if not gaps else sum(gaps) / len(gaps),
    )


async def compare_pair(
    baseline: Fixture,
    other: Fixture,
    hours: Sequence[int],
    alert_min: str,
    missing_levels: Sequence[int],
) -> tuple[list[ReplayRow], list[ReplayRow], list[VariantSummary]]:
    """Lignes de la base et des variantes ; résumés base, stricte, puis tolérante si utile."""
    base_rows = await replay_fixture(baseline, hours)
    variants = [await replay_fixture(other, hours)]
    if missing_levels:
        variants.append(await replay_fixture(other, hours, skip_levels=missing_levels))
    summaries = [summarize_variant(base_rows, base_rows, alert_min)]
    summaries += [summarize_variant(rows, base_rows, alert_min) for rows in variants]
    all_rows = [row for rows in variants for row in rows]
    return base_rows, all_rows, summaries


def comparison_table(summaries: Sequence[VariantSummary], alert_min: str) -> str:
    body = [
        [
            s.variant,
            s.hours,
            s.available,
            s.alerts,
            s.compared,
            s.both_alert,
            s.only_variant,
            s.only_baseline,
            s.neither,
            "n/a" if s.mean_abs_score_gap is None else f"{s.mean_abs_score_gap:.1f}",
            ", ".join(f"{k} x{v}" for k, v in s.unavailable_fields.items()) or "-",
        ]
        for s in summaries
    ]
    headers = [
        "variante",
        "heures",
        "dispo.",
        f"alertes V1 (>= {alert_min})",
        "comparées",
        "2 alertes",
        "variante seule",
        "best_match seul",
        "aucune",
        "écart moyen de score",
        "indisponible",
    ]
    return text_table(headers, body)
