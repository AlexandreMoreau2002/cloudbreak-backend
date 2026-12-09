"""Téléchargement des observations de vérité : plan des fichiers et reprise, sans réseau."""

import os
import sys
import gzip
import json
from pathlib import Path
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import fetch_truth  # noqa: E402
from replay.basins import Basin, Station  # noqa: E402

TODAY = date(2026, 12, 8)
CSV = b"station,valid\nLFLS,1\n"
LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


def make(path: Path, complete_after: datetime = LONG_AGO, header: bytes = b"station,"):
    return fetch_truth.Download("https://x", path, complete_after, header)


def set_mtime(path: Path, moment: datetime) -> None:
    os.utime(path, (moment.timestamp(), moment.timestamp()))


MF = Basin("grenoble", "G", "moucherotte", "LFLS", Station("meteofrance", "1", "X", "38"))
CH = Basin("geneve", "G", "la-dole", "LSGG", Station("meteoswiss", "dol", "D", None, 1670))


def test_metar_un_fichier_par_mois_et_mois_en_cours_complete_apres(tmp_path: Path) -> None:
    downloads = fetch_truth.metar_downloads(
        "LFLS", date(2026, 10, 15), date(2026, 12, 7), TODAY, tmp_path
    )
    assert [d.path.name for d in downloads] == [
        "LFLS_2026-10.csv",
        "LFLS_2026-11.csv",
        "LFLS_2026-12.csv",
    ]
    assert downloads[0].complete_after == datetime(2026, 11, 1, 2, tzinfo=UTC)
    assert downloads[1].complete_after == datetime(2026, 12, 1, 2, tzinfo=UTC)
    assert downloads[2].complete_after == datetime(2026, 12, 8, 2, tzinfo=UTC)
    assert downloads[2].complete_after > datetime(2026, 12, 8, tzinfo=UTC)
    assert all(d.header == b"station," for d in downloads)
    assert ("sts", "2026-10-01T00:00Z") in downloads[0].params
    assert ("ets", "2026-11-01T00:00Z") in downloads[0].params
    assert ("data", "skyl4") in downloads[0].params


def test_stations_meteofrance_et_meteoswiss(tmp_path: Path) -> None:
    [mf] = fetch_truth.station_downloads(MF, date(2026, 10, 1), date(2026, 12, 7), TODAY, tmp_path)
    assert mf.url.endswith("/H_38_latest-2025-2026.csv.gz")
    assert mf.complete_after == datetime(2026, 12, 9, tzinfo=UTC)
    assert mf.header == b"NUM_POSTE;"
    old = fetch_truth.station_downloads(CH, date(2025, 11, 1), date(2026, 3, 31), TODAY, tmp_path)
    assert [d.path.name for d in old] == [
        "ogd-smn_dol_h_historical_2020-2029.csv",
        "ogd-smn_dol_h_recent.csv",
    ]
    assert old[0].complete_after == datetime(2026, 1, 2, tzinfo=UTC)
    assert old[1].complete_after == datetime(2026, 4, 2, tzinfo=UTC)
    assert all(d.header == b"station_abbr;" for d in old)


def test_plan_sans_doublon(tmp_path: Path) -> None:
    other = Basin("annecy", "A", "cret-de-chatillon", "LFLP", MF.station)
    downloads = fetch_truth.plan_downloads(
        [MF, other], date(2026, 12, 1), date(2026, 12, 7), TODAY, tmp_path
    )
    names = [d.path.name for d in downloads]
    assert names.count("H_38_latest-2025-2026.csv.gz") == 1 and len(names) == len(set(names))


def test_fetch_reprise_pause_et_refresh(tmp_path: Path) -> None:
    fresh = make(tmp_path / "a.csv", datetime(2026, 1, 1, tzinfo=UTC))
    fresh.path.write_text("ancien")
    set_mtime(fresh.path, datetime(2026, 2, 1, tzinfo=UTC))
    open_ = make(tmp_path / "b.csv", datetime.now(UTC) + timedelta(days=1))
    open_.path.write_text("ancien")
    new = make(tmp_path / "sub" / "c.csv")
    response = MagicMock(content=CSV)
    get, sleep = MagicMock(return_value=response), MagicMock()
    assert fetch_truth.fetch([fresh, open_, new], False, get, sleep) == (2, 1, 0)
    assert fresh.path.read_text() == "ancien" and open_.path.read_bytes() == CSV
    assert new.path.read_bytes() == CSV and sleep.call_count == 1
    assert fetch_truth.fetch([fresh], True, get, sleep) == (1, 0, 0)


def test_fichier_ecrit_avant_la_cloture_est_retelecharge(tmp_path: Path) -> None:
    [november] = fetch_truth.metar_downloads(
        "LFLS", date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 27), tmp_path
    )
    assert november.complete_after == datetime(2026, 12, 1, 2, tzinfo=UTC)
    november.path.parent.mkdir(parents=True)
    november.path.write_text("tronque")
    set_mtime(november.path, datetime(2026, 11, 27, 12, tzinfo=UTC))
    get = MagicMock(return_value=MagicMock(content=CSV))
    assert fetch_truth.fetch([november], False, get, MagicMock()) == (1, 0, 0)
    assert november.path.read_bytes() == CSV
    set_mtime(november.path, datetime(2026, 12, 1, 3, tzinfo=UTC))
    assert fetch_truth.fetch([november], False, get, MagicMock()) == (0, 1, 0)


def test_reponse_inattendue_leve_sans_rien_ecrire(tmp_path: Path) -> None:
    download = make(tmp_path / "sub" / "a.csv")
    get = MagicMock(return_value=MagicMock(content=b"<html>Erreur</html>"))
    with pytest.raises(ValueError, match="https://x"):
        fetch_truth.fetch_one(download, get)
    assert not (tmp_path / "sub" / "a.csv").exists()
    assert not (tmp_path / "sub" / "a.csv.part").exists()
    empty = MagicMock(content=b"")
    with pytest.raises(ValueError):
        fetch_truth.fetch_one(download, MagicMock(return_value=empty))


def test_csv_gz_brut_est_compresse_et_gzip_garde(tmp_path: Path) -> None:
    raw = make(tmp_path / "raw.csv.gz", header=b"NUM_POSTE;")
    csv = b"NUM_POSTE;AAAAMMJJHH\n1;2\n"
    get = MagicMock(return_value=MagicMock(content=csv))
    fetch_truth.fetch([raw], False, get, MagicMock())
    assert raw.path.read_bytes().startswith(b"\x1f\x8b")
    assert gzip.decompress(raw.path.read_bytes()) == csv
    packed = make(tmp_path / "packed.csv.gz", header=b"NUM_POSTE;")
    body = gzip.compress(b"\xef\xbb\xbf" + csv)
    get = MagicMock(return_value=MagicMock(content=body))
    fetch_truth.fetch([packed], False, get, MagicMock())
    assert packed.path.read_bytes() == body
    bad = make(tmp_path / "bad.csv.gz", header=b"NUM_POSTE;")
    get = MagicMock(return_value=MagicMock(content=gzip.compress(b"<html>")))
    with pytest.raises(ValueError):
        fetch_truth.fetch_one(bad, get)


def test_un_echec_n_arrete_pas_les_autres(tmp_path: Path) -> None:
    broken, ok = make(tmp_path / "a.csv"), make(tmp_path / "b.csv")
    error = httpx.HTTPStatusError("503", request=MagicMock(), response=MagicMock())
    failing = MagicMock(raise_for_status=MagicMock(side_effect=error))
    get, sleep = MagicMock(side_effect=[failing, MagicMock(content=CSV)]), MagicMock()
    assert fetch_truth.fetch([broken, ok], False, get, sleep) == (1, 0, 1)
    assert not broken.path.exists() and ok.path.read_bytes() == CSV
    sleep.assert_called_once_with(fetch_truth.PAUSE_SECONDS)


def test_main_sort_en_erreur_si_un_telechargement_echoue(tmp_path: Path) -> None:
    config = tmp_path / "basins.json"
    raw = {
        "id": "la-dole",
        "name": "D",
        "peak": "la-dole",
        "metar": "LSGG",
        "station": {"source": "meteoswiss", "id": "dol", "name": "X", "altitude": 1669},
    }
    config.write_text(json.dumps({"version": 1, "basins": [raw]}))
    get = MagicMock(return_value=MagicMock(content=b"<html>"))
    args = ["--start", "2026-12-01", "--end", "2026-12-07", "--basins", str(config)]
    args += ["--truth-dir", str(tmp_path / "truth")]
    assert fetch_truth.main(args, get=get, sleep=MagicMock(), today=TODAY) == 1


def test_periode_hors_fichier_meteofrance_refusee(tmp_path: Path) -> None:
    args = ["--start", "2026-12-01", "--end", "2027-01-15", "--truth-dir", str(tmp_path)]
    with pytest.raises(SystemExit):
        fetch_truth.main(args, get=MagicMock(), sleep=MagicMock(), today=TODAY)


def test_marque_utf8_acceptee(tmp_path: Path) -> None:
    download = make(tmp_path / "a.csv")
    get = MagicMock(return_value=MagicMock(content=b"\xef\xbb\xbf" + CSV))
    assert fetch_truth.fetch([download], False, get, MagicMock()) == (1, 0, 0)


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

    def answer(url: str, **_: object) -> MagicMock:
        return MagicMock(content=b"NUM_POSTE;A\n" if url.endswith(".gz") else CSV)

    get = MagicMock(side_effect=answer)
    args = ["--start", "2026-12-01", "--end", "2026-12-07", "--basins", str(config)]
    args += ["--truth-dir", str(tmp_path / "truth")]
    assert fetch_truth.main(args, get=get, sleep=MagicMock(), today=TODAY) == 0
    assert (tmp_path / "truth" / "metar" / "LFLS_2026-12.csv").exists()
    assert (tmp_path / "truth" / "meteofrance" / "H_38_latest-2025-2026.csv.gz").exists()
