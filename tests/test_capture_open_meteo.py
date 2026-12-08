"""Capture Open-Meteo du banc de recette : fonctions pures, aucun appel réseau."""

import sys
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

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
