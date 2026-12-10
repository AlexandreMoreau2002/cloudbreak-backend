"""Consensus entre deux modèles (story 12.4) : règles, repli et cas limites des seuils."""

import pytest

from app.domain.model_consensus import (
    RULES,
    SUNSHINE,
    PRIMARY_ONLY,
    VETO_VERDICT,
    SUNSHINE_VETO,
    ModelOpinion,
    sunshine_contrast,
    consensus_verdict,
)

CLEAR = 10.0  # nuages bas au sommet : dégagé
NO_SURFACE = ModelOpinion()


def primary(verdict: str | None, summit: float = CLEAR) -> ModelOpinion:
    return ModelOpinion(verdict=verdict, summit_cloud_cover_low=summit, valley_cloud_cover_low=80)


def second(
    valley_sun: float = 0.0,
    summit_sun: float = 3600.0,
    low: float = 90.0,
    summit: float = CLEAR,
) -> ModelOpinion:
    return ModelOpinion(
        summit_cloud_cover_low=summit,
        valley_cloud_cover_low=low,
        summit_sunshine_s=summit_sun,
        valley_sunshine_s=valley_sun,
    )


@pytest.mark.parametrize("rule", RULES)
def test_principal_sans_verdict_aucun_verdict(rule: str) -> None:
    assert consensus_verdict(primary(None), second(), rule) is None


@pytest.mark.parametrize("rule", RULES)
def test_second_sans_surface_repli_sur_le_principal(rule: str) -> None:
    assert consensus_verdict(primary("low"), NO_SURFACE, rule) == "low"
    assert consensus_verdict(primary("high"), NO_SURFACE, rule) == "high"
    partial = ModelOpinion(summit_cloud_cover_low=80, valley_cloud_cover_low=90)
    assert consensus_verdict(primary("high"), partial, rule) == "high"


def test_regle_inconnue() -> None:
    with pytest.raises(ValueError, match="inconnue"):
        consensus_verdict(primary("high"), second(), "majorite")


def test_principal_seul_ignore_le_second() -> None:
    assert consensus_verdict(primary("none"), second(), PRIMARY_ONLY) == "none"


def test_surface_complete() -> None:
    assert second().has_surface and not NO_SURFACE.has_surface
    assert not ModelOpinion(verdict="low").summit_in_cloud


def test_contraste_ensoleillement_cas_limites() -> None:
    assert sunshine_contrast(second())
    assert sunshine_contrast(second(valley_sun=360.0, summit_sun=1800.0, low=55.0))
    assert not sunshine_contrast(second(valley_sun=361.0))
    assert not sunshine_contrast(second(summit_sun=1799.0))
    assert not sunshine_contrast(second(low=54.9))


def test_contraste_sans_donnee_d_ensoleillement() -> None:
    assert not sunshine_contrast(ModelOpinion(valley_cloud_cover_low=90))
    assert not sunshine_contrast(ModelOpinion(summit_sunshine_s=3600.0, valley_sunshine_s=0.0))


@pytest.mark.parametrize("rule", [SUNSHINE, SUNSHINE_VETO])
def test_ensoleillement_rattrape_une_mer_que_le_principal_ne_voit_pas(rule: str) -> None:
    assert consensus_verdict(primary("none"), second(), rule) == "high"
    assert consensus_verdict(primary("low"), second(valley_sun=1200.0), rule) == "low"


@pytest.mark.parametrize("rule", [SUNSHINE, SUNSHINE_VETO])
def test_pas_de_rattrapage_si_le_principal_enveloppe_le_sommet(rule: str) -> None:
    # seuil D1 : 30 % de nuages bas au sommet met le sommet dans le nuage
    assert consensus_verdict(primary("low", 30.0), second(), rule) == "low"
    assert consensus_verdict(primary("low", 29.9), second(), rule) == "high"


def test_ensoleillement_garde_l_annonce_du_principal() -> None:
    assert consensus_verdict(primary("high"), second(summit=80.0), SUNSHINE) == "high"


def test_veto_retient_l_annonce_si_le_second_enveloppe_le_sommet() -> None:
    assert consensus_verdict(primary("high"), second(summit=30.0), SUNSHINE_VETO) == VETO_VERDICT
    assert consensus_verdict(primary("high"), second(summit=29.9), SUNSHINE_VETO) == "high"
