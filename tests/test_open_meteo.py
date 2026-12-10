"""
Tests du provider Open-Meteo.

Couvre :
- _estimate_cloud_base_skewt : détection Skew-T (RH + dew point spread)
- OpenMeteoProvider.get_forecast : appel HTTP mocké → WeatherData normalisé
- Paramètre hour : index dans les données horaires
- Story 11.1 : plus aucune valeur par défaut, WeatherDataIncompleteError explicite
"""

from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.weather_types import (
    AreaPoint,
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
)
from app.services.weather_providers.open_meteo import (
    OpenMeteoProvider,
    OPTIONAL_PRESSURE_LEVELS,
    PRESSURE_LEVELS,
    _estimate_cloud_base_skewt,
)


# ── Helpers ───────────────────────────────────────────────────────────────────


def make_level(
    pressure_hpa: int,
    altitude_m: int,
    relative_humidity: float,
    dew_point_spread: float,
    temperature_c: float = 5.0,
) -> PressureLevelData:
    return PressureLevelData(
        pressure_hpa=pressure_hpa,
        altitude_m=altitude_m,
        temperature_c=temperature_c,
        relative_humidity=relative_humidity,
        dew_point_spread=dew_point_spread,
    )


# ── _estimate_cloud_base_skewt ────────────────────────────────────────────────


class TestEstimateCloudBaseSkewt:
    """
    Méthode Skew-T : premier niveau (bottom-up) où RH >= 88% ET T-Td < 2°C.
    """

    def test_aucun_niveau_sature_retourne_none(self) -> None:
        """Aucun niveau ne satisfait les critères → None (plus de sentinelle 5000)."""
        levels = [
            make_level(925, 800, relative_humidity=70.0, dew_point_spread=5.0),
            make_level(850, 1500, relative_humidity=60.0, dew_point_spread=6.0),
            make_level(800, 1950, relative_humidity=50.0, dew_point_spread=8.0),
            make_level(700, 3000, relative_humidity=40.0, dew_point_spread=10.0),
        ]
        assert _estimate_cloud_base_skewt(levels) is None

    def test_nuage_bas_925hpa(self) -> None:
        """RH >= 88% ET T-Td < 2°C à 925 hPa → base = altitude de ce niveau."""
        levels = [
            make_level(925, 800, relative_humidity=92.0, dew_point_spread=1.0),
            make_level(850, 1500, relative_humidity=60.0, dew_point_spread=5.0),
            make_level(800, 1950, relative_humidity=50.0, dew_point_spread=8.0),
            make_level(700, 3000, relative_humidity=40.0, dew_point_spread=10.0),
        ]
        assert _estimate_cloud_base_skewt(levels) == 800

    def test_nuage_moyen_850hpa(self) -> None:
        """Pas de nuage à 925hPa mais saturation à 850hPa → base à altitude 850hPa."""
        levels = [
            make_level(925, 800, relative_humidity=70.0, dew_point_spread=5.0),
            make_level(850, 1500, relative_humidity=90.0, dew_point_spread=1.5),
            make_level(800, 1950, relative_humidity=50.0, dew_point_spread=8.0),
            make_level(700, 3000, relative_humidity=40.0, dew_point_spread=10.0),
        ]
        assert _estimate_cloud_base_skewt(levels) == 1500

    def test_scan_bottom_up_retourne_le_plus_bas(self) -> None:
        """Si plusieurs niveaux satisfont, retourne le plus bas."""
        levels = [
            make_level(925, 800, relative_humidity=92.0, dew_point_spread=1.0),
            make_level(850, 1500, relative_humidity=91.0, dew_point_spread=1.0),
            make_level(800, 1950, relative_humidity=50.0, dew_point_spread=8.0),
            make_level(700, 3000, relative_humidity=40.0, dew_point_spread=10.0),
        ]
        assert _estimate_cloud_base_skewt(levels) == 800

    def test_rh_suffisant_mais_spread_trop_grand(self) -> None:
        """RH élevé mais T-Td >= 2°C → pas saturé → ciel clair."""
        levels = [
            make_level(925, 800, relative_humidity=90.0, dew_point_spread=3.0),
            make_level(850, 1500, relative_humidity=89.0, dew_point_spread=2.5),
            make_level(800, 1950, relative_humidity=50.0, dew_point_spread=8.0),
            make_level(700, 3000, relative_humidity=40.0, dew_point_spread=10.0),
        ]
        assert _estimate_cloud_base_skewt(levels) is None

    def test_spread_ok_mais_rh_insuffisant(self) -> None:
        """T-Td < 2°C mais RH < 88% → pas de nuage."""
        levels = [
            make_level(925, 800, relative_humidity=85.0, dew_point_spread=1.0),
            make_level(850, 1500, relative_humidity=80.0, dew_point_spread=1.5),
            make_level(800, 1950, relative_humidity=50.0, dew_point_spread=0.5),
            make_level(700, 3000, relative_humidity=40.0, dew_point_spread=0.3),
        ]
        assert _estimate_cloud_base_skewt(levels) is None


# ── OpenMeteoProvider ─────────────────────────────────────────────────────────


DEFAULT_ELEVATION = 600.0  # maille de test : 1000, 975 et 950 hPa sont sous le sol (+ 50 m)


def _make_mock_response(hourly: dict, elevation: float | None = DEFAULT_ELEVATION) -> MagicMock:
    """Crée un mock de réponse httpx (réponse à un seul point : un dict, pas une liste)."""
    payload: dict = {"hourly": hourly}
    if elevation is not None:
        payload["elevation"] = elevation
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = payload
    return mock_response


def _make_hourly(
    humidity_2m: float = 75.0,
    wind_speed: float = 10.0,
    pressure: float = 1013.0,
    temp_2m: float = 6.0,
    temp_925: float = 5.0,
    temp_850: float = 8.0,
    cloud_cover_low: float = 30.0,
    # Par niveau : (rh, geo_height, dew_point_spread) — le spread n'est plus lu (Magnus) :
    # il ne sert qu'à garder les anciennes signatures de test lisibles.
    level_925: tuple = (70.0, 800, 4.0),
    level_875: tuple = (60.0, 1300, 3.5),
    level_850: tuple = (65.0, 1500, 3.0),
    level_800: tuple = (55.0, 1950, 1.0),
    level_700: tuple = (45.0, 3000, 0.5),
) -> dict:
    """Construit un dict hourly Open-Meteo minimal avec 24 valeurs et les 9 niveaux du plan."""
    temps = {
        1000: temp_925 + 5.0,
        975: temp_925 + 3.0,
        950: temp_925 + 1.5,
        925: temp_925,
        900: (temp_925 + temp_850) / 2,
        875: (temp_925 * 2 + temp_850) / 3,
        850: temp_850,
        800: temp_850 - 1,
        700: temp_850 - 3,
    }
    levels = {
        1000: (90.0, 100),
        975: (90.0, 330),
        950: (90.0, 560),
        925: level_925[:2],
        900: (68.0, 1130),
        875: level_875[:2],
        850: level_850[:2],
        800: level_800[:2],
        700: level_700[:2],
    }
    hourly: dict = {
        "relative_humidity_2m": [humidity_2m] * 24,
        "wind_speed_10m": [wind_speed] * 24,
        "surface_pressure": [pressure] * 24,
        "temperature_2m": [temp_2m] * 24,
        "cloud_cover_low": [cloud_cover_low] * 24,
        "cloud_cover": [55.0] * 24,
        "pressure_msl": [1018.0] * 24,
        "time": [f"2026-10-15T{hour:02d}:00" for hour in range(24)],
    }
    for hpa, (rh, geo_height) in levels.items():
        hourly[f"temperature_{hpa}hPa"] = [temps[hpa]] * 24
        hourly[f"relative_humidity_{hpa}hPa"] = [rh] * 24
        hourly[f"geopotential_height_{hpa}hPa"] = [geo_height] * 24
    return hourly


def _make_hourly_for_timestamps(timestamps: list[str]) -> dict:
    """Construit un payload Open-Meteo dont chaque index est identifiable par le vent."""
    hourly = {key: [values[0]] * len(timestamps) for key, values in _make_hourly().items()}
    hourly["time"] = timestamps
    hourly["wind_speed_10m"] = [float(index) for index in range(len(timestamps))]
    return hourly


def _make_week_hourly() -> dict:
    """Construit sept jours standard de données horaires avec timestamps locaux."""
    start = datetime(2026, 10, 12)
    timestamps = [
        (start + timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M") for index in range(7 * 24)
    ]
    return _make_hourly_for_timestamps(timestamps)


def _make_dst_week_timestamps(start_date: date, dst_date: date, spring: bool) -> list[str]:
    """Simule le calendrier local Open-Meteo d'une semaine contenant un changement d'heure."""
    timestamps: list[str] = []
    for offset in range(7):
        current_day = start_date + timedelta(days=offset)
        hours = list(range(24))
        if current_day == dst_date:
            if spring:
                hours = [hour for hour in hours if hour != 2]
            else:
                hours = [*range(3), 2, *range(3, 24)]
        timestamps.extend(f"{current_day.isoformat()}T{hour:02d}:00" for hour in hours)
    return timestamps


@pytest.mark.asyncio
async def test_get_forecast_retourne_weather_data() -> None:
    """get_forecast retourne un WeatherData bien construit."""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(_make_hourly()))

    provider = OpenMeteoProvider(client=mock_client)
    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert result.month == 10
    assert result.cloud_base is None
    assert 0.0 <= result.humidity <= 100.0
    assert result.wind_speed >= 0.0
    # 1000, 975 et 950 hPa sont sous le sol de la maille de test (600 m + 50 m)
    assert [lv.pressure_hpa for lv in result.pressure_levels] == [925, 900, 875, 850, 800, 700]


@pytest.mark.asyncio
async def test_get_forecast_appelle_la_bonne_url() -> None:
    """get_forecast appelle bien l'URL Open-Meteo."""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(_make_hourly()))

    provider = OpenMeteoProvider(client=mock_client)
    await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    call_args = mock_client.get.call_args
    assert "open-meteo.com" in call_args[0][0]


@pytest.mark.asyncio
async def test_modele_par_defaut_sans_parametre_models() -> None:
    """Story 12.4 : best_match (principal) ne passe pas `models`, comme avant."""
    client = _client_returning(_make_hourly())
    await OpenMeteoProvider(client=client).get_forecast(lat=45.83, lng=6.86, date="2026-10-15")
    assert "models" not in client.get.call_args.kwargs["params"]


@pytest.mark.asyncio
async def test_get_forecast_temperature_inversion() -> None:
    """temperature_850hpa est T@850hPa, temperature_925hpa est T@925hPa."""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(
        return_value=_make_mock_response(_make_hourly(temp_2m=3.0, temp_850=9.0, temp_925=4.0))
    )

    provider = OpenMeteoProvider(client=mock_client)
    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert result.temperature_2m == pytest.approx(3.0)
    assert result.temperature_850hpa == pytest.approx(9.0)
    assert result.temperature_925hpa == pytest.approx(4.0)


@pytest.mark.asyncio
async def test_get_forecast_respecte_parametre_hour() -> None:
    """Le paramètre hour détermine l'index dans les données horaires."""
    # Données différentes selon l'heure : index 9 = 30.0, index 6 = 10.0
    wind_data = [10.0] * 24
    wind_data[9] = 30.0

    hourly = _make_hourly(wind_speed=10.0)
    hourly["wind_speed_10m"] = wind_data

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(hourly))

    provider = OpenMeteoProvider(client=mock_client)
    result_h6 = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)
    result_h9 = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=9)

    assert result_h6.wind_speed == pytest.approx(10.0)
    assert result_h9.wind_speed == pytest.approx(30.0)


@pytest.mark.asyncio
async def test_get_forecast_cloud_base_skewt_nuageux() -> None:
    """Niveaux saturés à 925hPa → cloud_base à 800m (altitude du niveau 925hPa)."""
    # RH=92%, T=5 °C à 925hPa → spread 1,3 °C (Magnus) → saturation
    hourly = _make_hourly(
        level_925=(92.0, 800, 1.0),  # rh, geo_height, dew_point_spread
    )
    # Forcer dew_point à T - spread (T=5.0, spread=1.0 → dew_point=4.0)
    hourly["temperature_925hPa"] = [5.0] * 24
    hourly["relative_humidity_925hPa"] = [92.0] * 24  # Magnus : Td = 3,7 °C, spread = 1,3 °C

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(hourly))

    provider = OpenMeteoProvider(client=mock_client)
    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert result.cloud_base == 800


@pytest.mark.asyncio
async def test_get_forecast_cloud_cover_low() -> None:
    """cloud_cover_low est bien récupéré depuis les données horaires."""
    hourly = _make_hourly(cloud_cover_low=65.0)

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(hourly))

    provider = OpenMeteoProvider(client=mock_client)
    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert result.cloud_cover_low == pytest.approx(65.0)


@pytest.mark.asyncio
async def test_get_week_forecast_uses_one_http_request_and_returns_63_cells() -> None:
    """Une semaine est récupérée en une requête puis réduite aux heures utiles."""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(_make_week_hourly()))
    provider = OpenMeteoProvider(client=mock_client)
    hours = (6, 8, 10, 12, 14, 16, 18, 20, 22)

    result = await provider.get_week_forecast(
        lat=45.83,
        lng=6.86,
        start_date="2026-10-12",
        hours=hours,
    )

    assert mock_client.get.await_count == 1
    assert len(result) == 7
    assert all(set(day) == set(hours) for day in result.values())
    assert sum(len(day) for day in result.values()) == 63
    params = mock_client.get.call_args.kwargs["params"]
    assert params["start_date"] == "2026-10-12"
    assert params["end_date"] == "2026-10-18"


@pytest.mark.asyncio
async def test_get_week_forecast_uses_timestamps_after_spring_dst_transition() -> None:
    """Le jour de 23h ne décale pas les heures des jours suivants."""
    timestamps = _make_dst_week_timestamps(date(2026, 3, 28), date(2026, 3, 29), spring=True)
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(
        return_value=_make_mock_response(_make_hourly_for_timestamps(timestamps))
    )
    provider = OpenMeteoProvider(client=mock_client)

    result = await provider.get_week_forecast(45.83, 6.86, "2026-03-28", (6,))

    expected_index = timestamps.index("2026-04-03T06:00")
    assert result["2026-04-03"][6].wind_speed == pytest.approx(float(expected_index))
    assert mock_client.get.await_count == 1


@pytest.mark.asyncio
async def test_get_week_forecast_uses_timestamps_after_autumn_dst_transition() -> None:
    """Le jour de 25h ne décale pas les heures des jours suivants."""
    timestamps = _make_dst_week_timestamps(date(2026, 10, 24), date(2026, 10, 25), spring=False)
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(
        return_value=_make_mock_response(_make_hourly_for_timestamps(timestamps))
    )
    provider = OpenMeteoProvider(client=mock_client)

    result = await provider.get_week_forecast(45.83, 6.86, "2026-10-24", (6,))

    expected_index = timestamps.index("2026-10-30T06:00")
    assert result["2026-10-30"][6].wind_speed == pytest.approx(float(expected_index))
    assert mock_client.get.await_count == 1


# ── Story 11.1 : plus de valeurs par défaut silencieuses ─────────────────────

# Niveaux au-dessus du sol de la maille de test (600 m) : leurs trois variables sont critiques.
REQUIRED_FIELDS = [
    "relative_humidity_2m",
    "wind_speed_10m",
    "surface_pressure",
    "cloud_cover_low",
    *[
        f"{name}_{p}hPa"
        for p in (925, 900, 850, 800, 700)
        for name in ("temperature", "relative_humidity", "geopotential_height")
    ],
]


def _client_returning(hourly: dict, elevation: float = DEFAULT_ELEVATION) -> AsyncMock:
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(hourly, elevation))
    return mock_client


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
@pytest.mark.asyncio
async def test_champ_absent_leve_weather_data_incomplete(field: str) -> None:
    hourly = _make_hourly()
    del hourly[field]
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert error.value.field == field


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
@pytest.mark.asyncio
async def test_valeur_null_leve_weather_data_incomplete(field: str) -> None:
    hourly = _make_hourly()
    hourly[field][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == field


@pytest.mark.asyncio
async def test_tableau_trop_court_leve_weather_data_incomplete() -> None:
    hourly = _make_hourly()
    hourly["cloud_cover_low"] = [10.0] * 3
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError):
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)


@pytest.mark.asyncio
async def test_valeur_non_numerique_leve_weather_data_incomplete() -> None:
    hourly = _make_hourly()
    hourly["wind_speed_10m"][6] = "fort"
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "wind_speed_10m"


@pytest.mark.asyncio
async def test_cloud_cover_low_absent_ne_devient_pas_zero() -> None:
    """Ancien comportement : champ absent => cloud_cover_low 0.0 => verdict none."""
    hourly = _make_hourly()
    del hourly["cloud_cover_low"]
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError):
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")


@pytest.mark.asyncio
async def test_week_cellule_incomplete_devient_unavailable_les_autres_restent() -> None:
    hourly = _make_week_hourly()
    # 2026-10-14 à 12 h : index = 2 * 24 + 12
    hourly["cloud_cover_low"][2 * 24 + 12] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_week_forecast(45.83, 6.86, "2026-10-12", (10, 12, 14))

    broken = result["2026-10-14"][12]
    assert isinstance(broken, UnavailableWeather)
    assert broken.missing_field == "cloud_cover_low"
    unavailable = [
        (day, hour)
        for day, by_hour in result.items()
        for hour, cell in by_hour.items()
        if isinstance(cell, UnavailableWeather)
    ]
    assert unavailable == [("2026-10-14", 12)]
    assert isinstance(result["2026-10-14"][10], WeatherData)
    assert isinstance(result["2026-10-14"][14], WeatherData)


def _load_area_fixture() -> dict:
    import json
    from pathlib import Path

    return json.loads(
        (Path(__file__).parent / "fixtures" / "open_meteo_2026-12-06_moucherotte.json").read_text()
    )


def _area_fixture_client() -> AsyncMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = _load_area_fixture()["response"]
    return _area_client(response)


@pytest.mark.asyncio
async def test_fixture_zone_moucherotte_6_decembre_a_12h() -> None:
    """Rejeu sans réseau du relevé du 6/12/2026 à 12 h : sommet + 8 mailles, vallée saturée."""
    client = _area_fixture_client()
    provider = OpenMeteoProvider(client=client)

    area = await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-12-06", hour=12)

    assert client.get.await_count == 1
    assert len(area.points) == len(area.weather) == 9
    assert all(isinstance(w, WeatherData) for w in area.weather)
    summit, valley = area.weather[0], area.weather[2]
    assert isinstance(summit, WeatherData) and isinstance(valley, WeatherData)
    assert area.points[0].elevation_m == 1862.0
    assert min(p.elevation_m for p in area.points) == area.points[2].elevation_m == 213.0

    # Sommet : 1000 à 850 hPa sont sous la maille (1 862 m + 50 m), plus de faux niveaux
    assert [lv.pressure_hpa for lv in summit.pressure_levels] == [800, 700]
    assert summit.cloud_base is None
    assert summit.cloud_cover_low == 0.0
    assert summit.pressure == pytest.approx(824.2)  # surface_pressure : lecture V0 inchangée
    assert summit.pressure_msl == pytest.approx(1033.6)

    # Vallée (Grenoble-Claix, 213 m) : couche saturée dès 1000 hPa (294 m), 100 % de nuages bas
    assert [lv.pressure_hpa for lv in valley.pressure_levels] == list(LEVELS_STORY_11_3)
    assert valley.cloud_base == 294
    assert valley.cloud_cover_low == 100.0
    assert valley.cloud_cover == 100.0
    assert valley.pressure_msl == pytest.approx(1036.8)
    saturated = [lv.pressure_hpa for lv in valley.pressure_levels if lv.relative_humidity >= 88]
    assert saturated == [1000, 975, 950]
    assert valley.dew_point_2m is not None


@pytest.mark.asyncio
async def test_fixture_zone_moucherotte_semaine_une_journee() -> None:
    client = _area_fixture_client()
    provider = OpenMeteoProvider(client=client)

    # La fixture ne couvre que le 6/12 : les jours suivants sont indisponibles (heure absente)
    week = await provider.get_week_forecast_area(
        lat=45.147603, lng=5.639453, start_date="2026-12-06", hours=(12,)
    )

    assert all(isinstance(w, WeatherData) for w in week.cells["2026-12-06"][12])
    assert all(w == UnavailableWeather(missing_field="time") for w in week.cells["2026-12-07"][12])


def test_horodatages_absents_levent_value_error() -> None:
    with pytest.raises(ValueError):
        OpenMeteoProvider._hourly_indexes({})


def test_horodatage_null_est_ignore_sans_invalider_les_autres() -> None:
    indexes = OpenMeteoProvider._hourly_indexes(
        {"time": ["2026-10-15T05:00", None, "2026-10-15T07:00"]}
    )

    assert indexes == {("2026-10-15", 5): 0, ("2026-10-15", 7): 2}


@pytest.mark.asyncio
async def test_semaine_avec_horodatage_null_marque_seulement_sa_cellule() -> None:
    hourly = _make_week_hourly()
    hourly["time"][6] = None

    week = await _provider_for(hourly).get_week_forecast(
        lat=45.83, lng=6.86, start_date="2026-10-12", hours=(6, 7)
    )

    assert week["2026-10-12"][6] == UnavailableWeather(missing_field="time")
    assert isinstance(week["2026-10-12"][7], WeatherData)


def _provider_for(hourly: dict) -> OpenMeteoProvider:
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(hourly))
    return OpenMeteoProvider(client=mock_client)


@pytest.mark.asyncio
async def test_get_forecast_jour_passage_heure_hiver_lit_la_bonne_heure() -> None:
    """25 octobre 2026 : 02:00 existe deux fois, 06:00 est à l'index 7."""
    timestamps = _make_dst_week_timestamps(date(2026, 10, 25), date(2026, 10, 25), spring=False)
    hourly = _make_hourly_for_timestamps(timestamps[:25])

    result = await _provider_for(hourly).get_forecast(
        lat=45.83, lng=6.86, date="2026-10-25", hour=6
    )

    assert result.wind_speed == pytest.approx(7.0)


@pytest.mark.asyncio
async def test_get_forecast_jour_passage_heure_ete_lit_23h() -> None:
    """28 mars 2027 : journée de 23 h, 23:00 est à l'index 22 (plus de 503)."""
    timestamps = _make_dst_week_timestamps(date(2027, 3, 28), date(2027, 3, 28), spring=True)
    hourly = _make_hourly_for_timestamps(timestamps[:23])

    result = await _provider_for(hourly).get_forecast(
        lat=45.83, lng=6.86, date="2027-03-28", hour=23
    )

    assert result.wind_speed == pytest.approx(22.0)


@pytest.mark.asyncio
async def test_get_forecast_heure_absente_leve_weather_data_incomplete_time() -> None:
    hourly = _make_hourly()
    hourly["time"][6] = None

    with pytest.raises(WeatherDataIncompleteError) as error:
        await _provider_for(hourly).get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "time"


@pytest.mark.parametrize("mode", ["absent", "null"])
@pytest.mark.asyncio
async def test_temperature_2m_absente_leve_weather_data_incomplete(mode: str) -> None:
    """Story 11.4 : temperature_2m est critique (indicateur d'inversion, brouillard au sol)."""
    hourly = _make_hourly()
    if mode == "absent":
        del hourly["temperature_2m"]
    else:
        hourly["temperature_2m"][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "temperature_2m"


@pytest.mark.asyncio
async def test_week_temperature_2m_nulle_rend_seulement_la_cellule_indisponible() -> None:
    hourly = _make_week_hourly()
    hourly["temperature_2m"][2 * 24 + 12] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_week_forecast(
        lat=45.83, lng=6.86, start_date="2026-10-12", hours=(6, 12)
    )

    assert result["2026-10-14"][12] == UnavailableWeather(missing_field="temperature_2m")
    assert isinstance(result["2026-10-14"][6], WeatherData)


@pytest.mark.asyncio
async def test_week_horodatage_manquant_rend_seulement_la_cellule_indisponible() -> None:
    hourly = _make_week_hourly()
    # L'horodatage de 2026-10-14 à 12 h devient 13 h : la clé 12 h disparaît.
    hourly["time"][2 * 24 + 12] = "2026-10-14T13:00"
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_week_forecast(
        lat=45.83, lng=6.86, start_date="2026-10-12", hours=(6, 12)
    )

    assert result["2026-10-14"][12] == UnavailableWeather(missing_field="time")
    assert isinstance(result["2026-10-14"][6], WeatherData)
    assert isinstance(result["2026-10-13"][12], WeatherData)


# ── Story 11.3 : niveaux bas, filtre du relief, Magnus, champs de surface ─────

LEVELS_STORY_11_3 = (1000, 975, 950, 925, 900, 850, 800, 700)


def _hourly_with_ground(
    ground_levels: dict[int, tuple[float, float, float]],
) -> dict:
    """Profil complet de 24 h ; `ground_levels` remplace (altitude, T, RH) par niveau."""
    hourly = _make_hourly()
    for hpa, (altitude, temp, rh) in ground_levels.items():
        hourly[f"geopotential_height_{hpa}hPa"] = [altitude] * 24
        hourly[f"temperature_{hpa}hPa"] = [temp] * 24
        hourly[f"relative_humidity_{hpa}hPa"] = [rh] * 24
    return hourly


def test_variables_demandees_neuf_niveaux_sans_point_de_rosee_par_niveau() -> None:
    names = OpenMeteoProvider._hourly_variables().split(",")

    for hpa in PRESSURE_LEVELS:
        for name in ("temperature", "relative_humidity", "geopotential_height"):
            assert f"{name}_{hpa}hPa" in names
        # Magnus remplace dew_point_{p}hPa : pas de point de rosée par niveau.
        assert f"dew_point_{hpa}hPa" not in names
    for name in ("pressure_msl", "cloud_cover", "cloud_cover_low", "surface_pressure"):
        assert name in names
    assert OPTIONAL_PRESSURE_LEVELS == frozenset({875})
    assert len(names) == len(set(names)) == 34


def test_reponse_avec_875_place_entre_900_et_850() -> None:
    hourly = _make_hourly()
    result = OpenMeteoProvider._weather_from_hourly(hourly, "2026-10-15", 6, 600.0)

    assert [lv.pressure_hpa for lv in result.pressure_levels] == [925, 900, 875, 850, 800, 700]


def test_reponse_sans_variables_875_valide_sans_875() -> None:
    hourly = _make_hourly()
    for name in (
        "geopotential_height_875hPa",
        "temperature_875hPa",
        "relative_humidity_875hPa",
    ):
        del hourly[name]

    result = OpenMeteoProvider._weather_from_hourly(hourly, "2026-10-15", 6, 600.0)

    assert 875 not in [lv.pressure_hpa for lv in result.pressure_levels]


@pytest.mark.parametrize("invalid", [None, "invalide", 140.0, float("nan")])
def test_875_invalide_est_ecarte_sans_exception(invalid: object) -> None:
    hourly = _make_hourly()
    hourly["relative_humidity_875hPa"][6] = invalid

    result = OpenMeteoProvider._weather_from_hourly(hourly, "2026-10-15", 6, 600.0)

    assert 875 not in [lv.pressure_hpa for lv in result.pressure_levels]


def test_875_hors_tableau_est_ecarte_sans_exception() -> None:
    hourly = _make_hourly()
    hourly["temperature_875hPa"] = [8.0] * 3

    result = OpenMeteoProvider._weather_from_hourly(hourly, "2026-10-15", 6, 600.0)

    assert 875 not in [lv.pressure_hpa for lv in result.pressure_levels]


def test_875_souterrain_est_ecarte() -> None:
    hourly = _make_hourly(level_875=(60.0, 620, 3.5))

    result = OpenMeteoProvider._weather_from_hourly(hourly, "2026-10-15", 6, 600.0)

    assert 875 not in [lv.pressure_hpa for lv in result.pressure_levels]


@pytest.mark.asyncio
async def test_niveaux_sous_le_sol_ecartes_et_cloud_base_ignore_leur_saturation() -> None:
    """Maille à 1 862 m : 925 et 850 hPa (enterrés) saturés ne donnent pas de base de nuage."""
    hourly = _hourly_with_ground(
        {
            1000: (272.0, 10.9, 99.0),
            975: (481.0, 9.6, 99.0),
            950: (696.0, 8.0, 99.0),
            925: (916.0, 7.3, 99.0),
            900: (1141.0, 6.6, 99.0),
            850: (1607.0, 5.3, 99.0),
            800: (2060.0, 2.0, 60.0),
            700: (3050.0, -5.0, 40.0),
        }
    )
    provider = OpenMeteoProvider(client=_client_returning(hourly, elevation=1862.0))

    result = await provider.get_forecast(lat=45.1476, lng=5.6395, date="2026-10-15")

    assert [lv.pressure_hpa for lv in result.pressure_levels] == [800, 700]
    assert result.cloud_base is None


@pytest.mark.asyncio
async def test_niveau_juste_au_dessus_de_la_marge_est_conserve() -> None:
    hourly = _hourly_with_ground({800: (1912.0, 2.0, 60.0), 850: (1911.0, 5.0, 60.0)})
    provider = OpenMeteoProvider(client=_client_returning(hourly, elevation=1862.0))

    result = await provider.get_forecast(lat=45.1476, lng=5.6395, date="2026-10-15")

    assert [lv.pressure_hpa for lv in result.pressure_levels] == [800, 700]


@pytest.mark.asyncio
async def test_niveau_bas_sature_au_dessus_du_sol_donne_la_base_de_nuage() -> None:
    """Vallée à 215 m : 1000 hPa (294 m, HR 93 %, T - Td = 1 °C) est le premier niveau saturé."""
    hourly = _hourly_with_ground(
        {
            1000: (294.0, 3.8, 93.0),
            975: (497.0, 2.2, 97.0),
            950: (707.0, 0.8, 99.0),
            925: (924.0, 1.9, 73.0),
        }
    )
    provider = OpenMeteoProvider(client=_client_returning(hourly, elevation=215.0))

    result = await provider.get_forecast(lat=45.18, lng=5.72, date="2026-10-15")

    assert result.cloud_base == 294  # 1000 hPa est déjà saturé (HR 93 %, T - Td = 1,0 °C)
    assert [lv.pressure_hpa for lv in result.pressure_levels][:3] == [1000, 975, 950]


@pytest.mark.parametrize("field", ["temperature", "relative_humidity"])
@pytest.mark.asyncio
async def test_variable_nulle_sur_un_niveau_souterrain_n_est_pas_une_donnee_manquante(
    field: str,
) -> None:
    hourly = _make_hourly()
    hourly[f"{field}_1000hPa"][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert 1000 not in [lv.pressure_hpa for lv in result.pressure_levels]


@pytest.mark.asyncio
async def test_altitude_manquante_sur_un_niveau_bas_reste_critique() -> None:
    """Sans altitude, impossible de savoir si le niveau est souterrain : on ne devine pas."""
    hourly = _make_hourly()
    hourly["geopotential_height_975hPa"][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "geopotential_height_975hPa"


@pytest.mark.asyncio
async def test_temperatures_925_et_850_restent_critiques_meme_sous_le_sol() -> None:
    """La formule (inchangée en 11.3) lit encore T850 et T925 : leur absence reste bloquante."""
    hourly = _make_hourly()
    hourly["temperature_925hPa"][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly, elevation=1862.0))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.1476, lng=5.6395, date="2026-10-15", hour=6)

    assert error.value.field == "temperature_925hPa"


@pytest.mark.parametrize("elevation", [None, "haut", True])
@pytest.mark.asyncio
async def test_elevation_absente_ou_invalide_leve_weather_data_incomplete(
    elevation: object,
) -> None:
    mock_response = _make_mock_response(_make_hourly(), elevation=None)
    if elevation is not None:
        mock_response.json.return_value["elevation"] = elevation
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=mock_response)
    provider = OpenMeteoProvider(client=mock_client)

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert error.value.field == "elevation"


@pytest.mark.asyncio
async def test_humidite_de_niveau_hors_plage_leve_weather_data_incomplete() -> None:
    hourly = _make_hourly()
    hourly["relative_humidity_925hPa"][6] = 140.0
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "relative_humidity_925hPa"


@pytest.mark.asyncio
async def test_champs_de_surface_11_3_et_point_de_rosee_2m() -> None:
    hourly = _make_hourly(humidity_2m=80.0, temp_2m=10.0)
    hourly["pressure_msl"] = [1033.4] * 24
    hourly["cloud_cover"] = [93.0] * 24
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15")

    assert result.pressure_msl == pytest.approx(1033.4)
    assert result.cloud_cover == pytest.approx(93.0)
    # Magnus : T 10 °C, HR 80 % => Td 6,7 °C
    assert result.dew_point_2m == pytest.approx(6.7, abs=0.1)
    # surface_pressure reste la pression lue par la formule (V0, inchangée en 11.3)
    assert result.pressure == pytest.approx(1013.0)


@pytest.mark.asyncio
async def test_pression_msl_absente_leve_weather_data_incomplete() -> None:
    """Story 11.4 : pressure_msl est critique (composante pression lue en vallée)."""
    hourly = _make_hourly()
    del hourly["pressure_msl"]
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "pressure_msl"


@pytest.mark.asyncio
async def test_cloud_cover_total_absent_vaut_none_sans_rendre_la_cellule_indisponible() -> None:
    """Seul champ facultatif : la couverture totale est informative, jamais lue par le score."""
    hourly = _make_hourly()
    hourly["cloud_cover"][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert result.cloud_cover is None
    assert result.dew_point_2m is not None


@pytest.mark.asyncio
async def test_point_de_rosee_2m_egal_a_la_temperature_a_saturation() -> None:
    hourly = _make_hourly(humidity_2m=100.0)
    hourly["relative_humidity_2m"][6] = 100.0
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert result.dew_point_2m == pytest.approx(6.0, abs=0.01)


@pytest.mark.asyncio
async def test_humidite_2m_hors_plage_leve_weather_data_incomplete() -> None:
    """Pas de point de rosée sans humidité valide : plus de None silencieux (story 11.4)."""
    hourly = _make_hourly()
    hourly["relative_humidity_2m"][6] = 120.0
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert error.value.field == "relative_humidity_2m"


# ── Story 11.3 : appel de zone (sommet + anneau de 8 points, un seul appel) ───


def _area_response(hourlies: list[dict], elevations: list[float] | None = None) -> MagicMock:
    elevations = elevations or [1862.0] + [900.0] * (len(hourlies) - 1)
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = [
        {"elevation": elevation, "hourly": hourly}
        for elevation, hourly in zip(elevations, hourlies, strict=True)
    ]
    return mock_response


def _area_client(response: MagicMock) -> AsyncMock:
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=response)
    return mock_client


@pytest.mark.asyncio
async def test_get_forecast_area_un_seul_appel_neuf_coordonnees() -> None:
    hourlies = [_make_hourly() for _ in range(9)]
    elevations = [1862.0, 1500.0, 1200.0, 215.0, 244.0, 800.0, 900.0, 1100.0, 1300.0]
    client = _area_client(_area_response(hourlies, elevations))
    provider = OpenMeteoProvider(client=client)

    area = await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=12)

    assert client.get.await_count == 1
    params = client.get.call_args.kwargs["params"]
    latitudes = params["latitude"].split(",")
    longitudes = params["longitude"].split(",")
    assert len(latitudes) == len(longitudes) == 9
    assert (latitudes[0], longitudes[0]) == ("45.147603", "5.639453")
    assert params["start_date"] == params["end_date"] == "2026-10-15"
    assert len(area.points) == len(area.weather) == 9
    assert [p.elevation_m for p in area.points] == elevations
    assert (area.points[0].lat, area.points[0].lng) == (45.147603, 5.639453)
    # le premier point de l'anneau est au nord : même longitude, latitude plus haute
    assert area.points[1].lat > 45.147603
    assert all(isinstance(w, WeatherData) for w in area.weather)


@pytest.mark.asyncio
async def test_get_low_cloud_cover_un_seul_appel_et_une_seule_variable() -> None:
    client = _area_client(
        _area_response([_make_hourly(cloud_cover_low=65.0), _make_hourly(cloud_cover_low=75.0)])
    )
    provider = OpenMeteoProvider(client=client)
    points = [
        AreaPoint(lat=45.1476, lng=5.6395, elevation_m=1862.0),
        AreaPoint(lat=45.2, lng=5.6, elevation_m=500.0),
    ]

    result = await provider.get_low_cloud_cover(points, "2026-10-15", "2026-10-15", (12,))

    assert result == {"2026-10-15": {12: [65.0, 75.0]}}
    assert client.get.await_count == 1
    params = client.get.call_args.kwargs["params"]
    assert params["hourly"] == "cloud_cover_low"
    assert params["latitude"] == "45.1476,45.2"


@pytest.mark.asyncio
async def test_get_low_cloud_cover_cellule_indisponible() -> None:
    hourly = _make_hourly(cloud_cover_low=65.0)
    hourly["cloud_cover_low"][12] = None
    client = _area_client(_area_response([hourly]))
    provider = OpenMeteoProvider(client=client)
    point = AreaPoint(lat=45.1476, lng=5.6395, elevation_m=1862.0)

    result = await provider.get_low_cloud_cover([point], "2026-10-15", "2026-10-15", (12,))

    assert result["2026-10-15"][12] == [UnavailableWeather("cloud_cover_low")]


@pytest.mark.asyncio
async def test_get_forecast_area_filtre_les_niveaux_avec_l_altitude_de_chaque_maille() -> None:
    hourlies = [_make_hourly() for _ in range(9)]
    elevations = [1862.0] + [20.0] * 8
    provider = OpenMeteoProvider(client=_area_client(_area_response(hourlies, elevations)))

    area = await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)

    summit, valley = area.weather[0], area.weather[1]
    assert isinstance(summit, WeatherData) and isinstance(valley, WeatherData)
    assert [lv.pressure_hpa for lv in summit.pressure_levels] == [800, 700]
    assert len(valley.pressure_levels) == 9


@pytest.mark.asyncio
async def test_get_forecast_area_maille_incomplete_devient_unavailable_sans_casser_les_autres() -> (
    None
):
    hourlies = [_make_hourly() for _ in range(9)]
    hourlies[3]["cloud_cover_low"][6] = None
    provider = OpenMeteoProvider(client=_area_client(_area_response(hourlies)))

    area = await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)

    assert area.weather[3] == UnavailableWeather(missing_field="cloud_cover_low")
    assert sum(isinstance(w, WeatherData) for w in area.weather) == 8


@pytest.mark.asyncio
async def test_get_forecast_area_maille_d_anneau_sans_altitude_est_ecartee() -> None:
    elevations = [1862.0, 1500.0, 1200.0, 215.0, 244.0, 800.0, 900.0, 1100.0, 1300.0]
    response = _area_response([_make_hourly() for _ in range(9)], elevations)
    response.json.return_value[3]["elevation"] = None
    provider = OpenMeteoProvider(client=_area_client(response))

    area = await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)

    # La maille 3 n'est plus candidate à la vallée ; les huit autres restent alignées.
    assert len(area.points) == len(area.weather) == 8
    assert [p.elevation_m for p in area.points] == [
        1862.0,
        1500.0,
        1200.0,
        244.0,
        800.0,
        900.0,
        1100.0,
        1300.0,
    ]
    assert all(isinstance(w, WeatherData) for w in area.weather)


@pytest.mark.asyncio
async def test_get_forecast_area_sommet_sans_altitude_leve_weather_data_incomplete() -> None:
    response = _area_response([_make_hourly() for _ in range(9)])
    response.json.return_value[0].pop("elevation")
    provider = OpenMeteoProvider(client=_area_client(response))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)

    # Sans altitude du sommet, ses niveaux ne peuvent pas être filtrés : la zone échoue.
    assert error.value.field == "elevation"


@pytest.mark.asyncio
async def test_get_week_forecast_area_maille_d_anneau_sans_altitude_est_ecartee() -> None:
    response = _area_response([_make_hourly() for _ in range(9)])
    response.json.return_value[5]["elevation"] = "inconnue"
    provider = OpenMeteoProvider(client=_area_client(response))

    area = await provider.get_week_forecast_area(
        lat=45.147603, lng=5.639453, start_date="2026-10-15", hours=(6,)
    )

    assert len(area.points) == 8
    assert all(len(cells) == 8 for by_hour in area.cells.values() for cells in by_hour.values())


@pytest.mark.asyncio
async def test_get_forecast_area_heure_absente_marque_les_mailles_indisponibles() -> None:
    provider = OpenMeteoProvider(
        client=_area_client(_area_response([_make_hourly() for _ in range(9)]))
    )

    area = await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-16", hour=6)

    assert all(w == UnavailableWeather(missing_field="time") for w in area.weather)


@pytest.mark.parametrize("payload", [{"elevation": 1.0, "hourly": {}}, [{"elevation": 1.0}]])
@pytest.mark.asyncio
async def test_get_forecast_area_reponse_mal_formee_leve_value_error(payload: object) -> None:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    provider = OpenMeteoProvider(client=_area_client(response))

    with pytest.raises(ValueError):
        await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)


@pytest.mark.asyncio
async def test_get_forecast_area_nombre_de_mailles_inattendu_leve_value_error() -> None:
    provider = OpenMeteoProvider(
        client=_area_client(_area_response([_make_hourly() for _ in range(5)]))
    )

    with pytest.raises(ValueError):
        await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)


@pytest.mark.asyncio
async def test_get_forecast_area_maille_sans_bloc_hourly_leve_value_error() -> None:
    response = _area_response([_make_hourly() for _ in range(9)])
    del response.json.return_value[4]["hourly"]
    provider = OpenMeteoProvider(client=_area_client(response))

    with pytest.raises(ValueError, match="hourly"):
        await provider.get_forecast_area(lat=45.147603, lng=5.639453, date="2026-10-15", hour=6)


@pytest.mark.asyncio
async def test_get_week_forecast_area_un_appel_63_cellules_par_maille() -> None:
    hourlies = [_make_week_hourly() for _ in range(9)]
    client = _area_client(_area_response(hourlies))
    provider = OpenMeteoProvider(client=client)
    hours = (6, 8, 10, 12, 14, 16, 18, 20, 22)

    week = await provider.get_week_forecast_area(
        lat=45.147603, lng=5.639453, start_date="2026-10-12", hours=hours
    )

    assert client.get.await_count == 1
    params = client.get.call_args.kwargs["params"]
    assert params["start_date"] == "2026-10-12"
    assert params["end_date"] == "2026-10-18"
    assert len(params["latitude"].split(",")) == 9
    assert len(week.points) == 9
    assert sum(len(by_hour) for by_hour in week.cells.values()) == 63
    assert all(len(cell) == 9 for by_hour in week.cells.values() for cell in by_hour.values())


@pytest.mark.asyncio
async def test_get_week_forecast_area_cellule_incomplete_n_invalide_pas_la_semaine() -> None:
    hourlies = [_make_week_hourly() for _ in range(9)]
    hourlies[0]["cloud_cover_low"][2 * 24 + 12] = None
    provider = OpenMeteoProvider(client=_area_client(_area_response(hourlies)))

    week = await provider.get_week_forecast_area(
        lat=45.147603, lng=5.639453, start_date="2026-10-12", hours=(10, 12)
    )

    cell = week.cells["2026-10-14"][12]
    assert cell[0] == UnavailableWeather(missing_field="cloud_cover_low")
    assert all(isinstance(w, WeatherData) for w in cell[1:])
    assert all(isinstance(w, WeatherData) for w in week.cells["2026-10-14"][10])


@pytest.mark.asyncio
async def test_get_week_forecast_area_heure_absente_est_indisponible() -> None:
    hourlies = [_make_week_hourly() for _ in range(9)]
    hourlies[4]["time"][6] = None
    provider = OpenMeteoProvider(client=_area_client(_area_response(hourlies)))

    week = await provider.get_week_forecast_area(
        lat=45.147603, lng=5.639453, start_date="2026-10-12", hours=(6,)
    )

    assert week.cells["2026-10-12"][6][4] == UnavailableWeather(missing_field="time")
    assert isinstance(week.cells["2026-10-12"][6][0], WeatherData)


def test_corps_de_requete_simple_reste_un_seul_couple_de_coordonnees() -> None:
    """Le chemin sommet seul ne passe pas en mode multi-coordonnées."""
    client = _client_returning(_make_hourly())
    provider = OpenMeteoProvider(client=client)

    import asyncio

    asyncio.run(provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15"))

    params = client.get.call_args.kwargs["params"]
    assert params["latitude"] == "45.83"
    assert params["longitude"] == "6.86"


# ── Story 11.4 : paire sommet + vallée connue (2 points au lieu de 9) ─────────

SUMMIT_LAT, SUMMIT_LNG = 45.147603, 5.639453
KNOWN_VALLEY = AreaPoint(lat=45.2, lng=5.7, elevation_m=213.0)


@pytest.mark.asyncio
async def test_get_forecast_area_avec_vallee_connue_interroge_deux_points() -> None:
    hourlies = [_make_hourly(), _make_hourly()]
    client = _area_client(_area_response(hourlies, [1862.0, 213.0]))
    provider = OpenMeteoProvider(client=client)

    area = await provider.get_forecast_area(
        lat=SUMMIT_LAT, lng=SUMMIT_LNG, date="2026-10-15", hour=12, valley=KNOWN_VALLEY
    )

    assert client.get.await_count == 1
    params = client.get.call_args.kwargs["params"]
    assert params["latitude"].split(",") == ["45.147603", "45.2"]
    assert params["longitude"].split(",") == ["5.639453", "5.7"]
    assert [(p.lat, p.lng, p.elevation_m) for p in area.points] == [
        (SUMMIT_LAT, SUMMIT_LNG, 1862.0),
        (45.2, 5.7, 213.0),
    ]
    assert len(area.weather) == 2


@pytest.mark.asyncio
async def test_get_forecast_area_vallee_egale_au_sommet_demande_un_point_et_le_duplique() -> None:
    """Le sommet est sa propre vallée : un seul point demandé, lu aux indices 0 et 1."""
    summit_as_valley = AreaPoint(lat=SUMMIT_LAT, lng=SUMMIT_LNG, elevation_m=1862.0)
    client = _client_returning(_make_hourly(), elevation=1862.0)
    provider = OpenMeteoProvider(client=client)

    area = await provider.get_forecast_area(
        lat=SUMMIT_LAT, lng=SUMMIT_LNG, date="2026-10-15", hour=12, valley=summit_as_valley
    )

    params = client.get.call_args.kwargs["params"]
    assert params["latitude"] == "45.147603"
    assert len(area.points) == len(area.weather) == 2
    assert area.points[0] == area.points[1]
    assert area.weather[0] == area.weather[1]


@pytest.mark.asyncio
async def test_get_forecast_area_vallee_connue_sans_altitude_leve_weather_data_incomplete() -> None:
    """En mode paire, aucune maille n'est écartée : la vallée est déjà choisie."""
    response = _area_response([_make_hourly(), _make_hourly()], [1862.0, 213.0])
    response.json.return_value[1]["elevation"] = None
    provider = OpenMeteoProvider(client=_area_client(response))

    with pytest.raises(WeatherDataIncompleteError) as error:
        await provider.get_forecast_area(
            lat=SUMMIT_LAT, lng=SUMMIT_LNG, date="2026-10-15", hour=12, valley=KNOWN_VALLEY
        )

    assert error.value.field == "elevation"


@pytest.mark.asyncio
async def test_get_week_forecast_area_avec_vallee_connue_interroge_deux_points() -> None:
    hourly = _make_week_hourly()
    client = _area_client(_area_response([hourly, hourly], [1862.0, 213.0]))
    provider = OpenMeteoProvider(client=client)

    area = await provider.get_week_forecast_area(
        lat=SUMMIT_LAT,
        lng=SUMMIT_LNG,
        start_date="2026-10-12",
        hours=(6, 12),
        valley=KNOWN_VALLEY,
    )

    assert client.get.await_count == 1
    assert len(client.get.call_args.kwargs["params"]["latitude"].split(",")) == 2
    assert len(area.points) == 2
    assert all(len(cells) == 2 for by_hour in area.cells.values() for cells in by_hour.values())
    assert len(area.cells) == 7
