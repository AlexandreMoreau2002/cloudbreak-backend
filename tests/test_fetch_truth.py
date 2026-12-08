"""Téléchargement des observations de vérité : plan des fichiers et reprise, sans réseau."""

import sys
import json
from pathlib import Path
from datetime import date
from unittest.mock import MagicMock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import fetch_truth  # noqa: E402
from replay.basins import Basin, Station  # noqa: E402

TODAY = date(2026, 12, 8)
MF = Basin("grenoble", "G", "moucherotte", "LFLS", Station("meteofrance", "1", "X", "38"))
CH = Basin("geneve", "G", "la-dole", "LSGG", Station("meteoswiss", "dol", "D", None, 1670))


def test_metar_un_fichier_par_mois_et_mois_en_cours_vivant(tmp_path: Path) -> None:
    downloads = fetch_truth.metar_downloads(
        "LFLS", date(2026, 10, 15), date(2026, 12, 7), TODAY, tmp_path
    )
    assert [d.path.name for d in downloads] == [
        "LFLS_2026-10.csv",
        "LFLS_2026-11.csv",
        "LFLS_2026-12.csv",
    ]
    assert [d.living for d in downloads] == [False, False, True]
    assert ("sts", "2026-10-01T00:00Z") in downloads[0].params
    assert ("ets", "2026-11-01T00:00Z") in downloads[0].params
    assert ("data", "skyl4") in downloads[0].params


def test_stations_meteofrance_et_meteoswiss(tmp_path: Path) -> None:
    [mf] = fetch_truth.station_downloads(MF, date(2026, 10, 1), date(2026, 12, 7), TODAY, tmp_path)
    assert mf.url.endswith("/H_38_latest-2025-2026.csv.gz") and mf.living
    old = fetch_truth.station_downloads(CH, date(2025, 11, 1), date(2026, 3, 31), TODAY, tmp_path)
    assert [d.path.name for d in old] == [
        "ogd-smn_dol_h_historical_2020-2029.csv",
        "ogd-smn_dol_h_recent.csv",
    ]
    assert [d.living for d in old] == [False, False]


def test_plan_sans_doublon(tmp_path: Path) -> None:
    other = Basin("annecy", "A", "cret-de-chatillon", "LFLP", MF.station)
    downloads = fetch_truth.plan_downloads(
        [MF, other], date(2026, 12, 1), date(2026, 12, 7), TODAY, tmp_path
    )
    names = [d.path.name for d in downloads]
    assert names.count("H_38_latest-2025-2026.csv.gz") == 1 and len(names) == len(set(names))


def test_fetch_reprise_vivants_et_pause(tmp_path: Path) -> None:
    done = fetch_truth.Download("https://a", tmp_path / "a.csv", living=False)
    done.path.write_text("ancien")
    living = fetch_truth.Download("https://b", tmp_path / "b.csv", living=True)
    living.path.write_text("ancien")
    new = fetch_truth.Download("https://c", tmp_path / "sub" / "c.csv", living=False)
    response = MagicMock(content=b"neuf")
    get, sleep = MagicMock(return_value=response), MagicMock()
    assert fetch_truth.fetch([done, living, new], False, get, sleep) == (2, 1)
    assert done.path.read_text() == "ancien" and living.path.read_text() == "neuf"
    assert new.path.read_bytes() == b"neuf" and sleep.call_count == 1
    assert fetch_truth.fetch([done], True, get, sleep) == (1, 0)


def test_main(tmp_path: Path) -> None:
    config = tmp_path / "basins.json"
    raw = {
        "id": "grenoble",
        "name": "G",
        "peak": "moucherotte",
        "metar": "LFLS",
        "station": {"source": "meteofrance", "id": "1", "name": "X", "department": "38"},
    }
    config.write_text(json.dumps({"version": 1, "basins": [raw]}))
    get = MagicMock(return_value=MagicMock(content=b"x"))
    args = ["--start", "2026-12-01", "--end", "2026-12-07", "--basins", str(config)]
    args += ["--truth-dir", str(tmp_path / "truth")]
    assert fetch_truth.main(args, get=get, sleep=MagicMock(), today=TODAY) == 0
    assert (tmp_path / "truth" / "metar" / "LFLS_2026-12.csv").exists()
    assert (tmp_path / "truth" / "meteofrance" / "H_38_latest-2025-2026.csv.gz").exists()
