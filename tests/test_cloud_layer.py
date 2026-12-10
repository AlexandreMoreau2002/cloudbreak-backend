import pytest

from app.domain.cloud_layer import (
    EMERGENCE_MARGIN_M,
    LowLayer,
    detect_low_layer,
    is_saturated,
    profile_at,
    summit_emerges,
)
from app.domain.weather_types import PressureLevelData, WeatherData


def level(pressure: int, altitude: int, temp: float, rh: float, spread: float) -> PressureLevelData:
    return PressureLevelData(
        pressure_hpa=pressure,
        altitude_m=altitude,
        temperature_c=temp,
        relative_humidity=rh,
        dew_point_spread=spread,
    )


def sat(pressure: int, altitude: int, temp: float) -> PressureLevelData:
    return level(pressure, altitude, temp, 97.0, 0.4)


def dry(pressure: int, altitude: int, temp: float) -> PressureLevelData:
    return level(pressure, altitude, temp, 60.0, 8.0)


def valley(
    levels: list[PressureLevelData],
    *,
    humidity: float = 85.0,
    wind_speed: float = 5.0,
    temperature_2m: float = 5.0,
    dew_point_2m: float = 2.0,
    temperature_850hpa: float = 5.0,
) -> WeatherData:
    return WeatherData(
        cloud_base=None,
        humidity=humidity,
        wind_speed=wind_speed,
        temperature_2m=temperature_2m,
        temperature_850hpa=temperature_850hpa,
        temperature_925hpa=4.0,
        pressure=990.0,
        pressure_msl=1020.0,
        dew_point_2m=dew_point_2m,
        cloud_cover_low=100.0,
        month=12,
        pressure_levels=levels,
    )


class TestIsSaturated:
    def test_saturated_when_humid_and_spread_small(self) -> None:
        assert is_saturated(level(950, 600, 1.0, 88.0, 1.99))

    def test_not_saturated_when_humidity_below_threshold(self) -> None:
        assert not is_saturated(level(950, 600, 1.0, 87.9, 0.5))

    def test_not_saturated_when_spread_at_threshold(self) -> None:
        assert not is_saturated(level(950, 600, 1.0, 95.0, 2.0))


class TestDetectLowLayer:
    def test_thin_valley_layer_with_inversion_above(self) -> None:
        """Profil du 6/12/2026 12 h : 1000/975/950 saturés, 925 sec, 850 hPa plus chaud."""
        weather = valley(
            [
                sat(1000, 294, 2.0),
                sat(975, 500, 1.0),
                sat(950, 708, 0.7),
                dry(925, 925, 3.0),
                dry(900, 1130, 4.5),
                dry(850, 1500, 5.1),
            ],
            temperature_850hpa=5.1,
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert layer.kind == "levels"
        assert layer.base_m == 294
        assert layer.top_m == 754
        assert layer.inversion_c == pytest.approx(4.4)

    def test_layer_starts_above_the_lowest_level(self) -> None:
        weather = valley(
            [dry(1000, 294, 3.0), sat(975, 500, 1.0), dry(950, 708, 2.0), dry(850, 1500, 4.0)]
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert (layer.base_m, layer.top_m) == (500, 544)
        assert layer.inversion_c == pytest.approx(3.0)  # T(850) - T(975)

    def test_only_the_first_contiguous_run_is_the_layer(self) -> None:
        weather = valley(
            [
                sat(1000, 294, 2.0),
                dry(975, 500, 3.0),
                sat(950, 708, 1.0),
                dry(850, 1500, 4.0),
            ]
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert (layer.base_m, layer.top_m) == (294, 337)

    def test_inversion_uses_first_level_above_when_850_is_inside_the_layer(self) -> None:
        weather = valley(
            [sat(900, 1000, 0.0), sat(850, 1500, -1.0), dry(800, 1950, 2.0)],
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert layer.top_m == 1595
        assert layer.inversion_c == pytest.approx(3.0)  # T(800) - T(850)

    def test_negative_inversion_is_kept_as_measured(self) -> None:
        weather = valley(
            [sat(975, 417, 0.2), sat(950, 600, -0.3), dry(925, 839, -1.0), dry(850, 1500, -2.0)]
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert layer.inversion_c == pytest.approx(-1.7)

    def test_interpolated_top_uses_the_first_rh_threshold_crossing(self) -> None:
        weather = valley(
            [
                level(925, 800, 5.0, 95.0, 0.5),
                level(900, 1000, 7.0, 87.0, 1.0),
                level(850, 1500, 9.0, 60.0, 8.0),
            ]
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert layer.top_m == 975

    def test_interpolated_top_uses_the_first_dewpoint_spread_crossing(self) -> None:
        weather = valley(
            [
                level(925, 800, 5.0, 95.0, 0.5),
                level(900, 1000, 7.0, 90.0, 2.5),
                level(850, 1500, 9.0, 60.0, 8.0),
            ]
        )
        layer = detect_low_layer(weather)
        assert layer is not None
        assert layer.top_m == 950

    def test_layer_open_to_the_top_is_unbounded(self) -> None:
        weather = valley([dry(925, 925, 3.0), sat(850, 1500, 0.0), sat(700, 3000, -8.0)])
        layer = detect_low_layer(weather)
        assert layer == LowLayer(kind="unbounded", base_m=1500, top_m=None, inversion_c=None)

    def test_no_saturated_level_and_no_fog_gives_no_layer(self) -> None:
        weather = valley([dry(1000, 294, 3.0), dry(975, 500, 2.0)])
        assert detect_low_layer(weather) is None

    def test_empty_profile_gives_no_layer_when_not_foggy(self) -> None:
        assert detect_low_layer(valley([])) is None


class TestGroundFog:
    def foggy(self, **overrides: float) -> WeatherData:
        params: dict[str, float] = {
            "humidity": 97.0,
            "wind_speed": 3.0,
            "temperature_2m": 2.0,
            "dew_point_2m": 1.5,
            "temperature_850hpa": 6.0,
        }
        params.update(overrides)
        return valley([dry(1000, 294, 3.0), dry(850, 1500, 6.0)], **params)

    def test_fog_without_saturated_level_is_a_ground_fog_layer(self) -> None:
        layer = detect_low_layer(self.foggy())
        assert layer is not None
        assert layer.kind == "ground_fog"
        assert layer.base_m is None
        assert layer.top_m is None
        assert layer.inversion_c == pytest.approx(4.0)  # T(850) - T(2 m)

    def test_strong_wind_is_not_fog(self) -> None:
        assert detect_low_layer(self.foggy(wind_speed=25.0)) is None

    def test_wind_at_threshold_is_not_fog(self) -> None:
        assert detect_low_layer(self.foggy(wind_speed=10.0)) is None

    def test_spread_at_threshold_is_not_fog(self) -> None:
        assert detect_low_layer(self.foggy(temperature_2m=2.5, dew_point_2m=1.5)) is None

    def test_humidity_at_threshold_is_not_fog(self) -> None:
        assert detect_low_layer(self.foggy(humidity=95.0)) is None

    def test_saturated_levels_take_priority_over_fog(self) -> None:
        weather = self.foggy()
        weather.pressure_levels = [sat(1000, 294, 2.0), dry(975, 500, 3.0)]
        layer = detect_low_layer(weather)
        assert layer is not None
        assert layer.kind == "levels"


class TestSummitEmerges:
    def layer(self, top: int | None, kind: str = "levels") -> LowLayer:
        return LowLayer(kind=kind, base_m=300, top_m=top, inversion_c=3.0)  # type: ignore[arg-type]

    def test_summit_well_above_the_layer_emerges(self) -> None:
        assert summit_emerges(self.layer(925), 1901, 0.0)

    def test_exactly_at_the_margin_emerges(self) -> None:
        assert summit_emerges(self.layer(1901 - EMERGENCE_MARGIN_M), 1901, 0.0)

    def test_inside_the_margin_does_not_emerge(self) -> None:
        assert not summit_emerges(self.layer(1901 - EMERGENCE_MARGIN_M + 1), 1901, 0.0)

    def test_summit_cloud_cover_at_threshold_does_not_emerge(self) -> None:
        assert not summit_emerges(self.layer(925), 1901, 30.0)

    def test_summit_cloud_cover_below_threshold_emerges(self) -> None:
        assert summit_emerges(self.layer(925), 1901, 29.9)

    def test_unknown_top_never_emerges(self) -> None:
        assert not summit_emerges(self.layer(None, "ground_fog"), 1901, 0.0)
        assert not summit_emerges(self.layer(None, "unbounded"), 1901, 0.0)


class TestProfileAt:
    def test_empty_profile_and_summit_below_first_level_return_none(self) -> None:
        assert profile_at([], 1000) is None
        assert profile_at([level(950, 1200, 4.0, 90.0, 1.0)], 1199) is None

    def test_summit_on_a_level_returns_that_level(self) -> None:
        levels = [level(950, 1200, 4.0, 90.0, 1.0), level(900, 1600, 8.0, 70.0, 5.0)]
        assert profile_at(levels, 1200) == levels[0]

    def test_summit_above_last_level_uses_the_last_level(self) -> None:
        last = level(900, 1600, 8.0, 70.0, 5.0)
        assert profile_at([level(950, 1200, 4.0, 90.0, 1.0), last], 1901) == last

    def test_interpolates_temperature_humidity_and_spread(self) -> None:
        air = profile_at(
            [level(950, 1200, 4.0, 90.0, 1.0), level(900, 1600, 8.0, 70.0, 5.0)],
            1400,
        )
        assert air is not None
        assert air.temperature_c == pytest.approx(6.0)
        assert air.relative_humidity == pytest.approx(80.0)
        assert air.dew_point_spread == pytest.approx(3.0)
