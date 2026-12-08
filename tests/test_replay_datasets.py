"""Jeux de dates du banc (story 12.0) et verrou du jeu de test (règle anti-triche)."""

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from replay import datasets  # noqa: E402


def test_jeu_d_un_jour() -> None:
    assert datasets.dataset_of("2026-11-15") == datasets.TUNING
    assert datasets.dataset_of("2025-12-31") == datasets.VALIDATION
    assert datasets.dataset_of("2026-02-01") == datasets.TEST
    assert datasets.dataset_of("2026-12-08") == datasets.LIVE
    assert datasets.dataset_of("2026-05-01") == datasets.OTHER


def test_jours_d_un_jeu() -> None:
    tuning = datasets.days_of([datasets.TUNING], today="2026-12-20")
    assert (tuning[0], tuning[-1], len(tuning)) == ("2026-10-01", "2026-12-07", 68)
    assert datasets.days_of([datasets.LIVE], today="2026-12-10") == [
        "2026-12-08",
        "2026-12-09",
        "2026-12-10",
    ]
    clipped = datasets.days_of(
        [datasets.TUNING], today="2026-12-20", start="2026-12-01", end="2026-12-31"
    )
    assert clipped == [f"2026-12-0{day}" for day in range(1, 8)]


def test_verrou_du_jeu_de_test() -> None:
    datasets.guard_test_set([datasets.TUNING, datasets.VALIDATION], final=False, version=None)
    datasets.guard_test_set([datasets.TEST], final=True, version="v1-2026-12")
    with pytest.raises(datasets.LockedTestSetError, match="--final"):
        datasets.guard_test_set([datasets.TEST], final=False, version="v1")
    with pytest.raises(datasets.LockedTestSetError, match="--version"):
        datasets.guard_test_set([datasets.TEST], final=True, version=None)


def test_trace_d_usage(tmp_path: Path) -> None:
    path = tmp_path / "suivi" / "usage.csv"
    datasets.record_test_usage(path, "v1", "truth test", "V1 J+0 : 60 % / 80 %", "2026-12-08")
    datasets.record_test_usage(path, "v2", "truth test", "V2 J+0 : 70 % / 85 %", "2026-12-09")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "date,version,commande,resultats"
    assert lines[2].startswith("2026-12-09,v2,truth test,") and len(lines) == 3
