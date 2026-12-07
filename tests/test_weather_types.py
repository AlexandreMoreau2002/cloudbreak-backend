from app.domain.weather_types import (
    PressureLevelData,
    UnavailableWeather,
    WeatherData,
    WeatherDataIncompleteError,
)


def test_weather_data_accepts_pressure_levels() -> None:
    level = PressureLevelData(
        pressure_hpa=925,
        altitude_m=800,
        temperature_c=4.0,
        relative_humidity=91.0,
        dew_point_spread=1.2,
    )
    weather = WeatherData(
        cloud_base=900,
        humidity=88.0,
        wind_speed=12.0,
        temperature_2m=7.0,
        temperature_850hpa=6.0,
        temperature_925hpa=3.0,
        pressure=1021.0,
        pressure_msl=1021.0,
        dew_point_2m=5.0,
        cloud_cover_low=70.0,
        month=3,
        pressure_levels=[level],
    )

    assert weather.pressure_levels == [level]
    assert weather.cloud_cover_low == 70.0


def test_weather_data_accepts_missing_cloud_base() -> None:
    weather = WeatherData(
        cloud_base=None,
        humidity=70.0,
        wind_speed=5.0,
        temperature_2m=2.0,
        temperature_850hpa=5.0,
        temperature_925hpa=7.0,
        pressure=1020.0,
        pressure_msl=1020.0,
        dew_point_2m=-1.0,
        cloud_cover_low=0.0,
        month=12,
    )

    assert weather.cloud_base is None


def test_weather_data_incomplete_error_carries_the_field_name() -> None:
    error = WeatherDataIncompleteError("cloud_cover_low")

    assert error.field == "cloud_cover_low"
    assert "cloud_cover_low" in str(error)


def test_unavailable_weather_keeps_the_missing_field() -> None:
    assert UnavailableWeather(missing_field="wind_speed_10m").missing_field == "wind_speed_10m"
