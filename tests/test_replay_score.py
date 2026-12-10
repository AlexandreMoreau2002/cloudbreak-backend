"""Banc de recette (story 11.5) : fonctions pures et rejeu des relevés, sans réseau."""

import json
import sys
from pathlib import Path
from dataclasses import replace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import replay_score  # noqa: E402
from replay import cases as cases_mod  # noqa: E402
from replay import metrics, models, report  # noqa: E402
from replay.engine import (  # noqa: E402
    FixtureClient,
    dedupe_rows,
    expand_fixture_paths,
    find_peak,
    load_fixture,
    missing_pressure_levels,
    missing_variables,
    replay_fixture,
    replay_hour,
    row_key,
    same_peak,
    without_pressure_levels,
)
from replay.reference import reference_alert  # noqa: E402
from app.domain.valley_profile import select_valley  # noqa: E402
from app.domain.weather_types import WeatherData  # noqa: E402
from app.services.weather_providers.open_meteo import OpenMeteoProvider  # noqa: E402
from replay.v0 import (  # noqa: E402
    V0Level,
    V0Weather,
    calculate_v0_score,
    estimate_cloud_base,
    v0_weather_from_hourly,
)

FIXTURES = Path(__file__).parent / "fixtures"
REPLAY = FIXTURES / "replay"
BEST = REPLAY / "capture_moucherotte_best_match_2026-11-23_2026-12-06.json"
METEOFRANCE = REPLAY / "capture_moucherotte_meteofrance_seamless_2026-11-23_2026-12-06.json"
SINGLE_DAY = FIXTURES / "open_meteo_2026-12-06_moucherotte.json"


# ── V0 figée ──────────────────────────────────────────────────────────────────


def test_v0_reproduit_la_table_d_or() -> None:
    golden = json.loads((FIXTURES / "score_v0_golden.json").read_text())
    for row in golden["cases"]:
        weather = V0Weather(
            cloud_base=5000 if row["cloud_base"] is None else row["cloud_base"],
            humidity=row["humidity"],
            wind_speed=row["wind_speed"],
            temperature_850hpa=row["temperature_850hpa"],
            temperature_925hpa=row["temperature_925hpa"],
            pressure=row["pressure"],
            cloud_cover_low=row["cloud_cover_low"],
        )
        result = calculate_v0_score(weather, golden["peak_altitude"])
        assert (result.score, result.verdict) == (row["score"], row["verdict"]), row


def test_v0_sans_niveau_sature_donne_la_sentinelle() -> None:
    assert estimate_cloud_base([V0Level(800, 50.0, 8.0)]) == 5000
    assert estimate_cloud_base([V0Level(900, 95.0, 1.0), V0Level(700, 95.0, 1.0)]) == 700


def test_v0_extraction_repli_et_valeur_invalide() -> None:
    weather = v0_weather_from_hourly({}, 0)
    assert (weather.humidity, weather.wind_speed, weather.pressure) == (70.0, 15.0, 1013.0)
    with pytest.raises(ValueError):
        v0_weather_from_hourly({"wind_speed_10m": [None]}, 0)
    # index hors tableau : repli, comme la V0
    assert v0_weather_from_hourly({"wind_speed_10m": [3.0]}, 5).wind_speed == 15.0


# ── Repère ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("valley", "summit", "expected"),
    [(55.0, 29.9, True), (54.9, 0.0, False), (100.0, 30.0, False), (80.0, 0.0, True)],
)
def test_reference_alert(valley: float, summit: float, expected: bool) -> None:
    assert reference_alert(valley, summit) is expected


# ── Cas ───────────────────────────────────────────────────────────────────────


def raw_case(**changes: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "id": "c1",
        "summit": {"name": "Moucherotte", "lat": 45.147603, "lng": 5.639453, "altitude": 1901},
        "date": "2026-12-06",
        "hour": 12,
        "basin": "Grenoble",
        "horizon_days": 1,
        "source": {"type": "webcam", "reference": "url"},
        "label": "sea_visible_from_summit",
    }
    raw.update(changes)
    return raw


def test_parse_case_valide_et_gabarit() -> None:
    case = cases_mod.parse_case(raw_case())
    assert case.complete and case.labeled and case.horizon_days == 1
    template = cases_mod.parse_case(raw_case(date=None, hour=None, label="", basin=None))
    assert not template.complete and not template.labeled
    assert template.basin == "non renseigné"


@pytest.mark.parametrize(
    "changes",
    [
        {"id": " "},
        {"summit": None},
        {"summit": {"name": "x"}},
        {"date": 5},
        {"date": "demain"},
        {"hour": 24},
        {"hour": True},
        {"source": "webcam"},
        {"source": {"type": "radar"}},
        {"label": "maybe"},
        {"horizon_days": "1"},
    ],
)
def test_parse_case_refuse_les_defauts(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        cases_mod.parse_case(raw_case(**changes))


def test_load_cases_version_et_doublons(tmp_path: Path) -> None:
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"version": 2, "cases": []}))
    with pytest.raises(ValueError, match="version"):
        cases_mod.load_cases(path)
    path.write_text(json.dumps({"version": 1, "cases": [raw_case(), raw_case()]}))
    with pytest.raises(ValueError, match="double"):
        cases_mod.load_cases(path)
    path.write_text(json.dumps({"version": 1, "cases": [raw_case()]}))
    assert len(cases_mod.load_cases(path)) == 1


def test_gabarit_livre_est_valide_et_sans_etiquette() -> None:
    cases = cases_mod.load_cases(SCRIPTS / "replay" / "cases.json")
    assert {case.name for case in cases} >= {"Moucherotte", "Chamechaude", "Le Reculet"}
    assert len(cases) == 9
    assert all(case.label is None for case in cases)


# ── Relevés et rejeu ──────────────────────────────────────────────────────────


def test_load_fixture_ancien_format_et_capture() -> None:
    old = load_fixture(SINGLE_DAY)
    assert (old.name, old.altitude, old.model, old.dates) == (
        "Moucherotte",
        1901,
        "best_match",
        ["2026-12-06"],
    )
    capture = load_fixture(METEOFRANCE)
    assert capture.model == "meteofrance_seamless" and len(capture.dates) == 14


def test_load_fixture_sommet_inconnu(tmp_path: Path) -> None:
    document = json.loads(SINGLE_DAY.read_text())
    document["points"][0] = {"lat": 10.0, "lng": 10.0}
    path = tmp_path / "x.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="sommet inconnu"):
        load_fixture(path)


def test_find_peak_et_same_peak() -> None:
    peaks = [{"slug": "a", "lat": 1.0, "lng": 2.0}]
    assert find_peak(peaks, slug="a") == peaks[0]
    assert find_peak(peaks, slug="b") is None
    assert find_peak(peaks, lat=1.0001, lng=2.0) == peaks[0]
    assert not same_peak(1.0, 2.0, 1.1, 2.0)


def test_expand_fixture_paths(tmp_path: Path) -> None:
    (tmp_path / "open_meteo_a.json").write_text("{}")
    (tmp_path / "capture_b.json").write_text("{}")
    (tmp_path / "autre.json").write_text("{}")
    explicit = tmp_path / "autre.json"
    names = [p.name for p in expand_fixture_paths([tmp_path, explicit])]
    assert names == ["open_meteo_a.json", "capture_b.json", "autre.json"]


def test_missing_variables_meteofrance() -> None:
    assert missing_variables(load_fixture(BEST)) == []
    assert missing_pressure_levels(load_fixture(METEOFRANCE)) == [975]


@pytest.mark.asyncio
async def test_rejeu_du_6_decembre_v0_none_v1_high() -> None:
    fixture = load_fixture(SINGLE_DAY)
    row = await replay_hour(fixture, "2026-12-06", 12, "best_match")
    assert (row.v0_verdict, row.v1_verdict, row.v1_score) == ("none", "high", 95)
    assert row.ref_alert is True and row.v1_summit_emerges is True


@pytest.mark.asyncio
async def test_rejeu_heure_absente_donne_v0_vide_et_v1_indisponible() -> None:
    fixture = load_fixture(SINGLE_DAY)
    row = await replay_hour(fixture, "2026-12-07", 12, "best_match")
    assert row.v0_verdict is None and row.v1_verdict is None
    assert row.unavailable_field == "time" and row.ref_alert is None


@pytest.mark.asyncio
async def test_rejeu_v0_valeur_nulle_est_indisponible() -> None:
    fixture = load_fixture(SINGLE_DAY)
    fixture.document["response"][0]["hourly"]["wind_speed_10m"][12] = None
    row = await replay_hour(fixture, "2026-12-06", 12, "best_match")
    assert row.v0_verdict is None and row.unavailable_field == "wind_speed_10m"


@pytest.mark.asyncio
async def test_repere_reste_sur_la_maille_la_plus_basse() -> None:
    fixture = load_fixture(SINGLE_DAY)
    row = await replay_hour(fixture, "2026-12-06", 12, "best_match")
    provider = OpenMeteoProvider(client=FixtureClient(fixture.document))
    area = await provider.get_forecast_area(fixture.lat, fixture.lng, "2026-12-06", 12)
    index = select_valley(area.points)
    summit = area.weather[0]
    valley = area.weather[index]
    assert isinstance(summit, WeatherData)
    assert isinstance(valley, WeatherData)
    assert row.ref_alert == reference_alert(valley.cloud_cover_low, summit.cloud_cover_low)


@pytest.mark.asyncio
async def test_meteofrance_strict_indisponible_et_tolerant_disponible() -> None:
    fixture = load_fixture(METEOFRANCE)
    strict = await replay_fixture(fixture, (12,))
    assert len(strict) == 14
    assert {r.unavailable_field for r in strict} == {"geopotential_height_975hPa"}
    tolerant = await replay_fixture(fixture, (12,), skip_levels=[975])
    assert all(r.v1_verdict is not None for r in tolerant)
    assert tolerant[0].variant == "meteofrance_seamless-sans-975hPa"


def test_without_pressure_levels_restaure_la_liste() -> None:
    from app.services.weather_providers import open_meteo

    before = list(open_meteo.PRESSURE_LEVELS)
    with without_pressure_levels([975]):
        assert 975 not in open_meteo.PRESSURE_LEVELS
    assert open_meteo.PRESSURE_LEVELS == before


# ── Métriques ─────────────────────────────────────────────────────────────────


@pytest.fixture
async def rows_6_12() -> list:
    return await replay_fixture(load_fixture(BEST), (12,))


def resolved_for(rows: list, labels: dict[str, str | None]) -> list[metrics.ResolvedCase]:
    items = []
    for index, (date, label) in enumerate(labels.items()):
        case = cases_mod.parse_case(
            raw_case(id=f"c{index}", date=date, hour=12, label=label, basin="B", horizon_days=None)
        )
        items.append(metrics.ResolvedCase(case=case, row=next(r for r in rows if r.date == date)))
    return items


@pytest.mark.asyncio
async def test_metriques_mers_ratees_et_fausses_alertes(rows_6_12: list) -> None:
    resolved = resolved_for(
        rows_6_12,
        {
            "2026-12-06": "sea_visible_from_summit",  # V1 alerte, V0 rate
            "2026-11-29": "clear",  # personne n'alerte
            "2026-11-26": "summit_in_cloud",  # personne n'alerte
            "2026-12-05": "uncertain",
            "2026-12-04": None,  # non étiqueté : ignoré
        },
    )
    v1 = metrics.compute_metrics(resolved, "v1")
    assert (v1.sea_cases, v1.hits, v1.missed, v1.false_alerts) == (1, 1, 0, 0)
    assert (v1.negative_cases, v1.correct_rejections, v1.uncertain) == (2, 2, 1)
    assert v1.missed_rate == 0.0 and v1.false_alert_rate == 0.0
    v0 = metrics.compute_metrics(resolved, "v0")
    assert v0.missed == 1 and v0.missed_rate == 1.0
    assert metrics.compute_metrics([], "v1").missed_rate is None
    assert metrics.compute_metrics([], "v1").false_alert_rate is None


@pytest.mark.asyncio
async def test_metriques_fausse_alerte_indisponible_et_seuil(rows_6_12: list) -> None:
    resolved = resolved_for(
        rows_6_12,
        {"2026-12-06": "summit_in_cloud", "2026-11-28": "uncertain"},
    )
    assert metrics.compute_metrics(resolved, "v1").false_alerts == 1
    assert metrics.compute_metrics(resolved, "v1").alerts_on_uncertain == 0
    medium = metrics.compute_metrics(resolved, "v1", alert_min="medium")
    assert medium.false_alerts == 1
    resolved[0].row.__dict__  # dataclass gelée : on fabrique une ligne indisponible
    unavailable = await replay_hour(load_fixture(SINGLE_DAY), "2026-12-07", 12, "best_match")
    item = metrics.ResolvedCase(case=resolved[0].case, row=unavailable)
    assert metrics.compute_metrics([item], "v1").unavailable == 1
    assert metrics.alert_of(unavailable, "v1") is None
    assert metrics.alert_of(unavailable, "reference") is None


@pytest.mark.asyncio
async def test_resolve_cases_et_groupes(rows_6_12: list) -> None:
    cases = [
        cases_mod.parse_case(raw_case(id="a", basin="Nord", horizon_days=0)),
        cases_mod.parse_case(raw_case(id="b", date="2026-12-01", basin="Sud", label="clear")),
        cases_mod.parse_case(raw_case(id="c", date=None, hour=None)),
        cases_mod.parse_case(raw_case(id="d", basin="Nord", label=None)),
    ]
    resolved = metrics.resolve_cases(cases, rows_6_12, model="best_match")
    assert [r.case.id for r in resolved] == ["a", "b", "d"]  # le gabarit incomplet est ignoré
    assert resolved[0].row is not None and resolved[1].row is not None
    assert metrics.resolve_cases(cases, rows_6_12, model="autre")[0].row is None

    labeled = [r for r in resolved if r.case.labeled]
    counts = metrics.group_counts(labeled, metrics.basin_of)
    assert counts["Nord"]["total"] == 1 and counts["Sud"]["clear"] == 1
    assert set(metrics.group_counts(labeled, metrics.horizon_of)) == {"J+0", "J+1"}
    by_group = metrics.metrics_by_group(labeled, "v1", metrics.basin_of)
    assert by_group["Nord"].hits == 1


# ── Rendu ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rendus_table_json_csv(rows_6_12: list) -> None:
    table = report.rows_table(rows_6_12)
    assert "Moucherotte" in table and "alerte" in table and "haut couche" in table
    assert "inconnu" in table  # couche ouverte vers le haut
    assert json.loads(report.rows_json(rows_6_12))[0]["peak"] == "Moucherotte"
    assert report.rows_csv(rows_6_12).splitlines()[0].startswith("peak,lat")
    summary = report.alert_summary(rows_6_12)
    assert "v1 / reference" in summary and "alertes (>= high)" in summary


@pytest.mark.asyncio
async def test_rendu_indisponible() -> None:
    row = await replay_hour(load_fixture(SINGLE_DAY), "2026-12-07", 12, "best_match")
    assert "indisponible (time)" in report.rows_table([row])


@pytest.mark.asyncio
async def test_rapport_de_metriques(rows_6_12: list) -> None:
    resolved = resolved_for(rows_6_12, {"2026-12-06": "sea_visible_from_summit"})
    text, structured = report.metrics_report(resolved)
    assert (
        "1 étiqueté" in text and "Effectifs par bassin" in text and "Effectifs par horizon" in text
    )
    assert structured["labeled"] == 1 and structured["without_fixture"] == []
    missing = [metrics.ResolvedCase(case=resolved[0].case, row=None)]
    assert report.metrics_report(missing)[1]["without_fixture"] == ["c0"]


# ── Comparaison de modèles ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_comparaison_best_match_contre_meteofrance() -> None:
    best, other = load_fixture(BEST), load_fixture(METEOFRANCE)
    assert models.pair_fixtures([best, other, load_fixture(SINGLE_DAY)]) == [(best, other)]
    _, _, summaries = await models.compare_pair(best, other, (6, 12), "high", [975])
    base, strict, tolerant = summaries
    assert base.hours == 28 and base.available == 28 and base.mean_abs_score_gap == 0.0
    assert strict.available == 0 and strict.compared == 0 and strict.mean_abs_score_gap is None
    assert strict.unavailable_fields == {"geopotential_height_975hPa": 28}
    assert tolerant.compared == 28
    assert "meteofrance_seamless-sans-975hPa" in models.comparison_table(summaries, "high")
    _, _, no_levels = await models.compare_pair(best, other, (12,), "high", [])
    assert len(no_levels) == 2


# ── Ligne de commande ─────────────────────────────────────────────────────────


def test_cli_rows_formats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["rows", "--fixtures", str(SINGLE_DAY), "--hours", "12"]
    assert replay_score.main(args) == 0
    assert "V1" in capsys.readouterr().out
    out = tmp_path / "rows.json"
    assert replay_score.main([*args, "--format", "json", "--output", str(out)]) == 0
    assert json.loads(out.read_text())[0]["v1_verdict"] == "high"
    assert replay_score.main([*args, "--format", "csv"]) == 0
    assert "v1_verdict" in capsys.readouterr().out


def test_cli_cases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"version": 1, "cases": [raw_case()]}))
    args = ["cases", "--cases", str(cases), "--fixtures", str(SINGLE_DAY)]
    assert replay_score.main(args) == 0
    assert "mers ratées" in capsys.readouterr().out
    assert replay_score.main([*args, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["labeled"] == 1


def test_cli_models_et_erreurs(capsys: pytest.CaptureFixture[str]) -> None:
    assert replay_score.main(["models", "--fixtures", str(REPLAY), "--hours", "12"]) == 0
    assert "niveaux de pression absents" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        replay_score.main(["models", "--fixtures", str(SINGLE_DAY)])
    with pytest.raises(SystemExit):
        replay_score.main(["rows", "--fixtures", str(SINGLE_DAY), "--model", "autre"])


# ── Revue PR 68 : doublons, heures des cas, formats ───────────────────────────


@pytest.mark.asyncio
async def test_dedupe_rows_garde_la_premiere_ligne_par_heure() -> None:
    rows = await replay_fixture(load_fixture(SINGLE_DAY), (9, 12))
    assert dedupe_rows([*rows, *rows]) == rows
    assert len({row_key(row) for row in rows}) == 2


@pytest.mark.asyncio
async def test_relevés_qui_se_recouvrent_ne_comptent_qu_une_fois() -> None:
    fixtures = replay_score.load_fixtures([SINGLE_DAY, REPLAY, REPLAY], "best_match")
    assert fixtures[0].path.name.startswith("capture_")  # la capture fait foi
    assert [f.path for f in fixtures].count(BEST.resolve()) == 1
    rows = await replay_score.replay_all(fixtures, [12])
    assert len(rows) == 14  # 14 jours, le 6 décembre n'est pas compté deux fois
    assert len({row_key(row) for row in rows}) == len(rows)


def test_cli_cases_rejoue_l_heure_d_un_cas_hors_hours(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"version": 1, "cases": [raw_case(hour=10)]}))
    args = ["cases", "--cases", str(cases), "--fixtures", str(BEST), "--format", "json"]
    assert replay_score.main([*args, "--hours", "12"]) == 0
    report_data = json.loads(capsys.readouterr().out)
    assert report_data["labeled"] == 1 and report_data["without_fixture"] == []


def test_cli_models_json_et_formats_refusés(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["models", "--fixtures", str(REPLAY), "--hours", "12", "--format", "json"]
    assert replay_score.main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["model"] == "meteofrance_seamless" and data[0]["missing_levels"] == [975]
    assert [v["variant"] for v in data[0]["variants"]][0] == "best_match"
    for command in ("models", "cases"):
        with pytest.raises(SystemExit):
            replay_score.main([command, "--format", "csv"])


# ── Horizon et porte (story 12.0) ─────────────────────────────────────────────


async def test_prevision_horizon_et_porte(tmp_path: Path) -> None:
    document = json.loads(BEST.read_text())
    document["issued"] = "2026-12-05"
    document["request"] = {
        **document["request"],
        "start_date": "2026-12-05",
        "end_date": "2026-12-06",
    }
    path = tmp_path / "capture_moucherotte_best_match_issued-2026-12-05.json"
    path.write_text(json.dumps(document))
    fixture = load_fixture(path)
    assert fixture.issued == "2026-12-05"
    rows = await replay_fixture(fixture, [12])
    assert [row.horizon_days for row in rows] == [0, 1]
    for row in rows:
        if row.unavailable_field is None:
            assert row.v1_gate is not None
            assert (row.v1_gate == "OK") == (row.v1_verdict == "high")


async def test_releve_historique_sans_horizon() -> None:
    [row] = await replay_fixture(load_fixture(SINGLE_DAY), [12])
    assert row.horizon_days is None and row.v1_gate is not None


async def test_dedupe_garde_les_horizons_distincts() -> None:
    [row] = await replay_fixture(load_fixture(SINGLE_DAY), [12])
    rows = [row, replace(row, horizon_days=0), replace(row, horizon_days=1)]
    assert len(dedupe_rows([*rows, replace(row, horizon_days=1)])) == 3


# ── Vérité terrain (story 12.0) ───────────────────────────────────────────────

TRUTH_METAR = (
    "station,valid,lon,lat,elevation,metar,relh,"
    "skyc1,skyl1,skyc2,skyl2,skyc3,skyl3,skyc4,skyl4\n"
    "LFLS,2026-12-05 10:40,5.3,45.3,386.00,LFLS AUTO BKN020,100.00,BKN,2000.00,M,M,M,M,M,M\n"
    "LFLS,2026-12-06 10:40,5.3,45.3,386.00,LFLS AUTO CAVOK,60.00,M,M,M,M,M,M,M,M\n"
)


def truth_setup(tmp_path: Path) -> list[str]:
    """Un bassin (Moucherotte), deux jours d'observations et une étiquette webcam."""
    import gzip

    config = tmp_path / "basins.json"
    station = {"source": "meteofrance", "id": "38567002", "name": "X", "department": "38"}
    basin = {"id": "grenoble", "name": "G", "peak": "moucherotte", "metar": "LFLS"}
    config.write_text(json.dumps({"version": 1, "basins": [{**basin, "station": station}]}))
    truth_dir = tmp_path / "truth"
    (truth_dir / "metar").mkdir(parents=True)
    (truth_dir / "metar" / "LFLS_2026-12.csv").write_text(TRUTH_METAR)
    (truth_dir / "meteofrance").mkdir()
    with gzip.open(truth_dir / "meteofrance" / "H_38_latest-2025-2026.csv.gz", "wt") as out:
        out.write("NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJHH;T;TD;U\n")
        out.write("38567002;X;45;5;1730;2026120511;1;-9;50\n")
        out.write("38567002;X;45;5;1730;2026120611;1;-9;40\n")
    webcam = tmp_path / "cas.csv"
    webcam.write_text(
        "bassin,sommet,date,heure,etiquette,source,reference,auteur,revu_alex,note\n"
        "grenoble,moucherotte,2026-12-06,12,clear,webcam,https://x,claude,,\n"
    )
    return [
        "--basins",
        str(config),
        "--truth-dir",
        str(truth_dir),
        "--webcam",
        str(webcam),
    ]


def test_cli_truth(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    common = truth_setup(tmp_path)
    args = ["truth", *common, "--fixtures", str(BEST), "--hours", "12"]
    args += ["--start", "2026-12-05", "--end", "2026-12-06"]
    assert replay_score.main(args) == 0
    out = capsys.readouterr().out
    assert "Vérité terrain : 2 créneaux — mer sûre 1, pas de mer sûre 1" in out
    assert "Par horizon" in out
    assert replay_score.main([*args, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["slots"]["webcam"] == 1


def test_cli_truth_consensus_combine_les_releves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    common = truth_setup(tmp_path)
    args = [
        "truth",
        *common,
        "--fixtures",
        str(BEST),
        "--hours",
        "12",
        "--start",
        "2026-12-05",
        "--end",
        "2026-12-06",
        "--consensus",
        "principal",
        "--second-model",
        "best_match",
    ]
    assert replay_score.main(args) == 0
    assert "consensus principal : best_match + best_match" in capsys.readouterr().out
    assert replay_score.main([*args, "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["consensus"] == {
        "rule": "principal",
        "model": "best_match",
        "second_model": "best_match",
        "fallback_hours": 0,
    }


def test_cli_truth_jeu_de_test_verrouille(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="--final"):
        replay_score.main(["truth", *truth_setup(tmp_path), "--datasets", "test"])


def test_cli_truth_jeu_de_test_trace(tmp_path: Path) -> None:
    usage = tmp_path / "usage.csv"
    args = ["truth", *truth_setup(tmp_path), "--datasets", "test", "--final"]
    args += ["--version", "v1-essai", "--usage-log", str(usage), "--fixtures", str(BEST)]
    assert replay_score.main(args) == 0
    lines = usage.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and ",v1-essai,truth test," in lines[1]


def test_cli_truth_refuse_les_modeles_melanges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def mixed(*_: object) -> None:
        raise ValueError("évaluer un modèle à la fois")

    monkeypatch.setattr(replay_score, "join", mixed)
    with pytest.raises(SystemExit, match="un modèle à la fois"):
        replay_score.main(["truth", *truth_setup(tmp_path), "--fixtures", str(BEST)])


def test_cli_truth_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert replay_score.main(["truth-check", *truth_setup(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Calibrage" in out and "1 étiquettes" in out
