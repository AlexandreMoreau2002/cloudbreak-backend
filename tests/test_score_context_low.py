from typing import cast

from app.domain.score_context import (
    _context_payload,
    _estimate_sunrise_minutes,
    _optimal_window_from_sunrise,
    build_score_presentation,
    get_score_label_code,
)
from app.domain.score import ScoreConditions, ScoreResult
from app.domain.weather_types import PressureLevelData
from tests.weather_helpers import make_weather as weather


def result(
    *,
    score: int,
    verdict: str,
    cloud_base: int = 1000,
    cloud_base_score: float = 0.5,
    humidity_score: float = 0.5,
    wind_score: float = 0.5,
    inversion_score: float = 0.5,
    pressure_score: float = 0.5,
    layer_top: int | None = None,
    inversion_delta_c: float | None = 1.0,
) -> ScoreResult:
    return cast(
        ScoreResult,
        {
            "score": score,
            "verdict": verdict,
            "cloud_base": cloud_base,
            "layer_top": cloud_base if layer_top is None else layer_top,
            "summit_emerges": False,
            "ground_fog": False,
            "inversion_delta_c": inversion_delta_c,
            "valley_inversion_c": 1.0,
            "conditions": cast(
                ScoreConditions,
                {
                    "cloud_base_score": cloud_base_score,
                    "humidity_score": humidity_score,
                    "wind_score": wind_score,
                    "inversion_score": inversion_score,
                    "pressure_score": pressure_score,
                },
            ),
        },
    )


def test_get_score_label_code_handles_known_and_unknown_verdicts() -> None:
    assert get_score_label_code("high") == "score.label.high"
    assert get_score_label_code("medium") == "score.label.medium"
    assert get_score_label_code("low") == "score.label.low"
    assert get_score_label_code("none") == "score.label.none"
    assert get_score_label_code("unexpected") == "score.label.none"


def test_context_payload_none_overcast_summit() -> None:
    assert _context_payload(
        result(score=0, verdict="none", cloud_base=1700),
        weather(cloud_base=1700, cloud_cover_low=80.0),
        peak_altitude=1500,
    ) == ("score.context.none.overcast_summit", {})


def test_context_payload_high_branch() -> None:
    summit_emerges = _context_payload(
        result(score=84, verdict="high", cloud_base=300, layer_top=925),
        weather(),
        peak_altitude=1500,
    )
    assert summit_emerges == (
        "score.context.high.summit_emerges",
        {"layer_top_m": 925, "margin_m": 575},
    )


def test_context_payload_medium_branches() -> None:
    assert _context_payload(
        result(
            score=48,
            verdict="medium",
            cloud_base=900,
            cloud_base_score=0.9,
            humidity_score=0.8,
            wind_score=0.7,
            inversion_score=0.0,
            pressure_score=0.6,
            inversion_delta_c=0.0,
        ),
        weather(cloud_base=900),
        peak_altitude=1500,
    ) == ("score.context.medium.no_inversion", {})

    assert _context_payload(
        result(
            score=48,
            verdict="medium",
            cloud_base=1460,
            cloud_base_score=0.0,
            humidity_score=0.6,
            wind_score=0.7,
            inversion_score=0.8,
            pressure_score=0.9,
        ),
        weather(cloud_base=1460, cloud_cover_low=70.0),
        peak_altitude=1500,
    ) == ("score.context.medium.cloud_base_close", {"cloud_base_gap_m": 40})

    assert _context_payload(
        result(
            score=48,
            verdict="medium",
            cloud_base=900,
            cloud_base_score=0.8,
            humidity_score=0.9,
            wind_score=0.0,
            inversion_score=0.7,
            pressure_score=0.6,
        ),
        weather(cloud_base=900, wind_speed=20.0),
        peak_altitude=1500,
    ) == ("score.context.medium.wind_fragile", {})

    assert _context_payload(
        result(
            score=48,
            verdict="medium",
            cloud_base=900,
            cloud_base_score=0.8,
            humidity_score=0.0,
            wind_score=0.7,
            inversion_score=0.7,
            pressure_score=0.6,
        ),
        weather(cloud_base=900, humidity=85.0, wind_speed=10.0),
        peak_altitude=1500,
    ) == ("score.context.medium.borderline_window", {})


def test_context_payload_low_branches() -> None:
    assert _context_payload(
        result(
            score=39,
            verdict="low",
            cloud_base=1100,
            cloud_base_score=0.8,
            humidity_score=0.0,
            wind_score=0.6,
            inversion_score=0.7,
            pressure_score=0.9,
        ),
        weather(cloud_base=1100, humidity=65.0),
        peak_altitude=1500,
    ) == ("score.context.low.humidity_too_low", {})

    assert _context_payload(
        result(
            score=39,
            verdict="low",
            cloud_base=1100,
            cloud_base_score=0.8,
            humidity_score=0.6,
            wind_score=0.7,
            inversion_score=0.8,
            pressure_score=0.0,
        ),
        weather(cloud_base=1100, pressure=1010.0),
        peak_altitude=1500,
    ) == ("score.context.low.pressure_too_low", {})

    assert _context_payload(
        result(
            score=39,
            verdict="low",
            cloud_base=1460,
            cloud_base_score=0.0,
            humidity_score=0.7,
            wind_score=0.8,
            inversion_score=0.9,
            pressure_score=0.6,
        ),
        weather(cloud_base=1460),
        peak_altitude=1500,
    ) == ("score.context.low.cloud_base_too_high", {})

    assert _context_payload(
        result(
            score=19,
            verdict="low",
            cloud_base=900,
            cloud_base_score=0.9,
            humidity_score=0.8,
            wind_score=0.0,
            inversion_score=0.7,
            pressure_score=0.6,
        ),
        weather(cloud_base=900, wind_speed=10.0, month=7),
        peak_altitude=1500,
    ) == ("score.context.low.sunny_clear", {"clear_sky_altitude_m": 2400})

    assert _context_payload(
        result(
            score=20,
            verdict="low",
            cloud_base=900,
            cloud_base_score=0.9,
            humidity_score=0.8,
            wind_score=0.0,
            inversion_score=0.7,
            pressure_score=0.6,
        ),
        weather(cloud_base=900, wind_speed=10.0, month=7),
        peak_altitude=1500,
    ) == ("score.context.low.conditions_too_marginal", {})


def test_optimal_window_from_sunrise_uses_all_stability_branches() -> None:
    assert _optimal_window_from_sunrise(360, 48) == ("05:40", "07:15")
    assert _optimal_window_from_sunrise(360, 18) == ("05:45", "07:00")
    assert _optimal_window_from_sunrise(360, 8) == ("05:50", "06:45")


def test_build_score_presentation_includes_vertical_profile_and_window() -> None:
    presentation = build_score_presentation(
        result=result(
            score=48,
            verdict="medium",
            cloud_base=900,
            cloud_base_score=0.8,
            humidity_score=0.0,
            wind_score=0.7,
            inversion_score=0.7,
            pressure_score=0.6,
        ),
        valley=weather(
            cloud_base=900,
            temperature_850hpa=7.0,
            temperature_925hpa=6.0,
            month=7,
            pressure_levels=[
                PressureLevelData(
                    pressure_hpa=925,
                    altitude_m=750,
                    temperature_c=3.2,
                    relative_humidity=88.0,
                    dew_point_spread=1.5,
                ),
            ],
        ),
        date="2026-10-15",
        lat=45.83,
        lng=6.86,
        peak_altitude=1500,
    )

    assert presentation["label_code"] == "score.label.medium"
    assert presentation["context_code"] == "score.context.medium.borderline_window"
    assert presentation["stability_hours"] == 18
    assert presentation["sunrise"] is not None
    assert presentation["optimal_window_start"] is not None
    assert presentation["optimal_window_end"] is not None
    assert presentation["cloud_layer_viz"]["summit_altitude"] == 1500
    assert presentation["cloud_layer_viz"]["cloud_base"] == 900
    assert presentation["cloud_layer_viz"]["pressure_levels"][0]["pressure_hpa"] == 925


def test_estimate_sunrise_minutes_returns_none_in_polar_night() -> None:
    assert _estimate_sunrise_minutes("2026-12-21", 80.0, 0.0) is None
