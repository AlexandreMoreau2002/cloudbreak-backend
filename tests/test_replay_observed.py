"""Méthode « J0 observé » du banc (story 12.5) : observation antérieure, veille, combinaison."""

import sys
import gzip
import json
from pathlib import Path
from itertools import product
from datetime import UTC, datetime, timedelta

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import replay_score  # noqa: E402
from replay import observed  # noqa: E402
from replay.engine import ReplayRow  # noqa: E402
from replay.basins import load_basins  # noqa: E402
from replay.truth_metrics import Judged  # noqa: E402
from app.domain import observation as domain  # noqa: E402
from replay.truth_sources import MetarReport, StationHour  # noqa: E402
from replay.truth import DOUBT, NO_SEA, SEA, Thresholds, TruthSlot, classify  # noqa: E402

SUMMIT = 1901
DAY = "2026-12-07"
SLOT = datetime(2026, 12, 7, 11, tzinfo=UTC)  # 12 h à Paris
BEST = Path(__file__).parent / "fixtures" / "replay"
BEST = BEST / "capture_moucherotte_best_match_2026-11-23_2026-12-06.json"


def metar(when: datetime, *layers: tuple[str, float | None], raw: str = "AUTO") -> MetarReport:
    return MetarReport(when - timedelta(minutes=10), 386.0, tuple(layers), raw)


def station(when: datetime, humidity: float | None) -> StationHour:
    return StationHour(when, humidity, 0.0, 1730.0)


def row(
    verdict: str | None = "low", score: int | None = 30, horizon: int | None = None
) -> ReplayRow:
    return ReplayRow(
        peak="Moucherotte",
        lat=45.0,
        lng=5.6,
        altitude=SUMMIT,
        model="best_match",
        variant="best_match",
        date=DAY,
        hour=12,
        v0_score=0,
        v0_verdict="none",
        v0_cloud_base=None,
        v1_score=score,
        v1_verdict=verdict,
        v1_layer_top=None,
        v1_summit_emerges=None,
        v1_ground_fog=None,
        v1_valley_inversion_c=None,
        ref_alert=False,
        valley_cloud_cover_low=None,
        summit_cloud_cover_low=None,
        unavailable_field=None,
        horizon_days=horizon,
    )


def judged(label: str, item_row: ReplayRow | None, day: str = DAY) -> Judged:
    return Judged(TruthSlot("grenoble", day, 12, label, "auto", "test"), item_row, "reglage")


def seen(at_2h: str, at_3h: str = DOUBT, yesterday: str = DOUBT) -> observed.Observed:
    return observed.Observed({2: at_2h, 3: at_3h}, yesterday)


# ── Observation antérieure : jamais l'heure jugée ─────────────────────────────


def test_to_observation_sans_metar_ciel_clair_et_station_absente() -> None:
    assert observed.to_observation(None, None, SLOT) is None
    clear = observed.to_observation(metar(SLOT, raw="LFLS CAVOK"), None, SLOT)
    assert clear is not None and clear.sky_clear and clear.layers == ()
    assert clear.station_altitude_m is None and clear.station_humidity is None
    layered = observed.to_observation(metar(SLOT, ("BKN", 900.0)), station(SLOT, 50), SLOT)
    assert layered is not None and layered.layers == (domain.ObservedLayer("BKN", 900.0),)
    assert layered.station_humidity == 50 and layered.observed_at == SLOT


def test_l_observation_lue_est_celle_de_deux_heures_avant() -> None:
    """La vérité à 12 h (pas de mer) ne fuit pas : seule l'observation de 10 h est lue."""
    before = SLOT - timedelta(hours=2)
    reports = [metar(before, ("BKN", 900.0)), metar(SLOT, ("BKN", 2500.0))]
    stations = {before: station(before, 50), SLOT: station(SLOT, 99)}
    thresholds = Thresholds()
    assert classify(reports[1], stations[SLOT], SUMMIT, thresholds)[0] == NO_SEA
    label = observed.observed_label(reports, stations, SUMMIT, thresholds, DAY, 12, 2)
    assert label == SEA
    # METAR trop vieux pour 3 h avant : douteux
    assert observed.observed_label(reports, stations, SUMMIT, thresholds, DAY, 12, 3) == DOUBT


def test_observe_basin_refuse_un_delai_sous_deux_heures() -> None:
    with pytest.raises(ValueError, match="recopiée"):
        observed.observe_basin("grenoble", SUMMIT, [DAY], [12], [], [], Thresholds(), [1, 2])


def test_observe_basin_delais_et_veille() -> None:
    yesterday = SLOT - timedelta(days=1)
    lag2, lag3 = SLOT - timedelta(hours=2), SLOT - timedelta(hours=3)
    reports = [
        metar(yesterday, ("BKN", 900.0)),
        metar(lag3, ("OVC", 900.0)),
        metar(lag2, raw="LFLS CAVOK"),
    ]
    hours = [station(yesterday, 40), station(lag3, 99), station(lag2, 60)]
    result = observed.observe_basin(
        "grenoble", SUMMIT, [DAY], [12], reports, hours, Thresholds(), [2, 3]
    )
    assert result[("grenoble", DAY, 12)] == observed.Observed({2: NO_SEA, 3: NO_SEA}, SEA)


# ── Méthodes ──────────────────────────────────────────────────────────────────


def test_noms_des_methodes() -> None:
    names = [name for name, _ in observed.methods([2])]
    assert names == ["v1", "obs_2h", "v1|obs_2h", "v1-veto_2h", "veille", "v1|veille"]


@pytest.mark.parametrize(
    ("verdict", "obs", "yesterday", "expected"),
    [
        # v1, obs, v1|obs, veto, veille, v1|veille
        ("high", DOUBT, DOUBT, [True, False, True, True, False, True]),
        ("high", NO_SEA, DOUBT, [True, False, True, False, False, True]),
        ("low", SEA, DOUBT, [False, True, True, True, False, False]),
        ("medium", NO_SEA, SEA, [False, False, False, False, True, True]),
        ("none", DOUBT, NO_SEA, [False, False, False, False, False, False]),
    ],
)
def test_annonces_des_methodes(verdict: str, obs: str, yesterday: str, expected: list) -> None:
    item_row = row(verdict, 80 if verdict == "high" else 30)
    table = observed.methods([2])
    got = [predictor(item_row, seen(obs, yesterday=yesterday), "high") for _, predictor in table]
    assert got == expected


def test_veto_sans_score_et_indisponible() -> None:
    veto = dict(observed.methods([2]))["v1-veto_2h"]
    assert veto(row("high", None), seen(SEA), "high") is None
    item = judged(SEA, row(None, None))
    assert observed.predict(item, {}, veto) is None
    assert observed.predict(judged(SEA, None), {}, veto) is None


def test_is_j0() -> None:
    assert observed.is_j0(judged(SEA, None))
    assert observed.is_j0(judged(SEA, row(horizon=None)))
    assert observed.is_j0(judged(SEA, row(horizon=0)))
    assert not observed.is_j0(judged(SEA, row(horizon=1)))


def items_and_observed() -> tuple[list[Judged], dict]:
    days = [f"2026-12-0{n}" for n in range(1, 8)]
    items = [
        judged(SEA, row("high", 80), days[0]),  # V1 juste, confirmée
        judged(SEA, row("low", 30), days[1]),  # gagnée par l'observation
        judged(NO_SEA, row("high", 80), days[2]),  # fausse alerte retirée par le veto
        judged(NO_SEA, row("low", 30), days[3]),  # fausse alerte ajoutée par l'observation
        judged(SEA, row("high", 80), days[4]),  # perdue par le veto
        judged(DOUBT, row("high", 80), days[5]),  # douteux
        judged(SEA, None, days[6]),  # indisponible
        judged(SEA, row("high", 80, horizon=1), days[0]),  # J+1 : hors rapport
    ]
    states = [SEA, SEA, NO_SEA, SEA, NO_SEA, SEA, SEA]
    obs = {("grenoble", day, 12): seen(state, yesterday=SEA) for day, state in zip(days, states)}
    return items, obs


def test_compute_et_changements() -> None:
    items, obs = items_and_observed()
    table = dict(observed.methods([2]))
    j0 = [item for item in items if observed.is_j0(item)]
    v1 = observed.compute(j0, obs, "v1", table["v1"])
    assert (v1.sea, v1.detected, v1.alerts, v1.correct_alerts) == (3, 2, 3, 2)
    assert (v1.doubtful, v1.unavailable, v1.no_sea) == (1, 1, 2)
    veto = observed.compute(j0, obs, "v1-veto_2h", table["v1-veto_2h"])
    assert (veto.detected, veto.alerts, veto.correct_alerts) == (2, 3, 2)
    found = observed.changes(j0, obs, table["v1-veto_2h"])
    assert [len(found[k]) for k in found] == [1, 1, 1, 1]
    assert observed.changes([judged(SEA, row(None, None))], obs, table["v1"])["mers_gagnees"] == []


def test_rapport_texte_et_json() -> None:
    items, obs = items_and_observed()
    text, data = observed.observed_report(items, obs, [2, 3])
    assert "J0 observé" in text and "Par heure du créneau" in text
    assert "v1-veto_2h : mers_gagnees (1)" in text
    assert "J+1" not in text
    assert data["lags_hours"] == [2, 3]
    assert set(data["by_horizon"]) == {"historique", "sans_prevision"}
    assert data["by_hour"]["12 h historique"]["obs_3h"]["alerts"] == 0
    assert data["changes"]["v1|obs_2h"]["mers_gagnees"][0]["date"] == "2026-12-02"


# ── Alignement : la règle de production est celle de la vérité du banc ────────


def test_seuils_du_domaine_egaux_a_ceux_du_banc() -> None:
    thresholds, _ = load_basins()
    assert thresholds.dry_rh == domain.DRY_RH
    assert thresholds.cloud_rh == domain.CLOUD_RH
    assert thresholds.margin_m == domain.SUMMIT_MARGIN_M
    assert thresholds.station_margin_m == domain.STATION_MARGIN_M


def test_le_domaine_classe_comme_la_verite_du_banc() -> None:
    thresholds, _ = load_basins()
    covers = ["FEW", "SCT", "BKN", "OVC", "VV", "///"]
    bases: list[float | None] = [None, 600.0, 1630.0, 1680.0, 1801.0, 1950.0]
    humidities: list[float | None] = [None, 40.0, 85.0, 86.0, 96.0, 97.0]
    raws = ["AUTO", "AUTO CAVOK"]
    skies = [()] + [((cover, base),) for cover, base in product(covers, bases)]
    skies += [(("SCT", 600.0), ("BKN", 1700.0)), (("FEW", 500.0), ("OVC", 1200.0))]
    checked = 0
    for layers, humidity, raw in product(skies, humidities, raws):
        report = metar(SLOT, *layers, raw=raw)
        hour = station(SLOT, humidity)
        expected = classify(report, hour, SUMMIT, thresholds)[0]
        domain_obs = observed.to_observation(report, hour, SLOT)
        assert domain_obs is not None
        got = observed.FROM_DOMAIN[domain.observed_state(domain_obs, SUMMIT)]
        assert got == expected, (layers, humidity, raw)
        checked += 1
    assert checked == 39 * 6 * 2  # ciels × humidités × CAVOK ou non


# ── Ligne de commande ─────────────────────────────────────────────────────────


def obs_setup(tmp_path: Path) -> list[str]:
    """Moucherotte, 5 et 6 décembre : mer à 9 h UTC (10 h locale), ciel clair à 12 h."""
    config = tmp_path / "basins.json"
    station_raw = {"source": "meteofrance", "id": "38567002", "name": "X", "department": "38"}
    basin = {"id": "grenoble", "name": "G", "peak": "moucherotte", "metar": "LFLS"}
    config.write_text(json.dumps({"version": 1, "basins": [{**basin, "station": station_raw}]}))
    truth_dir = tmp_path / "truth"
    (truth_dir / "metar").mkdir(parents=True)
    head = "station,valid,lon,lat,elevation,metar,skyc1,skyl1,skyc2,skyl2,skyc3,skyl3,skyc4,skyl4\n"
    lines = [
        f"LFLS,2026-12-0{d} {h}:50,5.3,45.3,386.00,LFLS AUTO BKN020,BKN,2000.00,M,M,M,M,M,M\n"
        for d in (5, 6)
        for h in ("08", "10")
    ]
    (truth_dir / "metar" / "LFLS_2026-12.csv").write_text(head + "".join(lines))
    (truth_dir / "meteofrance").mkdir()
    with gzip.open(truth_dir / "meteofrance" / "H_38_latest-2025-2026.csv.gz", "wt") as out:
        out.write("NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJHH;T;TD;U\n")
        for day in ("05", "06"):
            for hour in ("09", "11"):
                out.write(f"38567002;X;45;5;1730;202612{day}{hour};1;-9;50\n")
    webcam = tmp_path / "cas.csv"
    webcam.write_text("bassin,sommet,date,heure,etiquette,source,reference,auteur,revu_alex,note\n")
    return ["--basins", str(config), "--truth-dir", str(truth_dir), "--webcam", str(webcam)]


def test_cli_truth_obs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["truth-obs", *obs_setup(tmp_path), "--fixtures", str(BEST), "--hours", "12"]
    args += ["--start", "2026-12-05", "--end", "2026-12-06", "--lags", "2", "3"]
    assert replay_score.main(args) == 0
    out = capsys.readouterr().out
    assert "observation lue 2 h, 3 h avant le créneau" in out and "v1-veto_3h" in out
    assert replay_score.main([*args, "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["by_horizon"]["historique"]["obs_2h"]["sea"] == 2
    assert data["by_horizon"]["historique"]["obs_2h"]["detected"] == 2


def test_cli_truth_obs_refuse_le_jeu_de_test_et_les_delais_courts(tmp_path: Path) -> None:
    common = ["truth-obs", *obs_setup(tmp_path), "--fixtures", str(BEST)]
    with pytest.raises(SystemExit, match="jeu de test"):
        replay_score.main([*common, "--datasets", "test"])
    with pytest.raises(SystemExit, match="recopiée"):
        replay_score.main([*common, "--start", "2026-12-05", "--end", "2026-12-06", "--lags", "1"])
    with pytest.raises(SystemExit, match="aucun jour"):
        replay_score.main([*common, "--start", "2030-01-01"])


def test_cli_truth_obs_refuse_les_modeles_melanges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def mixed(*_: object) -> None:
        raise ValueError("évaluer un modèle à la fois")

    monkeypatch.setattr(replay_score, "join", mixed)
    args = ["truth-obs", *obs_setup(tmp_path), "--fixtures", str(BEST)]
    with pytest.raises(SystemExit, match="un modèle à la fois"):
        replay_score.main([*args, "--start", "2026-12-05", "--end", "2026-12-06"])
