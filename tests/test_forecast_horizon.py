from datetime import UTC, date, datetime

from app.domain.forecast_horizon import (
    FULL_RELIABILITY_MAX_DAYS,
    forecast_reliability,
    horizon_days,
)


def test_horizon_days_uses_the_paris_calendar_day() -> None:
    # 23:30 UTC le 9 décembre = 00:30 le 10 décembre à Paris : le 10 est « aujourd'hui ».
    now = datetime(2026, 12, 9, 23, 30, tzinfo=UTC)
    assert horizon_days(date(2026, 12, 10), now) == 0
    assert horizon_days(date(2026, 12, 13), now) == 3


def test_horizon_days_is_negative_for_a_past_day() -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert horizon_days(date(2026, 12, 8), now) == -1


def test_reliability_is_full_up_to_the_limit_then_trend() -> None:
    assert FULL_RELIABILITY_MAX_DAYS == 2
    assert forecast_reliability(-1) == "full"
    assert forecast_reliability(0) == "full"
    assert forecast_reliability(2) == "full"
    assert forecast_reliability(3) == "trend"
    assert forecast_reliability(6) == "trend"
