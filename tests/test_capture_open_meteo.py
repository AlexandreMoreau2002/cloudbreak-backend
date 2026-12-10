"""Capture Open-Meteo du banc de recette : fonctions pures, aucun appel réseau."""

import sys
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import capture_open_meteo  # noqa: E402

POINTS = [(45.0, 5.0), (45.1, 5.1)]


def test_params_best_match_sans_models_et_autre_modele() -> None:
    params = capture_open_meteo.build_params(POINTS, "2026-11-23", "2026-12-06", "best_match")
    assert "models" not in params and params["latitude"] == "45.0,45.1"
    other = capture_open_meteo.build_params(
        POINTS, "2026-11-23", "2026-12-06", "meteofrance_seamless"
    )
    assert other["models"] == "meteofrance_seamless"


def test_params_refuse_plage_invalide() -> None:
    with pytest.raises(ValueError, match="trop longue"):
        capture_open_meteo.build_params(POINTS, "2026-01-01", "2026-03-01", "best_match")
    with pytest.raises(ValueError, match="précède"):
        capture_open_meteo.build_params(POINTS, "2026-12-06", "2026-12-01", "best_match")


def test_build_document() -> None:
    peak = {"name": "P", "slug": "p", "altitude": 1000, "lat": 45.0, "lng": 5.0}
    params = capture_open_meteo.build_params(POINTS, "2026-12-01", "2026-12-02", "best_match")
    document = capture_open_meteo.build_document(peak, POINTS, params, [{}], "now")
    assert document["peak"] == {"name": "P", "slug": "p", "altitude": 1000}
    assert document["points"][1] == {"lat": 45.1, "lng": 5.1}


def test_main_ecrit_le_releve_avec_un_seul_appel(tmp_path: Path) -> None:
    response = MagicMock()
    response.json.return_value = [{"hourly": {}}] * 9
    output = tmp_path / "out" / "capture.json"
    with patch.object(capture_open_meteo.httpx, "get", return_value=response) as get:
        code = capture_open_meteo.main(
            [
                "--peak",
                "moucherotte",
                "--start",
                "2026-12-05",
                "--end",
                "2026-12-06",
                "--output",
                str(output),
            ]
        )
    assert code == 0 and get.call_count == 1
    assert json.loads(output.read_text())["peak"]["slug"] == "moucherotte"


def test_main_sommet_inconnu(tmp_path: Path) -> None:
    with patch.object(capture_open_meteo.httpx, "get") as get:
        code = capture_open_meteo.main(
            [
                "--peak",
                "nulle-part",
                "--start",
                "2026-12-05",
                "--end",
                "2026-12-05",
                "--output",
                str(tmp_path / "x.json"),
            ]
        )
    assert code == 1 and get.call_count == 0


def test_variables_de_capture_ajoutent_875_sans_doublon() -> None:
    names = capture_open_meteo.capture_variables().split(",")
    provider = capture_open_meteo.OpenMeteoProvider._hourly_variables().split(",")
    assert set(provider) <= set(names) and len(names) == len(set(names))
    assert {"temperature_875hPa", "relative_humidity_875hPa", "geopotential_height_875hPa"} <= set(
        names
    )
    params = capture_open_meteo.build_params(POINTS, "2026-12-01", "2026-12-02", "best_match")
    assert params["hourly"] == capture_open_meteo.capture_variables()


def test_tranches_de_31_jours() -> None:
    assert capture_open_meteo.split_range("2026-10-01", "2026-12-07") == [
        ("2026-10-01", "2026-10-31"),
        ("2026-11-01", "2026-12-01"),
        ("2026-12-02", "2026-12-07"),
    ]
    with pytest.raises(ValueError, match="précède"):
        capture_open_meteo.split_range("2026-12-07", "2026-12-01")


def _dir_args(tmp_path: Path) -> list[str]:
    return [
        "--peak",
        "moucherotte",
        "--start",
        "2026-10-01",
        "--end",
        "2026-12-07",
        "--output-dir",
        str(tmp_path),
    ]


def test_dossier_reprise_et_pause(tmp_path: Path) -> None:
    first = capture_open_meteo.slice_path(
        tmp_path, "moucherotte", "best_match", "2026-10-01", "2026-10-31"
    )
    first.write_text("{}")
    response = MagicMock()
    response.json.return_value = [{"hourly": {}}] * 9
    get, sleep = MagicMock(return_value=response), MagicMock()
    assert capture_open_meteo.main(_dir_args(tmp_path), get=get, sleep=sleep) == 0
    assert get.call_count == 2
    sleep.assert_called_once_with(70)
    assert first.read_text() == "{}"
    assert len(list(tmp_path.glob("capture_moucherotte_best_match_*.json"))) == 3


def test_dossier_arret_sur_erreur_http(tmp_path: Path) -> None:
    ok = MagicMock()
    ok.json.return_value = [{"hourly": {}}] * 9
    refused = MagicMock()
    refused.raise_for_status.side_effect = httpx.HTTPStatusError(
        "429", request=MagicMock(), response=MagicMock()
    )
    get = MagicMock(side_effect=[ok, refused])
    with pytest.raises(httpx.HTTPStatusError):
        capture_open_meteo.main(_dir_args(tmp_path), get=get, sleep=MagicMock())
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_output_refuse_plusieurs_sommets(tmp_path: Path) -> None:
    args = ["--peak", "moucherotte", "la-dole", "--start", "2026-12-01", "--end", "2026-12-02"]
    with pytest.raises(SystemExit):
        capture_open_meteo.main([*args, "--output", str(tmp_path / "x.json")])


def test_write_document_ne_laisse_pas_de_fichier_partiel(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "capture.json"
    capture_open_meteo.write_document(path, {"a": 1})
    assert json.loads(path.read_text()) == {"a": 1}
    assert [p.name for p in path.parent.iterdir()] == ["capture.json"]


def test_variables_en_plus_sans_doublon() -> None:
    """Story 12.4 : `sunshine_duration` ajouté pour le second modèle, une seule fois."""
    params = capture_open_meteo.build_params(
        POINTS,
        "2026-12-01",
        "2026-12-02",
        "meteoswiss_icon_ch2",
        ["sunshine_duration", "cloud_cover_low"],
    )
    names = params["hourly"].split(",")
    assert names[-1] == "sunshine_duration" and names.count("cloud_cover_low") == 1
    assert params["models"] == "meteoswiss_icon_ch2"
    assert "sunshine_duration" not in capture_open_meteo.capture_variables()


def test_main_transmet_les_variables_en_plus(tmp_path: Path) -> None:
    response = MagicMock()
    response.json.return_value = [{"hourly": {}}] * 9
    with patch.object(capture_open_meteo.httpx, "get", return_value=response) as get:
        code = capture_open_meteo.main(
            [
                "--peak",
                "moucherotte",
                "--start",
                "2026-12-05",
                "--end",
                "2026-12-06",
                "--model",
                "meteoswiss_icon_ch2",
                "--extra-variables",
                "sunshine_duration",
                "--output",
                str(tmp_path / "capture.json"),
            ]
        )
    params = get.call_args.kwargs["params"]
    assert code == 0 and params["hourly"].endswith(",sunshine_duration")
