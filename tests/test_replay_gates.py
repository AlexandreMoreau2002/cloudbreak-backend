"""Porte V1 du banc (story 12.0) : pourquoi une heure n'est pas annoncée."""

import sys
from pathlib import Path
from collections.abc import Callable

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from app.domain.cloud_layer import LowLayer  # noqa: E402
from app.domain.weather_types import WeatherData  # noqa: E402
from replay import gates  # noqa: E402

PEAK = 1901


def weather(cloud_cover_low: float = 80.0, wind: float = 5.0) -> WeatherData:
    return WeatherData(
        cloud_base=None,
        humidity=90.0,
        wind_speed=wind,
        temperature_2m=0.0,
        temperature_850hpa=4.0,
        temperature_925hpa=2.0,
        pressure=950.0,
        pressure_msl=1030.0,
        dew_point_2m=-1.0,
        cloud_cover_low=cloud_cover_low,
        month=12,
    )


def layer(kind: str = "levels", top: int | None = 1200, inversion: float | None = 3.0) -> LowLayer:
    return LowLayer(kind=kind, base_m=500, top_m=top, inversion_c=inversion)


@pytest.fixture
def with_layer(monkeypatch: pytest.MonkeyPatch) -> Callable[[LowLayer | None], None]:
    def set_layer(value: LowLayer | None) -> None:
        monkeypatch.setattr(gates, "detect_low_layer", lambda valley: value)

    return set_layer


def test_annonce(with_layer: Callable[[LowLayer | None], None]) -> None:
    with_layer(layer())
    assert gates.gate_of(weather(10.0), weather(), PEAK, "high") == gates.OK


def test_blocages_dans_l_ordre_de_production(with_layer: Callable[[LowLayer | None], None]) -> None:
    with_layer(layer())
    assert gates.gate_of(weather(10.0), weather(30.0), PEAK, "none") == gates.G1
    with_layer(None)
    assert gates.gate_of(weather(10.0), weather(), PEAK, "none") == gates.G2
    with_layer(layer(kind="unbounded", top=None))
    assert gates.gate_of(weather(10.0), weather(), PEAK, "none") == gates.G3
    with_layer(layer(top=1950))
    assert gates.gate_of(weather(10.0), weather(), PEAK, "none") == gates.G4


def test_plafonds_cumules(with_layer: Callable[[LowLayer | None], None]) -> None:
    with_layer(layer(top=1800, inversion=None))
    gate = gates.gate_of(weather(40.0), weather(50.0, wind=25.0), PEAK, "low")
    assert gate == ("C_pas_inversion+C_marge_D4+C_vallee_moins_de_55+C_vent+C_sommet_dans_nuage")


def test_brouillard_sans_haut_de_couche(with_layer: Callable[[LowLayer | None], None]) -> None:
    with_layer(layer(kind="ground_fog", top=None))
    assert gates.gate_of(weather(10.0), weather(), PEAK, "medium") == gates.RAW_SCORE


def test_score_brut_sous_le_seuil(with_layer: Callable[[LowLayer | None], None]) -> None:
    with_layer(layer())
    assert gates.gate_of(weather(10.0), weather(), PEAK, "medium") == gates.RAW_SCORE


def test_negative_valley_inversion_does_not_cap_with_a_lid(
    with_layer: Callable[[LowLayer | None], None],
) -> None:
    """Une vallée non inversée ne bloque pas un couvercle d'au moins 1 °C."""
    with_layer(layer(inversion=1.0))
    assert gates.gate_of(weather(10.0), weather(), PEAK, "medium") == gates.RAW_SCORE


def test_weak_lid_adds_no_inversion_cap(with_layer: Callable[[LowLayer | None], None]) -> None:
    """Un couvercle inférieur à 1 °C déclenche la porte d'absence d'inversion."""
    with_layer(layer(inversion=0.99))
    assert gates.gate_of(weather(10.0), weather(), PEAK, "medium") == "C_pas_inversion"


def test_sommet_a_30_pour_cent_est_dans_le_nuage(
    with_layer: Callable[[LowLayer | None], None],
) -> None:
    with_layer(layer())
    assert gates.gate_of(weather(29.9), weather(), PEAK, "low") == gates.RAW_SCORE
    assert gates.gate_of(weather(30.0), weather(), PEAK, "low") == "C_sommet_dans_nuage"
