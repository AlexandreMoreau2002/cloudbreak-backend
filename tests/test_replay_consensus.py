"""Tests du consensus du banc de vérité, sans appel réseau."""

from dataclasses import replace
from pathlib import Path
from typing import Any

from replay.consensus import combine, sunshine_by_hour, surface_rows_all
from replay.engine import Fixture, ReplayRow


def _fixture(document: dict[str, Any]) -> Fixture:
    return Fixture(
        path=Path("fixture.json"),
        name="Sommet",
        slug="sommet",
        lat=45.0,
        lng=5.0,
        altitude=1000,
        model="meteoswiss_icon_ch2",
        dates=["2026-12-01"],
        document=document,
    )


def _hourly(**values: list[object]) -> dict[str, list[object]]:
    base: dict[str, list[object]] = {"time": ["2026-12-01T12:00"]}
    base.update(values)
    return base


def _document(*, sunshine: list[object] | None = None) -> dict[str, Any]:
    points = [
        {"lat": 45.0, "lng": 5.0},
        {"lat": 45.1, "lng": 5.0},
        {"lat": 45.0, "lng": 5.1},
    ]
    summit = {"elevation": 1000, "hourly": _hourly(cloud_cover_low=[10.0])}
    no_altitude = {"elevation": None, "hourly": _hourly()}
    valley = {"elevation": 100, "hourly": _hourly(cloud_cover_low=[80.0])}
    if sunshine is not None:
        summit["hourly"]["sunshine_duration"] = sunshine
        valley["hourly"]["sunshine_duration"] = sunshine
    return {"points": points, "response": [summit, no_altitude, valley]}


def _row(
    *,
    verdict: str | None,
    model: str = "best_match",
    summit_cloud: float | None = 10.0,
    valley_cloud: float | None = 80.0,
) -> ReplayRow:
    return ReplayRow(
        peak="Sommet",
        lat=45.0,
        lng=5.0,
        altitude=1000,
        model=model,
        variant=model,
        date="2026-12-01",
        hour=12,
        v0_score=None,
        v0_verdict=None,
        v0_cloud_base=None,
        v1_score=90 if verdict is not None else None,
        v1_verdict=verdict,
        v1_layer_top=None,
        v1_summit_emerges=True,
        v1_ground_fog=False,
        v1_valley_inversion_c=2.0,
        ref_alert=True,
        valley_cloud_cover_low=valley_cloud,
        summit_cloud_cover_low=summit_cloud,
        unavailable_field=None if verdict is not None else "time",
        v1_gate="OK" if verdict == "high" else "profil",
        horizon_days=1,
    )


def test_ensoleillement_retrouve_la_vallee_par_coordonnees() -> None:
    sunshine = sunshine_by_hour(_fixture(_document(sunshine=[2000])))

    assert sunshine[("2026-12-01", 12, None)] == (2000.0, 2000.0)


def test_ensoleillement_absent_ou_nul_devient_none() -> None:
    absent = sunshine_by_hour(_fixture(_document()))
    nul = sunshine_by_hour(_fixture(_document(sunshine=[None])))

    assert absent[("2026-12-01", 12, None)] == (None, None)
    assert nul[("2026-12-01", 12, None)] == (None, None)


def test_combine_rattrape_une_alerte() -> None:
    primary = [_row(verdict="low")]
    second = [_row(verdict="high", model="meteoswiss_icon_ch2")]
    sunshine = {(45.0, 5.0, "2026-12-01", 12, 1): (2000.0, 100.0)}

    rows, fallback = combine(primary, second, sunshine, "ensoleillement")

    assert rows[0].v1_verdict == "high"
    assert rows[0].v1_gate == "OK"
    assert rows[0].variant == "consensus-ensoleillement"
    assert rows[0].model == "best_match+meteoswiss_icon_ch2"
    assert fallback == 0


def test_combine_utilise_une_ligne_surface_sans_verdict_v1() -> None:
    primary = [_row(verdict="low")]
    second = [_row(verdict=None, model="meteoswiss_icon_ch2")]
    sunshine = {(45.0, 5.0, "2026-12-01", 12, 1): (2000.0, 100.0)}

    rows, fallback = combine(primary, second, sunshine, "ensoleillement")

    assert rows[0].v1_verdict == "high"
    assert fallback == 0


def test_surface_replay_ne_depend_pas_des_niveaux_de_pression() -> None:
    fixture = _fixture(_document(sunshine=[2000]))
    rows = surface_rows_all([fixture], [12])

    assert len(rows) == 1
    assert rows[0].v1_verdict is None
    assert rows[0].summit_cloud_cover_low is not None
    assert rows[0].valley_cloud_cover_low is not None


def test_surface_replay_applique_la_regle_multi_mailles_a_la_vallee() -> None:
    document = {
        "points": [
            {"lat": 45.0, "lng": 5.0},
            {"lat": 45.1, "lng": 5.0},
            {"lat": 45.0, "lng": 5.1},
            {"lat": 45.1, "lng": 5.1},
        ],
        "response": [
            {"elevation": 1000, "hourly": _hourly(cloud_cover_low=[10.0])},
            {"elevation": 100, "hourly": _hourly(cloud_cover_low=[0.0])},
            {"elevation": 200, "hourly": _hourly(cloud_cover_low=[80.0])},
            {"elevation": 300, "hourly": _hourly(cloud_cover_low=[100.0])},
        ],
    }

    rows = surface_rows_all([_fixture(document)], [12])

    assert rows[0].valley_cloud_cover_low == 80.0


def test_combine_se_replie_si_la_seconde_ligne_manque() -> None:
    rows, fallback = combine([_row(verdict="low")], [], {}, "principal")

    assert rows[0].v1_verdict == "low"
    assert rows[0].v1_gate == "profil"
    assert fallback == 1


def test_combine_reconnait_une_retenue_et_une_ligne_indisponible() -> None:
    retained = _row(verdict="high", summit_cloud=10.0)
    contradicting = _row(verdict="low", model="meteoswiss_icon_ch2", summit_cloud=40.0)
    unavailable = replace(_row(verdict=None), hour=13)
    second_unavailable = replace(
        unavailable, model="meteoswiss_icon_ch2", variant="meteoswiss_icon_ch2"
    )
    sunshine = {(45.0, 5.0, "2026-12-01", 12, 1): (2000.0, 100.0)}

    rows, fallback = combine(
        [retained, unavailable],
        [contradicting, second_unavailable],
        sunshine,
        "ensoleillement_veto",
    )

    assert rows[0].v1_verdict == "medium"
    assert rows[0].v1_gate == "consensus_retenue"
    assert rows[1].v1_verdict is None
    assert fallback == 1
