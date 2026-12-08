"""Rendu du banc de recette : tableau texte lisible, JSON ou CSV (story 11.5)."""

import csv
import io
import json
from collections.abc import Sequence
from dataclasses import asdict, fields

from .engine import ReplayRow
from .metrics import (
    METHODS,
    MethodMetrics,
    ResolvedCase,
    alert_of,
    basin_of,
    compute_metrics,
    group_counts,
    horizon_of,
    metrics_by_group,
)

LABEL_COLUMNS = ("sea_visible_from_summit", "summit_in_cloud", "clear", "uncertain")


def text_table(headers: Sequence[str], body: Sequence[Sequence[object]]) -> str:
    """Tableau texte aligné à gauche, colonnes séparées par deux espaces."""
    cells = [[str(cell) for cell in line] for line in body]
    widths = [max([len(head), *(len(line[i]) for line in cells)]) for i, head in enumerate(headers)]
    lines = ["  ".join(head.ljust(width) for head, width in zip(headers, widths, strict=True))]
    lines.append("  ".join("-" * width for width in widths))
    lines.extend("  ".join(c.ljust(w) for c, w in zip(line, widths, strict=True)) for line in cells)
    return "\n".join(line.rstrip() for line in lines)


def _verdict(score: int | None, verdict: str | None) -> str:
    return "-" if verdict is None else f"{verdict} {score}"


def _top(layer_top: int | None) -> str:
    return "inconnu" if layer_top is None else f"{layer_top} m"


def _detail(row: ReplayRow) -> str:
    if row.unavailable_field is not None:
        return f"indisponible ({row.unavailable_field})"
    assert row.v1_valley_inversion_c is not None
    assert row.valley_cloud_cover_low is not None
    assert row.summit_cloud_cover_low is not None
    return (
        f"haut couche {_top(row.v1_layer_top)}, "
        f"émerge={'oui' if row.v1_summit_emerges else 'non'}, "
        f"brouillard={'oui' if row.v1_ground_fog else 'non'}, "
        f"inv. vallée {row.v1_valley_inversion_c:+.1f} °C, "
        f"nuages bas vallée/sommet {row.valley_cloud_cover_low:.0f}/"
        f"{row.summit_cloud_cover_low:.0f} %"
    )


def rows_table(rows: Sequence[ReplayRow]) -> str:
    """Une ligne par heure : V0, V1, repère et le détail de la décision V1."""
    body = [
        [
            row.peak,
            row.variant,
            row.date,
            f"{row.hour:02d}h",
            _verdict(row.v0_score, row.v0_verdict),
            _verdict(row.v1_score, row.v1_verdict),
            "-" if row.ref_alert is None else ("alerte" if row.ref_alert else "non"),
            _detail(row),
        ]
        for row in rows
    ]
    headers = ["sommet", "modèle", "date", "heure", "V0", "V1", "repère", "détail V1"]
    return text_table(headers, body)


def alert_summary(rows: Sequence[ReplayRow], alert_min: str = "high") -> str:
    """Nombre d'alertes par méthode, puis accords V1/V0 et V1/repère, sur toutes les heures."""
    counts = []
    for method in METHODS:
        available = [p for p in (alert_of(row, method, alert_min) for row in rows) if p is not None]
        counts.append([method, len(rows), len(available), sum(available)])
    table = text_table(["méthode", "heures", "disponibles", f"alertes (>= {alert_min})"], counts)

    pairs = []
    for other in ("v0", "reference"):
        both = [
            (a, b)
            for a, b in (
                (alert_of(r, "v1", alert_min), alert_of(r, other, alert_min)) for r in rows
            )
            if a is not None and b is not None
        ]
        pairs.append(
            [
                f"v1 / {other}",
                len(both),
                sum(a and b for a, b in both),
                sum(a and not b for a, b in both),
                sum(b and not a for a, b in both),
                sum(not a and not b for a, b in both),
            ]
        )
    agreement = text_table(
        ["comparaison", "heures", "deux alertes", "v1 seule", "autre seule", "aucune alerte"],
        pairs,
    )
    return f"{table}\n\n{agreement}"


def rows_csv(rows: Sequence[ReplayRow]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=[f.name for f in fields(ReplayRow)])
    writer.writeheader()
    writer.writerows(asdict(row) for row in rows)
    return buffer.getvalue()


def rows_json(rows: Sequence[ReplayRow]) -> str:
    return json.dumps([asdict(row) for row in rows], indent=1, ensure_ascii=False)


def _percent(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.0f} %"


def metrics_rows(metrics: Sequence[MethodMetrics], first_column: str = "méthode") -> str:
    body = [
        [
            m.method,
            m.judged,
            f"{m.missed}/{m.sea_cases} ({_percent(m.missed_rate)})",
            f"{m.false_alerts}/{m.negative_cases} ({_percent(m.false_alert_rate)})",
            f"{m.uncertain} ({m.alerts_on_uncertain} alertes)",
            m.unavailable,
        ]
        for m in metrics
    ]
    headers = [first_column, "jugés", "mers ratées", "fausses alertes", "incertains", "indispo."]
    return text_table(headers, body)


def metrics_report(
    resolved: Sequence[ResolvedCase], alert_min: str = "high"
) -> tuple[str, dict[str, object]]:
    """Rapport texte et structure JSON des métriques par méthode, bassin et horizon."""
    labeled = [r for r in resolved if r.case.labeled]
    no_row = [r for r in labeled if r.row is None]
    scored = [r for r in labeled if r.row is not None]
    overall = [compute_metrics(scored, method, alert_min) for method in METHODS]

    parts = [
        f"{len(resolved)} cas complets, {len(labeled)} étiquetés, {len(no_row)} sans relevé "
        f"(alerte = verdict >= {alert_min})",
        "",
        metrics_rows(overall),
    ]
    structured: dict[str, object] = {
        "cases": len(resolved),
        "labeled": len(labeled),
        "without_fixture": [r.case.id for r in no_row],
        "alert_min": alert_min,
        "overall": [asdict(m) for m in overall],
    }
    for title, key in (("bassin", basin_of), ("horizon", horizon_of)):
        counts = group_counts(scored, key)
        parts += ["", f"Effectifs par {title} (cas étiquetés)"]
        parts.append(
            text_table(
                [title, "total", *LABEL_COLUMNS],
                [
                    [g, c["total"], *(c[label] for label in LABEL_COLUMNS)]
                    for g, c in counts.items()
                ],
            )
        )
        structured[f"counts_by_{title}"] = counts
        for method in METHODS:
            grouped = metrics_by_group(scored, method, key, alert_min)
            parts += ["", f"Métriques {method} par {title}"]
            parts.append(
                metrics_rows(
                    [replace_method(m, group) for group, m in grouped.items()],
                    first_column=title,
                )
            )
            structured[f"{method}_by_{title}"] = {g: asdict(m) for g, m in grouped.items()}
    return "\n".join(parts), structured


def replace_method(metrics: MethodMetrics, label: str) -> MethodMetrics:
    """Même métriques, étiquetées par le nom du groupe (première colonne du tableau)."""
    return MethodMetrics(**{**asdict(metrics), "method": label})
