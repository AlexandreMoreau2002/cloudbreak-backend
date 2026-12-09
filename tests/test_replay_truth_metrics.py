"""Métriques du banc contre la vérité terrain (story 12.0)."""

import sys
from pathlib import Path
from dataclasses import replace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from replay import truth_metrics  # noqa: E402
from replay.engine import ReplayRow  # noqa: E402
from replay.truth import DOUBT, NO_SEA, SEA, TruthSlot  # noqa: E402

COORDS = {"grenoble": (45.0, 5.6)}


def row(
    day: str,
    verdict: str | None = "high",
    *,
    ref: bool = False,
    horizon: int | None = None,
    gate: str | None = None,
) -> ReplayRow:
    return ReplayRow(
        peak="Moucherotte",
        lat=45.0,
        lng=5.6,
        altitude=1901,
        model="best_match",
        variant="best_match",
        date=day,
        hour=12,
        v0_score=0,
        v0_verdict="none",
        v0_cloud_base=None,
        v1_score=80 if verdict == "high" else 10,
        v1_verdict=verdict,
        v1_layer_top=None,
        v1_summit_emerges=None,
        v1_ground_fog=None,
        v1_valley_inversion_c=None,
        ref_alert=ref,
        valley_cloud_cover_low=None,
        summit_cloud_cover_low=None,
        unavailable_field=None if verdict else "cloud_cover_low",
        v1_gate=gate,
        horizon_days=horizon,
    )


def slot(day: str, label: str) -> TruthSlot:
    return TruthSlot("grenoble", day, 12, label, "auto", "test")


def items() -> list[truth_metrics.Judged]:
    slots = [
        slot("2026-11-01", SEA),  # détectée
        slot("2026-11-02", SEA),  # ratée
        slot("2026-11-03", NO_SEA),  # fausse alerte
        slot("2026-11-04", NO_SEA),  # juste silence
        slot("2026-11-05", DOUBT),
        slot("2026-11-06", SEA),  # sans prévision
    ]
    rows = [
        row("2026-11-01", "high", ref=True),
        row("2026-11-02", "low", gate="G1_vallee_sans_nuages_bas"),
        row("2026-11-03", "high"),
        row("2026-11-04", "low"),
        row("2026-11-05", "high"),
    ]
    return truth_metrics.join(slots, rows, COORDS)


def test_jointure_une_entree_par_ligne_et_sans_prevision() -> None:
    slots = [slot("2026-11-01", SEA), slot("2026-11-02", NO_SEA)]
    rows = [row("2026-11-01"), row("2026-11-01", horizon=0), row("2026-11-03")]
    judged = truth_metrics.join(slots, rows, COORDS)
    assert [(j.slot.date, j.row is not None) for j in judged] == [
        ("2026-11-01", True),
        ("2026-11-01", True),
        ("2026-11-02", False),
    ]
    assert judged[0].dataset == "reglage"
    assert [truth_metrics.horizon_label(j) for j in judged] == [
        "historique",
        "J+0",
        "sans_prevision",
    ]


def test_metriques_v1() -> None:
    metrics = truth_metrics.compute(items(), "v1")
    assert (metrics.sea, metrics.detected, metrics.alerts, metrics.correct_alerts) == (2, 1, 2, 1)
    assert (metrics.no_sea, metrics.doubtful, metrics.unavailable) == (2, 1, 1)
    assert metrics.detection_rate == 0.5 and metrics.precision == 0.5


def test_metriques_repere() -> None:
    metrics = truth_metrics.compute(items(), "reference")
    assert (metrics.detected, metrics.alerts, metrics.correct_alerts) == (1, 1, 1)


def test_mers_ratees_et_fausses_alertes() -> None:
    assert [j.slot.date for j in truth_metrics.missed(items())] == ["2026-11-02"]
    assert [j.slot.date for j in truth_metrics.false_alerts(items())] == ["2026-11-03"]


def test_rapport() -> None:
    text, structured = truth_metrics.truth_report(items())
    assert "Vérité terrain : 6 créneaux" in text and "Seuil MEP" in text
    assert "aucune donnée du jeu de test ni du direct" in text
    assert "G1_vallee_sans_nuages_bas" in text
    assert structured["by_horizon"]["historique"]["v1"]["detected"] == 1
    assert structured["missed"][0]["gate"] == "G1_vallee_sans_nuages_bas"
    assert structured["release"] == {}


def test_jointure_refuse_deux_previsions_pour_un_meme_horizon() -> None:
    other = replace(row("2026-11-01"), model="icon_d2", variant="icon_d2")
    with pytest.raises(ValueError, match="un modèle à la fois"):
        truth_metrics.join([slot("2026-11-01", SEA)], [row("2026-11-01"), other], COORDS)


def test_seuil_mep_lu_sur_le_test_et_le_direct_seulement() -> None:
    slots = [slot("2026-11-01", SEA), slot("2026-01-10", SEA), slot("2026-12-10", SEA)]
    rows = [
        row("2026-11-01", "high", horizon=0),  # réglage : ne décide rien
        row("2026-01-10", "low", horizon=0),  # test
        row("2026-12-10", "high", horizon=1),  # direct
    ]
    text, structured = truth_metrics.truth_report(truth_metrics.join(slots, rows, COORDS))
    assert structured["release"] == {"direct J+1": True, "test J+0": False}
    assert "reglage" not in " ".join(structured["release"])
    assert "test J+0 non atteint" in text and "direct J+1 atteint" in text


def test_seuil_mep_historique_du_test_seulement() -> None:
    slots = [slot("2026-01-10", SEA), slot("2026-12-10", SEA)]
    rows = [
        row("2026-01-10", "high"),  # test, relevé historique : proche de J+0
        row("2026-12-10", "high"),  # direct, relevé historique : ne décide rien
        row("2026-12-10", "low", horizon=2),  # direct, vraie prévision J+2
    ]
    _, structured = truth_metrics.truth_report(truth_metrics.join(slots, rows, COORDS))
    assert structured["release"] == {"direct J+2": False, "test historique (≈ J+0)": True}


def test_seuil_mep_sans_jeu_de_decision() -> None:
    text, structured = truth_metrics.truth_report(items())
    assert structured["release"] == {}
    assert "aucune donnée du jeu de test ni du direct" in text
