from app.schemas.score import ScoreResponse, UnavailableScoreCell, WeekScoreResponse


def test_score_response_supports_region_and_context_codes() -> None:
    payload = ScoreResponse(
        score=72,
        verdict="high",
        label_code="score.label.high",
        context_code="score.context.high.stable_window",
        context_params={"cloud_base_gap_m": 250},
        cloud_base=1200,
        peak_slug="moucherotte",
        prediction_id="pred-uuid-1",
        optimal_window_start="06:30",
        optimal_window_end="08:00",
        sunrise="06:42",
        stability_hours=36,
        horizon_days=4,
        forecast_reliability="trend",
        conditions={
            "cloud_base_score": 1.0,
            "humidity_score": 0.9,
            "wind_score": 0.8,
            "inversion_score": 0.7,
            "pressure_score": 0.6,
            "cloud_base_m": 1200,
            "layer_top_m": 1500,
            "valley_inversion_c": 4.0,
            "humidity_pct": 94.0,
            "wind_speed_kmh": 8.0,
            "inversion_delta_c": 4.0,
            "inversion_detected": True,
            "pressure_hpa": 1025.0,
            "cloud_cover_low_pct": 80.0,
        },
        cloud_layer_viz={
            "summit_altitude": 1901,
            "cloud_base": 1200,
            "pressure_levels": [],
        },
        peak_name="Moucherotte",
        peak_altitude=1901,
        peak_region="Massif du Vercors",
    )

    assert payload.peak_region == "Massif du Vercors"
    assert payload.context_code == "score.context.high.stable_window"
    assert payload.horizon_days == 4
    assert payload.forecast_reliability == "trend"


def test_week_score_response_keeps_dates_and_integer_hours() -> None:
    score = ScoreResponse.model_validate(
        {
            "score": 72,
            "verdict": "high",
            "label_code": "score.label.high",
            "context_code": "score.context.high.stable_window",
            "cloud_base": 1200,
            "peak_slug": "moucherotte",
            "prediction_id": "pred-uuid-1",
            "stability_hours": 36,
            "horizon_days": 0,
            "forecast_reliability": "full",
            "conditions": {
                "cloud_base_score": 1.0,
                "humidity_score": 0.9,
                "wind_score": 0.8,
                "inversion_score": 0.7,
                "pressure_score": 0.6,
                "cloud_base_m": 1200,
                "layer_top_m": 1500,
                "valley_inversion_c": 4.0,
                "humidity_pct": 94.0,
                "wind_speed_kmh": 8.0,
                "inversion_delta_c": 4.0,
                "inversion_detected": True,
                "pressure_hpa": 1025.0,
                "cloud_cover_low_pct": 80.0,
            },
            "cloud_layer_viz": {"summit_altitude": 1901, "cloud_base": 1200},
            "peak_name": "Moucherotte",
            "peak_altitude": 1901,
        }
    )

    payload = WeekScoreResponse(by_date={"2026-10-12": {6: score}})

    assert payload.by_date["2026-10-12"][6].prediction_id == "pred-uuid-1"


def _minimal_score_payload(**overrides: object) -> dict:
    payload: dict = {
        "score": 0,
        "verdict": "none",
        "label_code": "score.label.none",
        "context_code": "score.context.none.overcast_summit",
        "cloud_base": None,
        "peak_slug": "moucherotte",
        "prediction_id": "pred-uuid-1",
        "stability_hours": 8,
        "horizon_days": 1,
        "forecast_reliability": "full",
        "conditions": {
            "cloud_base_score": 0.0,
            "humidity_score": 0.0,
            "wind_score": 0.0,
            "inversion_score": 0.0,
            "pressure_score": 0.0,
            "cloud_base_m": None,
            "layer_top_m": None,
            "valley_inversion_c": 4.0,
            "humidity_pct": 71.0,
            "wind_speed_kmh": 6.5,
            "inversion_delta_c": -2.2,
            "inversion_detected": False,
            "pressure_hpa": 824.1,
            "cloud_cover_low_pct": 90.0,
        },
        "cloud_layer_viz": {"summit_altitude": 1901, "cloud_base": None, "pressure_levels": []},
        "peak_name": "Moucherotte",
        "peak_altitude": 1901,
    }
    payload.update(overrides)
    return payload


def test_score_response_accepts_null_cloud_base_and_is_available() -> None:
    payload = ScoreResponse.model_validate(_minimal_score_payload())

    assert payload.cloud_base is None
    assert payload.conditions.cloud_base_m is None
    assert payload.conditions.layer_top_m is None
    assert payload.conditions.valley_inversion_c == 4.0
    assert payload.cloud_layer_viz.cloud_base is None
    assert payload.available is True
    assert payload.model_dump()["available"] is True


def test_unavailable_cell_has_no_score_verdict_or_weather_code() -> None:
    cell = UnavailableScoreCell(missing_field="cloud_cover_low")

    assert cell.model_dump() == {
        "available": False,
        "score": None,
        "reason_code": "score.unavailable.weather_incomplete",
        "missing_field": "cloud_cover_low",
    }


def test_week_response_mixes_available_and_unavailable_cells() -> None:
    week = WeekScoreResponse.model_validate(
        {
            "by_date": {
                "2026-12-06": {
                    6: _minimal_score_payload(available=True),
                    8: {
                        "available": False,
                        "score": None,
                        "reason_code": "score.unavailable.weather_incomplete",
                        "missing_field": "wind_speed_10m",
                    },
                }
            }
        }
    )

    cells = week.by_date["2026-12-06"]
    assert isinstance(cells[6], ScoreResponse)
    assert isinstance(cells[8], UnavailableScoreCell)
    assert week.model_dump()["by_date"]["2026-12-06"][8]["available"] is False


def test_week_cell_union_is_discriminated_by_available_in_openapi() -> None:
    schema = WeekScoreResponse.model_json_schema()
    cell_schema = schema["properties"]["by_date"]["additionalProperties"]["additionalProperties"]

    assert cell_schema["discriminator"]["propertyName"] == "available"


def test_week_cell_without_available_is_rejected() -> None:
    import pytest
    from pydantic import ValidationError

    payload = _minimal_score_payload()  # sans "available"

    with pytest.raises(ValidationError):
        WeekScoreResponse.model_validate({"by_date": {"2026-12-06": {6: payload}}})


def test_forecast_reliability_only_accepts_full_or_trend() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ScoreResponse.model_validate(_minimal_score_payload(forecast_reliability="uncertain"))
