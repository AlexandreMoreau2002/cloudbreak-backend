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
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
)
from app.services.weather_providers.open_meteo import (
    OpenMeteoProvider,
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


def _make_mock_response(hourly: dict) -> MagicMock:
    """Crée un mock de réponse httpx."""
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = {"hourly": hourly}
    return mock_response


def _make_hourly(
    humidity_2m: float = 75.0,
    wind_speed: float = 10.0,
    pressure: float = 1013.0,
    temp_2m: float = 6.0,
    temp_925: float = 5.0,
    temp_850: float = 8.0,
    cloud_cover_low: float = 30.0,
    # Par niveau : (rh, geo_height, dew_point)
    level_925: tuple = (70.0, 800, 4.0),
    level_850: tuple = (65.0, 1500, 3.0),
    level_800: tuple = (55.0, 1950, 1.0),
    level_700: tuple = (45.0, 3000, 0.5),
) -> dict:
    """Construit un dict hourly Open-Meteo minimal avec 24 valeurs."""
    hourly: dict = {
        "relative_humidity_2m": [humidity_2m] * 24,
        "wind_speed_10m": [wind_speed] * 24,
        "surface_pressure": [pressure] * 24,
        "temperature_2m": [temp_2m] * 24,
        "cloud_cover_low": [cloud_cover_low] * 24,
        "temperature_925hPa": [temp_925] * 24,
        "temperature_850hPa": [temp_850] * 24,
        "temperature_800hPa": [temp_850 - 1] * 24,
        "temperature_700hPa": [temp_850 - 3] * 24,
        "relative_humidity_925hPa": [level_925[0]] * 24,
        "relative_humidity_850hPa": [level_850[0]] * 24,
        "relative_humidity_800hPa": [level_800[0]] * 24,
        "relative_humidity_700hPa": [level_700[0]] * 24,
        "geopotential_height_925hPa": [level_925[1]] * 24,
        "geopotential_height_850hPa": [level_850[1]] * 24,
        "geopotential_height_800hPa": [level_800[1]] * 24,
        "geopotential_height_700hPa": [level_700[1]] * 24,
        "dew_point_925hPa": [temp_925 - level_925[2]] * 24,
        "dew_point_850hPa": [temp_850 - level_850[2]] * 24,
        "dew_point_800hPa": [(temp_850 - 1) - level_800[2]] * 24,
        "dew_point_700hPa": [(temp_850 - 3) - level_700[2]] * 24,
        "time": [f"2026-10-15T{hour:02d}:00" for hour in range(24)],
    }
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
    assert len(result.pressure_levels) == 4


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
    # RH=92%, spread=1°C à 925hPa → saturation
    hourly = _make_hourly(
        level_925=(92.0, 800, 1.0),  # rh, geo_height, dew_point_spread
    )
    # Forcer dew_point à T - spread (T=5.0, spread=1.0 → dew_point=4.0)
    hourly["temperature_925hPa"] = [5.0] * 24
    hourly["dew_point_925hPa"] = [4.0] * 24  # spread = 5.0 - 4.0 = 1.0
    hourly["relative_humidity_925hPa"] = [92.0] * 24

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

REQUIRED_FIELDS = [
    "relative_humidity_2m",
    "wind_speed_10m",
    "surface_pressure",
    "cloud_cover_low",
    *[
        f"{name}_{p}hPa"
        for p in (925, 850, 800, 700)
        for name in (
            "temperature",
            "relative_humidity",
            "geopotential_height",
            "dew_point",
        )
    ],
]


def _client_returning(hourly: dict) -> AsyncMock:
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=_make_mock_response(hourly))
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


def test_fixture_moucherotte_6_decembre_sans_valeur_par_defaut() -> None:
    """Rejeu sans réseau du relevé du 6/12/2026 à 12 h : donnée complète, aucune sentinelle."""
    import json
    from pathlib import Path

    raw = json.loads(
        (Path(__file__).parent / "fixtures" / "moucherotte_2026-12-06.json").read_text()
    )
    forecast = next(
        f for f in raw["forecasts"] if f["site"] == "sommet" and "exact" in f["request_type"]
    )
    hourly = forecast["hourly"]

    cell = OpenMeteoProvider._weather_from_hourly(
        hourly, "2026-12-06", hourly["time"].index("2026-12-06T12:00")
    )

    assert cell.cloud_cover_low == 0.0
    assert cell.cloud_base is None
    assert cell.pressure == pytest.approx(824.1)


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
async def test_temperature_2m_absente_ne_rend_pas_la_cellule_indisponible(mode: str) -> None:
    """temperature_2m n'entre pas dans le calcul : son absence n'invalide rien."""
    hourly = _make_hourly()
    if mode == "absent":
        del hourly["temperature_2m"]
    else:
        hourly["temperature_2m"][6] = None
    provider = OpenMeteoProvider(client=_client_returning(hourly))

    result = await provider.get_forecast(lat=45.83, lng=6.86, date="2026-10-15", hour=6)

    assert result.temperature_2m is None
    assert result.humidity == pytest.approx(75.0)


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
