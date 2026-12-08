"""Sources de vérité du banc (story 12.0) : lecture des observations, sans réseau."""

import io
import sys
from pathlib import Path
from datetime import UTC, datetime

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from replay import truth_sources  # noqa: E402

METAR_HEADER = (
    "station,valid,lon,lat,elevation,metar,relh,"
    "skyc1,skyl1,skyc2,skyl2,skyc3,skyl3,skyc4,skyl4\n"
)
METAR_CSV = (
    METAR_HEADER
    + "LFLS,2026-12-07 10:30,5.3294,45.3629,386.00,LFLS 071030Z AUTO OVC005 00/00 Q1037,"
    "100.00,OVC,500.00,M,M,M,M,M,M\n"
    "LFLS,2026-12-07 10:00,5.3294,45.3629,386.00,LFLS 071000Z AUTO BKN012 OVC020 06/06 Q1023,"
    "100.00,BKN,1200.00,OVC,2000.00,M,M,M,M\n"
    "LFLS,2026-12-07 11:00,5.3294,45.3629,386.00,LFLS 071100Z AUTO CAVOK 05/M01 Q1030,"
    "65.00,M,M,M,M,M,M,M,M\n"
)
MF_CSV = (
    "NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJHH;T;TD;U\n"
    "38567002;CHAMROUSSE;45.1;5.9;1730;2026120711;2,5;-8.1;45\n"
    "38567002;CHAMROUSSE;45.1;5.9;1730;2026120710;1.0;;\n"
    "38002408;PRAPOUTEL;45.2;6.0;1595;2026120711;0.7;-10.3;43\n"
)
CH_CSV = (
    "station_abbr;reference_timestamp;tre200h0;ure200h0;tde200h0\n"
    "DOL;07.12.2026 11:00;-1.5;98.2;-1.7\n"
    "DOL;07.12.2026 10:00;-2.0;;-3.0\n"
)
WEBCAM_HEADER = "bassin,sommet,date,heure,etiquette,source,reference,auteur,revu_alex,note\n"


def test_metar_couches_ramenees_au_niveau_de_la_mer_et_triees() -> None:
    reports = truth_sources.parse_iem_metar(io.StringIO(METAR_CSV))
    assert [report.time for report in reports] == [
        datetime(2026, 12, 7, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 7, 10, 30, tzinfo=UTC),
        datetime(2026, 12, 7, 11, 0, tzinfo=UTC),
    ]
    assert reports[0].layers == (("BKN", 751.8), ("OVC", 995.6))
    assert reports[1].layers == (("OVC", 538.4),)
    assert reports[2].layers == () and "CAVOK" in reports[2].raw
    assert reports[0].elevation_m == 386.0


def test_metar_hauteur_absente() -> None:
    text = (
        METAR_HEADER + "LFLS,2026-12-07 12:00,5.3,45.3,386.00,LFLS 071200Z AUTO VV/// 00/00,"
        "100.00,VV,M,M,M,M,M,M,M\n"
    )
    [report] = truth_sources.parse_iem_metar(io.StringIO(text))
    assert report.layers == (("VV", None),)


def test_meteofrance_filtre_le_poste_et_lit_la_virgule() -> None:
    hours = truth_sources.parse_meteofrance_hourly(io.StringIO(MF_CSV), "38567002")
    assert [hour.time for hour in hours] == [
        datetime(2026, 12, 7, 10, tzinfo=UTC),
        datetime(2026, 12, 7, 11, tzinfo=UTC),
    ]
    assert hours[0].humidity is None and hours[0].temperature == 1.0
    assert (hours[1].humidity, hours[1].temperature, hours[1].altitude_m) == (45.0, 2.5, 1730.0)


def test_meteoswiss_heures_triees_et_altitude_donnee() -> None:
    hours = truth_sources.parse_meteoswiss_hourly(io.StringIO(CH_CSV), 1670)
    assert hours[0].time == datetime(2026, 12, 7, 10, tzinfo=UTC) and hours[0].humidity is None
    assert (hours[1].humidity, hours[1].altitude_m) == (98.2, 1670.0)


def test_etiquettes_webcam(tmp_path: Path) -> None:
    path = tmp_path / "cas.csv"
    path.write_text(
        WEBCAM_HEADER
        + "grenoble,moucherotte,2026-11-07,12,sea_visible_from_summit,webcam,https://x,claude,,\n"
        "chambery,belvedere-du-revard,2026-11-08,12,clear,webcam,https://y,claude,oui,\n",
        encoding="utf-8",
    )
    assert truth_sources.load_webcam_labels(path) == {
        ("grenoble", "2026-11-07", 12): "sea_visible_from_summit",
        ("chambery", "2026-11-08", 12): "clear",
    }


def test_etiquette_inconnue_refusee(tmp_path: Path) -> None:
    path = tmp_path / "cas.csv"
    path.write_text(
        WEBCAM_HEADER + "grenoble,moucherotte,2026-11-07,12,mer,webcam,https://x,claude,,\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="étiquette inconnue"):
        truth_sources.load_webcam_labels(path)


def test_etiquettes_fichier_absent(tmp_path: Path) -> None:
    assert truth_sources.load_webcam_labels(tmp_path / "absent.csv") == {}
