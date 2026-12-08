"""
Recette de la story 11.4 : relevés Open-Meteo réels du Moucherotte rejoués sans réseau.

Chaque cas passe par la chaîne de production : réponse Open-Meteo (fixture) → OpenMeteoProvider
→ WeatherService (choix de la vallée) → calculate_score → build_score_presentation.
Sommet : altitude de la base de données 1 901 m, maille du modèle 1 862 m.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.score import build_score_presentation, calculate_score
from app.domain.score_context import ScorePresentation, ScoreResult
from app.services.weather import WeatherService
from app.services.weather_providers.open_meteo import OpenMeteoProvider

LAT, LNG, PEAK_ALTITUDE = 45.147603, 5.639453, 1901
FIXTURES = Path(__file__).parent / "fixtures"


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str) -> None:
        self.store[key] = value


def fixture_client(date: str) -> AsyncMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    path = FIXTURES / f"open_meteo_{date}_moucherotte.json"
    response.json.return_value = json.loads(path.read_text())["response"]
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(return_value=response)
    return client


async def score_at(date: str, hour: int) -> tuple[ScoreResult, ScorePresentation, AsyncMock]:
    client = fixture_client(date)
    service = WeatherService(FakeRedis(), OpenMeteoProvider(client=client))  # type: ignore[arg-type]
    zone = await service.get_forecast_area(LAT, LNG, date, hour)
    result = calculate_score(zone.summit, zone.valley, PEAK_ALTITUDE)
    presentation = build_score_presentation(result, zone.valley, date, LAT, LNG, PEAK_ALTITUDE)
    return result, presentation, client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hour", "score", "layer_top", "base"),
    [(9, 95, 925, 295), (12, 95, 925, 294), (15, 92, 919, 288)],
)
async def test_6_decembre_mer_de_nuage_visible_est_high(
    hour: int, score: int, layer_top: int, base: int
) -> None:
    """Le jour de l'incident : couche de vallée 294-925 m, sommet à 1 901 m, webcam confirmée."""
    result, presentation, client = await score_at("2026-12-06", hour)

    assert client.get.await_count == 1  # un appel Open-Meteo par date, pas de boucle
    assert result["verdict"] == "high"
    assert result["score"] == score
    assert result["cloud_base"] == base
    assert result["layer_top"] == layer_top
    assert result["summit_emerges"] is True
    assert presentation["context_code"] == "score.context.high.summit_emerges"
    assert presentation["context_params"] == {
        "layer_top_m": layer_top,
        "margin_m": PEAK_ALTITUDE - layer_top,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("hour", [9, 12])
async def test_26_novembre_ciel_couvert_n_est_pas_high(hour: int) -> None:
    """Saturé de 925 ou 850 hPa jusqu'à 700 hPa : couche ouverte vers le haut, sommet pris."""
    result, presentation, _ = await score_at("2026-11-26", hour)

    assert result["verdict"] == "none"
    assert result["score"] == 0
    assert presentation["context_code"] == "score.context.none.overcast_summit"


@pytest.mark.asyncio
async def test_29_novembre_ciel_clair_est_none_clear_sky() -> None:
    result, presentation, _ = await score_at("2026-11-29", 12)

    assert (result["verdict"], result["score"]) == ("none", 0)
    assert presentation["context_code"] == "score.context.none.clear_sky"


@pytest.mark.asyncio
async def test_28_novembre_12h_ciel_clair_est_none_clear_sky() -> None:
    result, presentation, _ = await score_at("2026-11-28", 12)

    assert result["verdict"] == "none"
    assert presentation["context_code"] == "score.context.none.clear_sky"


@pytest.mark.asyncio
async def test_28_novembre_9h_faux_positif_plafonne_par_l_inversion_de_vallee() -> None:
    """Couche 417-839 m, mais T(850 hPa) - T(2 m) = -2,4 °C : pas d'inversion de vallée.

    Sans le plafond D7 le score serait voisin de 82 (high) ; il est plafonné à 39 (low).
    """
    result, presentation, _ = await score_at("2026-11-28", 9)

    assert result["verdict"] == "low"
    assert result["score"] == 39
    assert result["valley_inversion_c"] == pytest.approx(-2.4, abs=0.05)
    assert result["layer_top"] == 839
    assert presentation["context_code"] == "score.context.low.no_inversion"


@pytest.mark.asyncio
async def test_5_decembre_midi_nuages_fragmentes_sans_niveau_sature() -> None:
    """61 % de nuages bas en vallée mais aucun niveau saturé et T - Td = 2,3 °C : pas de couche.

    Ce n'est pas du brouillard au sol (règle D7 : T - Td < 1 °C, HR > 95 %, vent < 10 km/h) ;
    la formule ne détecte aucune couche, donc `none.overcast_summit` et un score nul.
    """
    result, presentation, _ = await score_at("2026-12-05", 12)

    assert result["verdict"] == "none"
    assert result["ground_fog"] is False
    assert presentation["context_code"] == "score.context.none.overcast_summit"


@pytest.mark.asyncio
async def test_5_decembre_soiree_couche_de_vallee_visible_depuis_le_sommet() -> None:
    result, presentation, _ = await score_at("2026-12-05", 20)

    assert result["verdict"] == "high"
    assert result["layer_top"] == 901
    assert presentation["context_params"] == {"layer_top_m": 901, "margin_m": 1000}
