from app.domain.score_components import (
    CLOUD_COVER_LOW_BLOCKING_THRESHOLD,
    HIGH_MIN_LOW_CLOUD_COVER,
    inversion_absent,
    SUMMIT_IN_CLOUD_SCORE_CAP,
    _apply_score_caps,
    _zero_conditions,
)


def test_cloud_cover_thresholds_match_product_decision() -> None:
    assert CLOUD_COVER_LOW_BLOCKING_THRESHOLD == 45.0
    assert HIGH_MIN_LOW_CLOUD_COVER == 55.0


def test_zero_conditions_returns_all_components_to_zero() -> None:
    assert _zero_conditions() == {
        "cloud_base_score": 0.0,
        "humidity_score": 0.0,
        "wind_score": 0.0,
        "inversion_score": 0.0,
        "pressure_score": 0.0,
    }


def test_inversion_absent_handles_lid_threshold_boundaries() -> None:
    """Le couvercle est exploitable à partir de 1 °C inclus."""
    assert inversion_absent(None) is True
    assert inversion_absent(0.99) is True
    assert inversion_absent(1.0) is False
    assert inversion_absent(3.0) is False
    assert inversion_absent(-1.0) is True


def test_summit_cloud_cap_is_applied_only_at_the_30_percent_threshold() -> None:
    common = dict(
        inversion_absent=False,
        layer_top=800,
        cloud_cover_low=80.0,
        wind_speed=5.0,
        peak_altitude=1901,
    )
    assert _apply_score_caps(80, summit_in_cloud=False, **common) == 80
    assert _apply_score_caps(80, summit_in_cloud=True, **common) == SUMMIT_IN_CLOUD_SCORE_CAP
