"""Fabriques de météo et de score partagées par les tests (story 11.4)."""

from dataclasses import replace

from app.domain.cloud_layer import LowLayer
from app.domain.score import ScoreResult, _score_from_layer
from app.domain.weather_types import AreaPoint, PressureLevelData, WeatherData, ZoneForecast


def make_weather(
    *,
    cloud_base: int | None = 1000,
    humidity: float = 85.0,
    wind_speed: float = 10.0,
    temperature_2m: float = 10.0,
    temperature_925hpa: float = 5.0,
    temperature_850hpa: float = 8.0,
    pressure: float = 1018.0,
    pressure_msl: float | None = None,
    dew_point_2m: float = 8.0,
    cloud_cover_low: float = 70.0,
    month: int = 3,
    pressure_levels: list[PressureLevelData] | None = None,
) -> WeatherData:
    """Météo complète ; `pressure_msl` suit `pressure` quand il n'est pas précisé."""
    return WeatherData(
        cloud_base=cloud_base,
        humidity=humidity,
        wind_speed=wind_speed,
        temperature_2m=temperature_2m,
        temperature_850hpa=temperature_850hpa,
        temperature_925hpa=temperature_925hpa,
        pressure=pressure,
        pressure_msl=pressure if pressure_msl is None else pressure_msl,
        dew_point_2m=dew_point_2m,
        cloud_cover_low=cloud_cover_low,
        month=month,
        pressure_levels=pressure_levels or [],
    )


def v0_score(weather: WeatherData, peak_altitude: int) -> ScoreResult:
    """Score V0 rejoué sur la formule V1 : couche d'épaisseur nulle à `cloud_base`.

    Mapping de la table de non-régression : base = haut de couche = cloud_base, inversion =
    T850 - T925, humidité/vent/pression/nuages bas de la « vallée » = `weather`, nuages bas du
    sommet = 0 %, indicateur de vallée neutre (entre 0 et 3 °C). Seule la formule d'émergence
    et le cœur du score sont exercés, pas la détection de couche.
    """
    layer = (
        None
        if weather.cloud_base is None
        else LowLayer(
            kind="levels",
            base_m=weather.cloud_base,
            top_m=weather.cloud_base,
            inversion_c=weather.temperature_850hpa - weather.temperature_925hpa,
        )
    )
    return _score_from_layer(layer, 0.0, weather, 1.0, peak_altitude)


def zone_of(weather: WeatherData) -> ZoneForecast:
    """Zone dont la vallée porte `weather` et dont le sommet est dégagé (0 % de nuages bas)."""
    return ZoneForecast(
        summit_point=AreaPoint(lat=45.83, lng=6.86, elevation_m=1500.0),
        valley_point=AreaPoint(lat=45.9, lng=6.9, elevation_m=600.0),
        summit=replace(weather, cloud_cover_low=0.0),
        valley=weather,
    )
