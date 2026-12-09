"""Capture prospective du banc (story 12.0) : la prévision du jour, sans réseau."""

import sys
import json
from pathlib import Path
from datetime import date
from unittest.mock import MagicMock

import httpx

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import capture_forecast  # noqa: E402

TODAY = date(2026, 12, 8)


def response() -> MagicMock:
    mock = MagicMock()
    mock.json.return_value = [{"hourly": {}}] * 9
    return mock


def test_capture_du_jour_j0_a_j2(tmp_path: Path) -> None:
    get, sleep = MagicMock(return_value=response()), MagicMock()
    args = ["--peak", "moucherotte", "la-dole", "--output-dir", str(tmp_path)]
    assert capture_forecast.main(args, get=get, sleep=sleep, today=TODAY) == 0
    assert get.call_count == 2
    sleep.assert_called_once_with(70)
    url = get.call_args_list[0].args[0]
    params = get.call_args_list[0].kwargs["params"]
    assert url == capture_forecast.FORECAST_URL
    assert (params["start_date"], params["end_date"]) == ("2026-12-08", "2026-12-10")
    path = tmp_path / "capture_moucherotte_best_match_issued-2026-12-08.json"
    document = json.loads(path.read_text())
    assert (
        document["issued"] == "2026-12-08" and document["source"] == capture_forecast.FORECAST_URL
    )


def test_capture_deja_faite_ignoree(tmp_path: Path) -> None:
    capture_forecast.forecast_path(tmp_path, "moucherotte", "best_match", "2026-12-08").write_text(
        "{}"
    )
    get = MagicMock(return_value=response())
    args = ["--peak", "moucherotte", "--output-dir", str(tmp_path)]
    assert capture_forecast.main(args, get=get, sleep=MagicMock(), today=TODAY) == 0
    assert get.call_count == 0


def test_sommet_inconnu(tmp_path: Path) -> None:
    get = MagicMock()
    args = ["--peak", "nulle-part", "--output-dir", str(tmp_path)]
    assert capture_forecast.main(args, get=get, sleep=MagicMock(), today=TODAY) == 1
    assert get.call_count == 0


def test_un_sommet_en_echec_n_arrete_pas_les_autres(tmp_path: Path) -> None:
    get = MagicMock(side_effect=[httpx.ConnectError("coupure"), response()])
    sleep = MagicMock()
    args = ["--peak", "moucherotte", "la-dole", "--output-dir", str(tmp_path)]
    assert capture_forecast.main(args, get=get, sleep=sleep, today=TODAY) == 1
    assert get.call_count == 2
    sleep.assert_called_once_with(70)
    assert not capture_forecast.forecast_path(
        tmp_path, "moucherotte", "best_match", "2026-12-08"
    ).exists()
    assert capture_forecast.forecast_path(tmp_path, "la-dole", "best_match", "2026-12-08").exists()


def test_une_ecriture_en_echec_n_arrete_pas_les_autres(tmp_path: Path) -> None:
    blocked = tmp_path / "capture_moucherotte_best_match_issued-2026-12-08.json.part"
    blocked.mkdir(parents=True)  # l'écriture du premier sommet lève une OSError
    get = MagicMock(return_value=response())
    args = ["--peak", "moucherotte", "la-dole", "--output-dir", str(tmp_path)]
    assert capture_forecast.main(args, get=get, sleep=MagicMock(), today=TODAY) == 1
    assert capture_forecast.forecast_path(tmp_path, "la-dole", "best_match", "2026-12-08").exists()
