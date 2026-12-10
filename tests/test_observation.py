from datetime import UTC, datetime, timedelta

import pytest

from app.domain.observation import (
    CLOUD_RH,
    DRY_RH,
    LAYER_COVERS,
    NO_SEA,
    SEA,
    UNKNOWN,
    Observation,
    ObservedLayer,
    apply_observation,
    combine,
    observed_state,
)


SUMMIT = 2_000
OBSERVED_AT = datetime(2026, 12, 9, 10, tzinfo=UTC)


def _observation(
    *,
    layers: tuple[ObservedLayer, ...] = (ObservedLayer("OVC", 1_700),),
    sky_clear: bool = False,
    station_altitude_m: float | None = 2_000,
    station_humidity: float | None = 80.0,
    observed_at: datetime = OBSERVED_AT,
) -> Observation:
    return Observation(
        observed_at=observed_at,
        layers=layers,
        sky_clear=sky_clear,
        station_altitude_m=station_altitude_m,
        station_humidity=station_humidity,
    )


def test_constantes_du_module() -> None:
    assert DRY_RH == 85.0
    assert CLOUD_RH == 97.0
    assert LAYER_COVERS == ("SCT", "BKN", "OVC", "VV")


@pytest.mark.parametrize(
    ("observation", "expected"),
    [
        (_observation(station_humidity=None), UNKNOWN),
        (_observation(station_altitude_m=None), UNKNOWN),
        (_observation(layers=(ObservedLayer("XXX", 1_700),)), UNKNOWN),
        (_observation(layers=(), sky_clear=False), UNKNOWN),
        (_observation(layers=(), sky_clear=True), NO_SEA),
        (_observation(station_humidity=CLOUD_RH), NO_SEA),
        (_observation(layers=(ObservedLayer("OVC", None),)), UNKNOWN),
        (_observation(layers=(ObservedLayer("OVC", 2_000),)), NO_SEA),
        (_observation(layers=(ObservedLayer("FEW", 1_700),)), NO_SEA),
        (_observation(layers=(ObservedLayer("SCT", 1_700),)), UNKNOWN),
        (_observation(layers=(ObservedLayer("VV", 1_700),)), SEA),
        (_observation(layers=(ObservedLayer("OVC", 1_650),), station_altitude_m=1_700), SEA),
        (_observation(layers=(ObservedLayer("OVC", 1_900),), station_altitude_m=1_849), UNKNOWN),
        (_observation(layers=(ObservedLayer("OVC", 1_900),), station_humidity=DRY_RH), SEA),
        (_observation(layers=(ObservedLayer("OVC", 1_900),), station_humidity=85.1), UNKNOWN),
    ],
)
def test_observed_state_applique_les_regles_dans_l_ordre(
    observation: Observation, expected: str
) -> None:
    assert observed_state(observation, SUMMIT) == expected


@pytest.mark.parametrize(
    ("state", "score", "verdict", "expected"),
    [
        (SEA, 70, "none", (80, "high")),
        (SEA, 90, "low", (90, "high")),
        (NO_SEA, 70, "none", (39, "none")),
        (NO_SEA, 30, "low", (30, "low")),
        (NO_SEA, 70, "high", (39, "low")),
        (UNKNOWN, 70, "high", (70, "high")),
    ],
)
def test_combine_selon_l_etat_et_le_verdict(
    state: str, score: int, verdict: str, expected: tuple[int, str]
) -> None:
    assert combine(score, verdict, state) == expected


def test_combine_refuse_un_etat_inconnu() -> None:
    with pytest.raises(ValueError):
        combine(70, "none", "autre")


def test_apply_observation_sans_observation() -> None:
    result = apply_observation(70, "none", None, OBSERVED_AT, SUMMIT)
    assert result.score == 70
    assert result.verdict == "none"
    assert result.state == UNKNOWN
    assert result.applied is False


@pytest.mark.parametrize(
    ("target", "expected_applied"),
    [
        (OBSERVED_AT, True),
        (OBSERVED_AT + timedelta(hours=2), True),
        (OBSERVED_AT + timedelta(hours=2, minutes=1), False),
        (OBSERVED_AT - timedelta(minutes=1), False),
    ],
)
def test_apply_observation_gere_la_fenetre_temporelle(
    target: datetime, expected_applied: bool
) -> None:
    result = apply_observation(70, "none", _observation(), target, SUMMIT)
    assert result.score == (80 if expected_applied else 70)
    assert result.verdict == ("high" if expected_applied else "none")
    assert result.state == SEA
    assert result.applied is expected_applied


@pytest.mark.parametrize(
    "target, observed_at",
    [
        (datetime(2026, 12, 9, 10), OBSERVED_AT),
        (OBSERVED_AT, datetime(2026, 12, 9, 10)),
    ],
)
def test_apply_observation_refuse_les_datetimes_naives(
    target: datetime, observed_at: datetime
) -> None:
    with pytest.raises(ValueError):
        apply_observation(70, "none", _observation(observed_at=observed_at), target, SUMMIT)


def test_apply_observation_ne_applique_pas_un_etat_inconnu() -> None:
    result = apply_observation(
        70,
        "none",
        _observation(layers=(ObservedLayer("SCT", 1_700),)),
        OBSERVED_AT,
        SUMMIT,
    )
    assert result == apply_observation(
        70,
        "none",
        _observation(layers=(ObservedLayer("SCT", 1_700),)),
        OBSERVED_AT,
        SUMMIT,
    )
    assert result.state == UNKNOWN
    assert result.applied is False
