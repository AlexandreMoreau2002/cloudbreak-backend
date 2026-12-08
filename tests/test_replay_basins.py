"""Bassins du banc de vérité (story 12.0) : configuration et lecture des observations."""

import sys
import gzip
import json
from typing import Any
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from replay import basins  # noqa: E402
from replay.engine import find_peak, load_peaks  # noqa: E402

METAR_HEADER = (
    "station,valid,lon,lat,elevation,metar,relh,"
    "skyc1,skyl1,skyc2,skyl2,skyc3,skyl3,skyc4,skyl4\n"
)


def metar_line(valid: str) -> str:
    return f"LFLS,{valid},5.3,45.3,386.00,LFLS AUTO OVC005,100.00,OVC,500.00,M,M,M,M,M,M\n"


def write_config(tmp_path: Path, *raw_basins: dict[str, Any]) -> Path:
    path = tmp_path / "basins.json"
    path.write_text(json.dumps({"version": 1, "basins": list(raw_basins)}), encoding="utf-8")
    return path


def raw_basin(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "id": "grenoble",
        "name": "Grenoble",
        "peak": "moucherotte",
        "metar": "LFLS",
        "station": {"source": "meteofrance", "id": "38567002", "name": "X", "department": "38"},
    }
    raw.update(overrides)
    return raw


def test_le_fichier_du_depot_se_charge() -> None:
    thresholds, loaded = basins.load_basins()
    assert {basin.id for basin in loaded} == {
        "grenoble",
        "chambery",
        "annecy",
        "geneve",
        "clermont",
    }
    assert (thresholds.dry_rh, thresholds.cloud_rh) == (85.0, 97.0)
    peaks = load_peaks()
    assert all(find_peak(peaks, slug=basin.peak) is not None for basin in loaded)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"metar": "LF1"}, "code METAR invalide"),
        ({"station": {"source": "meteofrance", "id": "1", "name": "X"}}, "département requis"),
        ({"station": {"source": "meteoswiss", "id": "dol", "name": "X"}}, "altitude requise"),
        ({"station": {"source": "synop", "id": "1", "name": "X"}}, "source de station inconnue"),
    ],
)
def test_configuration_invalide(tmp_path: Path, overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        basins.load_basins(write_config(tmp_path, raw_basin(**overrides)))


def test_identifiants_en_double(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="en double"):
        basins.load_basins(write_config(tmp_path, raw_basin(), raw_basin()))


def test_observations_meteofrance_triees_sans_doublon(tmp_path: Path) -> None:
    _, [basin] = basins.load_basins(write_config(tmp_path, raw_basin()))
    metar = tmp_path / "metar"
    metar.mkdir()
    (metar / "LFLS_2026-12.csv").write_text(
        METAR_HEADER + metar_line("2026-12-01 00:30") + metar_line("2026-12-01 00:00")
    )
    (metar / "LFLS_2026-11.csv").write_text(
        METAR_HEADER + metar_line("2026-11-30 23:30") + metar_line("2026-12-01 00:00")
    )
    meteofrance = tmp_path / "meteofrance"
    meteofrance.mkdir()
    with gzip.open(meteofrance / "H_38_latest-2025-2026.csv.gz", "wt", encoding="utf-8") as out:
        out.write("NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJHH;T;TD;U\n")
        out.write("38567002;X;45;5;1730;2026120101;1;0;60\n")
        out.write("38000001;Y;45;5;900;2026120101;1;0;99\n")
    reports, hours = basins.load_basin_observations(basin, tmp_path)
    assert [r.time.strftime("%d %H:%M") for r in reports] == ["30 23:30", "01 00:00", "01 00:30"]
    assert [(h.humidity, h.altitude_m) for h in hours] == [(60.0, 1730.0)]


def test_observations_meteoswiss(tmp_path: Path) -> None:
    station = {"source": "meteoswiss", "id": "dol", "name": "La Dôle", "altitude": 1670}
    config = write_config(tmp_path, raw_basin(id="geneve", metar="LSGG", station=station))
    _, [basin] = basins.load_basins(config)
    folder = tmp_path / "meteoswiss"
    folder.mkdir()
    header = "station_abbr;reference_timestamp;tre200h0;ure200h0;tde200h0\n"
    (folder / "ogd-smn_dol_h_recent.csv").write_text(header + "DOL;01.12.2026 01:00;-1;90;-2\n")
    (folder / "ogd-smn_dol_h_historical_2020-2029.csv").write_text(
        header + "DOL;31.12.2025 23:00;-3;80;-6\n"
    )
    reports, hours = basins.load_basin_observations(basin, tmp_path)
    assert reports == []
    assert [(h.time.year, h.humidity, h.altitude_m) for h in hours] == [
        (2025, 80.0, 1670.0),
        (2026, 90.0, 1670.0),
    ]
