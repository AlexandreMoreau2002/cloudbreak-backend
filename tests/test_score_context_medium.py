from typing import cast

from app.domain.score_context import (
    _context_payload,
    _optimal_window_from_sunrise,
    ScoreConditions,
    ScoreResult,
)
from tests.weather_helpers import make_weather as weather


def medium_result(
    conditions: ScoreConditions,
    score: int = 55,
    *,
    layer_top: int | None = 1000,
    inversion_delta_c: float | None = 1.0,
    ground_fog: bool = False,
) -> ScoreResult:
    return cast(
        ScoreResult,
        {
            "score": score,
            "verdict": "medium",
            "cloud_base": 1000,
            "layer_top": layer_top,
            "summit_emerges": False,
            "ground_fog": ground_fog,
            "inversion_delta_c": inversion_delta_c,
            "valley_inversion_c": 1.0,
            "conditions": conditions,
        },
    )


def test_medium_context_no_inversion() -> None:
    result = medium_result(
        cast(
            ScoreConditions,
            {
                "cloud_base_score": 0.8,
                "humidity_score": 0.7,
                "wind_score": 0.6,
                "inversion_score": 0.1,
                "pressure_score": 0.5,
            },
        ),
        inversion_delta_c=-1.0,
    )

    assert _context_payload(
        result,
        weather(),
        peak_altitude=1500,
    ) == ("score.context.medium.no_inversion", {})


def test_medium_context_ignores_valley_inversion_when_lid_is_present() -> None:
    result = medium_result(
        cast(
            ScoreConditions,
            {
                "cloud_base_score": 0.8,
                "humidity_score": 0.7,
                "wind_score": 0.6,
                "inversion_score": 0.1,
                "pressure_score": 0.5,
            },
        )
    )
    result["valley_inversion_c"] = -1.0

    assert _context_payload(result, weather(), peak_altitude=1500) == (
        "score.context.medium.borderline_window",
        {},
    )


def test_medium_context_ground_fog() -> None:
    result = medium_result(
        cast(
            ScoreConditions,
            {
                "cloud_base_score": 0.0,
                "humidity_score": 0.7,
                "wind_score": 0.9,
                "inversion_score": 0.8,
                "pressure_score": 0.5,
            },
        ),
        layer_top=None,
        ground_fog=True,
    )

    assert _context_payload(result, weather(), peak_altitude=1500) == (
        "score.context.medium.ground_fog",
        {},
    )


def test_medium_context_cloud_base_close() -> None:
    result = medium_result(
        cast(
            ScoreConditions,
            {
                "cloud_base_score": 0.1,
                "humidity_score": 0.7,
                "wind_score": 0.6,
                "inversion_score": 0.8,
                "pressure_score": 0.5,
            },
        ),
        layer_top=1400,
    )

    assert _context_payload(
        result,
        weather(cloud_base=400),
        peak_altitude=1500,
    ) == ("score.context.medium.cloud_base_close", {"cloud_base_gap_m": 100})


def test_medium_context_wind_fragile() -> None:
    result = medium_result(
        cast(
            ScoreConditions,
            {
                "cloud_base_score": 0.8,
                "humidity_score": 0.7,
                "wind_score": 0.1,
                "inversion_score": 0.8,
                "pressure_score": 0.5,
            },
        )
    )

    assert _context_payload(
        result,
        weather(wind_speed=20.0),
        peak_altitude=1500,
    ) == ("score.context.medium.wind_fragile", {})


def test_medium_context_borderline_window_fallback() -> None:
    result = medium_result(
        cast(
            ScoreConditions,
            {
                "cloud_base_score": 0.6,
                "humidity_score": 0.1,
                "wind_score": 0.7,
                "inversion_score": 0.8,
                "pressure_score": 0.5,
            },
        )
    )

    assert _context_payload(
        result,
        weather(humidity=62.0),
        peak_altitude=1500,
    ) == ("score.context.medium.borderline_window", {})


def test_none_context_overcast_summit() -> None:
    result = cast(
        ScoreResult,
        {
            "score": 0,
            "verdict": "none",
            "cloud_base": 0,
            "layer_top": 0,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(ScoreConditions, {}),
        },
    )

    assert _context_payload(
        result,
        weather(cloud_base=1600, cloud_cover_low=80.0),
        peak_altitude=1500,
    ) == ("score.context.none.overcast_summit", {})


def test_high_context_summit_emerges() -> None:
    result = cast(
        ScoreResult,
        {
            "score": 82,
            "verdict": "high",
            "cloud_base": 300,
            "layer_top": 925,
            "summit_emerges": True,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": 1.0,
                    "humidity_score": 1.0,
                    "wind_score": 1.0,
                    "inversion_score": 1.0,
                    "pressure_score": 1.0,
                },
            ),
        },
    )

    assert _context_payload(
        result,
        weather(),
        peak_altitude=1500,
    ) == ("score.context.high.summit_emerges", {"layer_top_m": 925, "margin_m": 575})


def test_low_context_humidity_pressure_cloud_base_and_fallback() -> None:
    humidity_result = cast(
        ScoreResult,
        {
            "score": 30,
            "verdict": "low",
            "cloud_base": 900,
            "layer_top": 900,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": 0.6,
                    "humidity_score": 0.1,
                    "wind_score": 0.7,
                    "inversion_score": 0.8,
                    "pressure_score": 0.5,
                },
            ),
        },
    )
    pressure_result = cast(
        ScoreResult,
        {
            "score": 30,
            "verdict": "low",
            "cloud_base": 900,
            "layer_top": 900,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": 0.7,
                    "humidity_score": 0.8,
                    "wind_score": 0.6,
                    "inversion_score": 0.9,
                    "pressure_score": 0.1,
                },
            ),
        },
    )
    cloud_base_result = cast(
        ScoreResult,
        {
            "score": 30,
            "verdict": "low",
            "cloud_base": 400,
            "layer_top": 1450,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": 0.1,
                    "humidity_score": 0.8,
                    "wind_score": 0.7,
                    "inversion_score": 0.9,
                    "pressure_score": 0.5,
                },
            ),
        },
    )
    fallback_result = cast(
        ScoreResult,
        {
            "score": 25,
            "verdict": "low",
            "cloud_base": 900,
            "layer_top": 900,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": 0.7,
                    "humidity_score": 0.1,
                    "wind_score": 0.8,
                    "inversion_score": 0.9,
                    "pressure_score": 0.6,
                },
            ),
        },
    )

    assert _context_payload(
        humidity_result,
        weather(humidity=65.0),
        peak_altitude=1500,
    ) == ("score.context.low.humidity_too_low", {})
    assert _context_payload(
        pressure_result,
        weather(pressure=1010.0),
        peak_altitude=1500,
    ) == ("score.context.low.pressure_too_low", {})
    assert _context_payload(
        cloud_base_result,
        weather(cloud_base=400),
        peak_altitude=1500,
    ) == ("score.context.low.cloud_base_too_high", {})
    assert _context_payload(
        fallback_result,
        weather(humidity=75.0, month=10),
        peak_altitude=1500,
    ) == ("score.context.low.conditions_too_marginal", {})

    sunny_clear_result = cast(
        ScoreResult,
        {
            "score": 10,
            "verdict": "low",
            "cloud_base": 900,
            "layer_top": 900,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": 1.0,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": 0.6,
                    "humidity_score": 0.1,
                    "wind_score": 0.7,
                    "inversion_score": 0.8,
                    "pressure_score": 0.5,
                },
            ),
        },
    )

    assert _context_payload(
        sunny_clear_result,
        weather(humidity=75.0, month=7),
        peak_altitude=1500,
    ) == ("score.context.low.sunny_clear", {"clear_sky_altitude_m": 2400})


def test_optimal_window_branches() -> None:
    assert _optimal_window_from_sunrise(360, 18) == ("05:45", "07:00")
    assert _optimal_window_from_sunrise(360, 8) == ("05:50", "06:45")
    assert _optimal_window_from_sunrise(None, 18) == (None, None)
