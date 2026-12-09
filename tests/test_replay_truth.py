"""Vérité terrain du banc (story 12.0) : règle à trois classes, créneaux, calibrage."""

import sys
from pathlib import Path
from datetime import UTC, datetime, timedelta

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from replay import cases, truth  # noqa: E402
from replay.truth_sources import MetarReport, StationHour  # noqa: E402

SUMMIT = 1901
TH = truth.Thresholds()
WHEN = datetime(2026, 12, 7, 11, tzinfo=UTC)  # 12 h à Paris en hiver


def metar(*layers: tuple[str, float | None], raw: str = "LFLS AUTO", age: int = 20) -> MetarReport:
    return MetarReport(WHEN - timedelta(minutes=age), 386.0, tuple(layers), raw)


def station(humidity: float | None, altitude: float = 1730.0) -> StationHour:
    return StationHour(WHEN, humidity, 0.0, altitude)


def item(humidity: float, label: str) -> truth.CalibrationInput:
    return truth.CalibrationInput(metar(("BKN", 900.0)), station(humidity), SUMMIT, label)


def test_creneau_local_en_utc_hiver_et_ete() -> None:
    assert truth.slot_utc("2026-12-07", 12) == WHEN
    assert truth.slot_utc("2026-07-01", 12) == datetime(2026, 7, 1, 10, tzinfo=UTC)


def test_dernier_metar_dans_la_limite_d_age() -> None:
    base = datetime(2026, 12, 7, tzinfo=UTC)
    reports = [
        MetarReport(base + timedelta(hours=10), 386.0, (), "a"),
        MetarReport(base + timedelta(hours=10, minutes=30), 386.0, (), "b"),
        MetarReport(base + timedelta(hours=11, minutes=30), 386.0, (), "c"),
    ]
    assert truth.last_report(reports, base + timedelta(hours=11), 70).raw == "b"
    assert truth.last_report(reports, base + timedelta(hours=12, minutes=30), 70).raw == "c"
    assert truth.last_report(reports, base + timedelta(hours=12, minutes=50), 70) is None


def test_mer_sure() -> None:
    label, reason = truth.classify(metar(("BKN", 900.0)), station(60.0), SUMMIT, TH)
    assert label == truth.SEA and "900" in reason


def test_donnees_absentes_douteux() -> None:
    assert truth.classify(None, station(60.0), SUMMIT, TH)[0] == truth.DOUBT
    assert truth.classify(metar(("BKN", 900.0)), None, SUMMIT, TH)[0] == truth.DOUBT
    assert truth.classify(metar(("BKN", 900.0)), station(None), SUMMIT, TH)[0] == truth.DOUBT


def test_ciel_non_renseigne_douteux() -> None:
    assert truth.classify(metar(raw="LFLS AUTO //////"), station(60.0), SUMMIT, TH) == (
        truth.DOUBT,
        "ciel non renseigné",
    )
    assert truth.classify(metar(("///", None)), station(60.0), SUMMIT, TH)[0] == truth.DOUBT


def test_station_dans_le_nuage_pas_de_mer() -> None:
    assert truth.classify(metar(("BKN", 900.0)), station(98.0), SUMMIT, TH)[0] == truth.NO_SEA


def test_couche_sans_hauteur_douteux() -> None:
    assert truth.classify(metar(("OVC", None)), station(60.0), SUMMIT, TH)[0] == truth.DOUBT


def test_aucune_couche_sous_le_sommet_pas_de_mer() -> None:
    for report in (
        metar(raw="LFLS CAVOK"),
        metar(("FEW", 900.0)),
        metar(("BKN", 2500.0)),
    ):
        assert truth.classify(report, station(60.0), SUMMIT, TH)[0] == truth.NO_SEA


def test_cas_ambigus_douteux() -> None:
    assert truth.classify(metar(("BKN", 900.0)), station(90.0), SUMMIT, TH)[0] == truth.DOUBT
    assert truth.classify(metar(("SCT", 900.0)), station(60.0), SUMMIT, TH)[0] == truth.DOUBT
    # plafond au-dessus de min(sommet - 100, station - 50) = 1680 m
    assert truth.classify(metar(("BKN", 1750.0)), station(60.0), SUMMIT, TH)[0] == truth.DOUBT


def test_creneaux_la_webcam_prime() -> None:
    reports = [metar(("BKN", 900.0))]
    hours = [station(60.0)]
    webcam = {("grenoble", "2026-12-07", 12): cases.CLEAR}
    slots = truth.build_slots(
        "grenoble", SUMMIT, ["2026-12-07"], [12, 15], reports, hours, TH, webcam
    )
    assert [(s.hour, s.label, s.source) for s in slots] == [
        (12, truth.NO_SEA, "webcam"),
        (15, truth.DOUBT, "auto"),
    ]
    [auto] = truth.build_slots("grenoble", SUMMIT, ["2026-12-07"], [12], reports, hours, TH, {})
    assert (auto.label, auto.source) == (truth.SEA, "auto")


def test_calibrage_accord_maximal_avec_assez_de_cas() -> None:
    inputs = [item(h, cases.SEA) for h in (70, 80, 88, 90)]
    inputs += [item(99, cases.CLEAR)] * 3 + [item(83, cases.CLEAR), item(70, cases.UNCERTAIN)]
    result = truth.calibrate(inputs)
    assert (result.thresholds.dry_rh, result.thresholds.cloud_rh) == (82.0, 97.0)
    assert (result.agree, result.judged, result.total) == (5, 5, 8)
    assert result.accepted and result.agreement == 1.0 and result.coverage == 0.625


def test_calibrage_refuse_sous_90_pourcent() -> None:
    assert not truth.calibrate([item(70, cases.CLEAR), item(70, cases.SEA)]).accepted


def test_matrice_de_confusion() -> None:
    inputs = [item(70, cases.SEA), item(99, cases.SEA), item(90, cases.CLEAR)]
    assert truth.confusion(inputs, TH) == {
        (cases.SEA, truth.SEA): 1,
        (cases.SEA, truth.NO_SEA): 1,
        (cases.CLEAR, truth.DOUBT): 1,
    }
