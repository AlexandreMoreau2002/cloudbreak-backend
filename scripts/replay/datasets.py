"""
Jeux de dates du banc (story 12.0) : réglage, validation, test et direct.

Règle anti-triche (spec Epic 12, §2) : on règle sur `reglage`, on vérifie sur `validation`,
on suit le `direct` ; le jeu `test` ne se joue qu'avec `--final` et une `--version` nommée,
et chaque passage est tracé dans docs/fiabilite-meteo/suivi/usage-jeu-test.csv.
"""

import csv
from pathlib import Path
from datetime import date, timedelta
from collections.abc import Sequence

TUNING = "reglage"
VALIDATION = "validation"
TEST = "test"
LIVE = "direct"
OTHER = "hors_jeu"
LIVE_FROM = "2026-12-08"
DATASETS: dict[str, tuple[str, str] | None] = {
    TUNING: ("2026-10-01", "2026-12-07"),
    VALIDATION: ("2025-11-01", "2025-12-31"),
    TEST: ("2026-01-01", "2026-03-31"),
    LIVE: None,  # de LIVE_FROM à aujourd'hui
}
USAGE_HEADER = ["date", "version", "commande", "resultats"]


class LockedTestSetError(Exception):
    """Le jeu de test a été demandé sans --final ou sans --version."""


def _range(first: str, last: str) -> list[str]:
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return [(start + timedelta(days=n)).isoformat() for n in range((end - start).days + 1)]


def dataset_of(day: str) -> str:
    for name, bounds in DATASETS.items():
        if bounds is not None and bounds[0] <= day <= bounds[1]:
            return name
    return LIVE if day >= LIVE_FROM else OTHER


def days_of(
    names: Sequence[str], today: str, start: str | None = None, end: str | None = None
) -> list[str]:
    """Jours des jeux demandés, jusqu'à aujourd'hui, bornés par --start et --end."""
    days: set[str] = set()
    for name in names:
        bounds = DATASETS[name] or (LIVE_FROM, today)
        days.update(_range(*bounds))
    return sorted(
        day
        for day in days
        if day <= today and (start is None or day >= start) and (end is None or day <= end)
    )


def guard_test_set(names: Sequence[str], final: bool, version: str | None) -> None:
    if TEST not in names:
        return
    if not final:
        raise LockedTestSetError("le jeu de test est verrouillé : relancer avec --final")
    if not version:
        raise LockedTestSetError("jeu de test : --version est obligatoire (ex. v1-2026-12)")


def record_test_usage(path: Path, version: str, command: str, results: str, today: str) -> None:
    """Ajoute une ligne au journal du jeu de test (créé avec son en-tête au besoin)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if new:
            writer.writerow(USAGE_HEADER)
        writer.writerow([today, version, command, results])
