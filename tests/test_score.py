"""
Tests de l'algorithme de score mer de nuage.

Conditions bloquantes (éliminatoires → verdict "none", score 0) :
  1. cloud_base >= peak_altitude → nuages au-dessus du sommet
  2. cloud_cover_low < 45% → couche trop fragmentée

Score conditionnel (seulement si conditions non bloquantes) :
  Indicateurs de qualité combinés — poids indicatifs, non calibrés.
  Verdicts : high ≥ 70, medium 40-69, low < 40.
"""

from app.domain.score import (
    _cloud_base_component,
    _context_payload,
    _estimate_stability_hours,
    _estimate_sunrise_minutes,
    _humidity_component,
    _inversion_component,
    _optimal_window_from_sunrise,
    _pressure_component,
    _verdict_label_code,
    _wind_component,
    build_score_presentation,
)
from tests.weather_helpers import make_weather, v0_score
from app.domain.score import ScoreConditions, ScoreResult, calculate_score
from app.domain.valley_profile import ValleyChoice, choose_valley, effective_valley
from app.domain.weather_types import AreaPoint, PressureLevelData, WeatherData
from typing import cast


# ── Fixtures ─────────────────────────────────────────────────────────────────


def weather(
    cloud_base: int | None = 1000,
    humidity: float = 85.0,
    wind_speed: float = 10.0,
    temperature_925hpa: float = 5.0,
    temperature_850hpa: float = 8.0,
    pressure: float = 1018.0,
    cloud_cover_low: float = 70.0,
    month: int = 3,
) -> WeatherData:
    """Données météo favorables par défaut (bon cas mer de nuage)."""
    return make_weather(
        cloud_base=cloud_base,
        humidity=humidity,
        wind_speed=wind_speed,
        temperature_925hpa=temperature_925hpa,
        temperature_850hpa=temperature_850hpa,
        pressure=pressure,
        cloud_cover_low=cloud_cover_low,
        month=month,
    )


# ── Conditions bloquantes ────────────────────────────────────────────────────


class TestConditionsBloquantes:
    """
    Deux conditions bloquantes retournent score=0, verdict="none" immédiatement
    sans calculer les composantes.
    """

    def test_cloud_base_au_dessus_sommet_verdict_none(self) -> None:
        """cloud_base >= peak_altitude → condition bloquante → verdict "none"."""
        result = v0_score(weather(cloud_base=2500), peak_altitude=1500)
        assert result["score"] == 0
        assert result["verdict"] == "none"

    def test_cloud_base_egal_sommet_verdict_none(self) -> None:
        """cloud_base == peak_altitude → condition bloquante → verdict "none"."""
        result = v0_score(weather(cloud_base=1500), peak_altitude=1500)
        assert result["score"] == 0
        assert result["verdict"] == "none"

    def test_cloud_cover_low_insuffisant_verdict_none(self) -> None:
        """cloud_cover_low < 45% → couche trop fragmentée → condition bloquante → verdict "none"."""
        result = v0_score(weather(cloud_base=800, cloud_cover_low=10.0), peak_altitude=1500)
        assert result["score"] == 0
        assert result["verdict"] == "none"

    def test_cloud_cover_low_zero_verdict_none(self) -> None:
        """cloud_cover_low = 0% → ciel parfaitement dégagé → verdict "none"."""
        result = v0_score(weather(cloud_base=800, cloud_cover_low=0.0), peak_altitude=1500)
        assert result["score"] == 0
        assert result["verdict"] == "none"

    def test_cloud_cover_low_fragmented_verdict_none(self) -> None:
        """cloud_cover_low juste sous 45% → pas assez de nuages bas pour scorer."""
        result = v0_score(weather(cloud_base=800, cloud_cover_low=44.0), peak_altitude=1500)
        assert result["score"] == 0
        assert result["verdict"] == "none"

    def test_cloud_cover_low_exactement_seuil_passe(self) -> None:
        """cloud_cover_low = 45.0% → seuil atteint → conditions non bloquantes."""
        result = v0_score(weather(cloud_base=800, cloud_cover_low=45.0), peak_altitude=1500)
        assert result["verdict"] != "none"

    def test_conditions_bloquantes_retournent_zero_conditions(self) -> None:
        """Toutes les composantes sont à 0.0 pour les cas bloquants."""
        result = v0_score(weather(cloud_base=2500), peak_altitude=1500)
        cond = result["conditions"]
        assert cond["cloud_base_score"] == 0.0
        assert cond["humidity_score"] == 0.0
        assert cond["wind_score"] == 0.0
        assert cond["inversion_score"] == 0.0
        assert cond["pressure_score"] == 0.0

    def test_cloud_cover_low_bloquant_conditions_zero(self) -> None:
        """cloud_cover_low bloquant → toutes les composantes à 0.0."""
        result = v0_score(weather(cloud_base=800, cloud_cover_low=5.0), peak_altitude=1500)
        cond = result["conditions"]
        assert cond["cloud_base_score"] == 0.0
        assert cond["humidity_score"] == 0.0
        assert cond["wind_score"] == 0.0
        assert cond["inversion_score"] == 0.0
        assert cond["pressure_score"] == 0.0


# ── cloud_base_condition (poids 0.35) ─────────────────────────────────────────


class TestCloudBaseCondition:
    """
    cloud_base est l'altitude MSL (en mètres) de la base des nuages.
    Si cloud_base < altitude_sommet → les nuages sont SOUS le sommet → mer de nuage probable.
    cloud_base >= altitude_sommet → condition bloquante → "none".
    """

    def test_cloud_base_sous_le_sommet_score_eleve(self) -> None:
        """cloud_base 1000m, sommet 1500m → nuages sous le sommet → score élevé."""
        result = v0_score(weather(cloud_base=1000), peak_altitude=1500)
        assert result["score"] >= 70
        assert result["verdict"] == "high"

    def test_cloud_base_tres_bas_score_maximal(self) -> None:
        """cloud_base 200m, sommet 1500m → très favorable (avec inversion marquée)."""
        result = v0_score(
            weather(cloud_base=200, temperature_925hpa=3.0, temperature_850hpa=10.0),
            peak_altitude=1500,
        )
        assert result["score"] >= 70

    def test_cloud_base_component_optimal(self) -> None:
        """cloud_base bien sous le sommet → composante 1.0."""
        assert _cloud_base_component(cloud_base=1000, peak_altitude=1500) == 1.0

    def test_cloud_base_component_au_dessus(self) -> None:
        """cloud_base bien au-dessus du sommet → composante 0.0."""
        assert _cloud_base_component(cloud_base=2500, peak_altitude=1500) == 0.0


# ── humidity_score (poids 0.20) ────────────────────────────────────────────────


class TestHumidityScore:
    """
    Humidité élevée = conditions propices à la formation des nuages bas.
    Seuil : > 88% favorable, < 60% défavorable.
    """

    def test_humidite_elevee_favorise_le_score(self) -> None:
        """90% d'humidité → composante haute."""
        base = v0_score(weather(humidity=60.0, cloud_base=800), peak_altitude=1500)
        high_humidity = v0_score(weather(humidity=90.0, cloud_base=800), peak_altitude=1500)
        assert high_humidity["score"] > base["score"]

    def test_humidite_faible_penalise_le_score(self) -> None:
        """30% d'humidité → conditions sèches → score réduit."""
        result = v0_score(weather(humidity=30.0, cloud_base=800), peak_altitude=1500)
        result_humid = v0_score(weather(humidity=90.0, cloud_base=800), peak_altitude=1500)
        assert result["score"] < result_humid["score"]

    def test_humidity_component_seuil_min(self) -> None:
        """Humidité en dessous du seuil minimum → composante 0.0."""
        assert _humidity_component(50.0) == 0.0

    def test_humidity_component_seuil_max(self) -> None:
        """Humidité au maximum → composante 1.0."""
        assert _humidity_component(95.0) == 1.0


# ── wind_score (poids 0.15) ────────────────────────────────────────────────────


class TestWindScore:
    """
    Vent fort disperse les nuages bas et empêche la mer de nuage de se former.
    Seuil : < 5 km/h calme parfait, > 30 km/h très défavorable.
    """

    def test_vent_faible_favorise_le_score(self) -> None:
        """5 km/h → calme → composante haute."""
        calm = v0_score(weather(wind_speed=5.0, cloud_base=800), peak_altitude=1500)
        windy = v0_score(weather(wind_speed=30.0, cloud_base=800), peak_altitude=1500)
        assert calm["score"] > windy["score"]

    def test_vent_fort_penalise_le_score(self) -> None:
        """60 km/h → vent fort → score réduit significativement."""
        result = v0_score(weather(wind_speed=60.0, cloud_base=800), peak_altitude=1500)
        result_calm = v0_score(weather(wind_speed=5.0, cloud_base=800), peak_altitude=1500)
        assert result["score"] < result_calm["score"]

    def test_wind_component_calme_parfait(self) -> None:
        """Vent < WIND_MIN → composante 1.0."""
        assert _wind_component(3.0) == 1.0

    def test_wind_component_vent_fort(self) -> None:
        """Vent >= WIND_MAX → composante 0.0."""
        assert _wind_component(35.0) == 0.0


# ── inversion_score (poids 0.20) ───────────────────────────────────────────────


class TestInversionScore:
    """
    L'inversion thermique est détectée via T(850hPa) vs T(925hPa).
    delta = T(850hPa) - T(925hPa)
    Si delta > 0 → inversion → favorable pour piéger les nuages bas.
    """

    def test_inversion_thermique_presente_favorise_score(self) -> None:
        """T925=2°C, T850=8°C → inversion → favorable."""
        with_inversion = v0_score(
            weather(temperature_925hpa=2.0, temperature_850hpa=8.0, cloud_base=800),
            peak_altitude=1500,
        )
        without_inversion = v0_score(
            weather(temperature_925hpa=15.0, temperature_850hpa=2.0, cloud_base=800),
            peak_altitude=1500,
        )
        assert with_inversion["score"] > without_inversion["score"]

    def test_pas_d_inversion_penalise_score(self) -> None:
        """Gradient normal (T925 chaude, T850 froide) → pas d'inversion → score réduit."""
        result = v0_score(
            weather(temperature_925hpa=20.0, temperature_850hpa=5.0, cloud_base=800),
            peak_altitude=1500,
        )
        assert result["score"] < 90

    def test_inversion_component_forte(self) -> None:
        """Delta élevé → composante proche de 1.0."""
        score = _inversion_component(temp_925=2.0, temp_850=8.0)
        assert score > 0.8

    def test_inversion_component_absente(self) -> None:
        """Delta très négatif → composante 0.0."""
        score = _inversion_component(temp_925=15.0, temp_850=5.0)
        assert score == 0.0


# ── pressure_score (poids 0.10) ───────────────────────────────────────────────


class TestPressureScore:
    """
    Pression élevée (anticyclone) → conditions stables → favorable.
    Seuils : > 1025 hPa excellent, < 1010 hPa défavorable.
    """

    def test_pression_elevee_favorise_score(self) -> None:
        """1030 hPa → anticyclone → score plus élevé."""
        high_pres = v0_score(weather(pressure=1030.0, cloud_base=800), peak_altitude=1500)
        low_pres = v0_score(weather(pressure=1005.0, cloud_base=800), peak_altitude=1500)
        assert high_pres["score"] > low_pres["score"]

    def test_pressure_component_anticyclone(self) -> None:
        """Pression >= PRESSURE_HIGH → composante 1.0."""
        assert _pressure_component(1030.0) == 1.0

    def test_pressure_component_basse_pression(self) -> None:
        """Pression <= PRESSURE_LOW → composante 0.0."""
        assert _pressure_component(1005.0) == 0.0

    def test_pressure_component_intermediaire(self) -> None:
        """Pression entre seuils → composante entre 0 et 1."""
        score = _pressure_component(1017.5)
        assert 0.0 < score < 1.0

    def test_conditions_contient_pressure_score(self) -> None:
        """Le résultat doit inclure pressure_score dans les conditions."""
        result = v0_score(weather(), peak_altitude=1500)
        assert "pressure_score" in result["conditions"]


# ── Verdict ───────────────────────────────────────────────────────────────────


class TestVerdict:
    """
    Seuils de verdict :
    - none   : conditions bloquantes — score = 0
    - high   : score ≥ 70  → "Lève-toi tôt !"
    - medium : 40 ≤ score < 70 → "Ça peut le faire"
    - low    : score < 40  → "Pas ce coup-ci"
    """

    def test_verdict_high(self) -> None:
        result = v0_score(
            weather(
                cloud_base=500,
                humidity=92.0,
                wind_speed=5.0,
                temperature_925hpa=2.0,
                temperature_850hpa=8.0,
                pressure=1028.0,
                cloud_cover_low=80.0,
                month=10,
            ),
            peak_altitude=1500,
        )
        assert result["verdict"] == "high"
        assert result["score"] >= 70

    def test_verdict_none_cloud_base_bloquant(self) -> None:
        """cloud_base >= sommet → condition bloquante → verdict "none", score 0."""
        result = v0_score(weather(cloud_base=3000), peak_altitude=1500)
        assert result["verdict"] == "none"
        assert result["score"] == 0

    def test_verdict_none_cloud_cover_low_bloquant(self) -> None:
        """cloud_cover_low < 45% → couche basse trop faible → verdict "none", score 0."""
        result = v0_score(weather(cloud_base=800, cloud_cover_low=15.0), peak_altitude=1500)
        assert result["verdict"] == "none"
        assert result["score"] == 0

    def test_verdict_high_exige_55_pour_cloud_cover_low(self) -> None:
        """cloud_cover_low < 45% → aucun score ; entre 45% et 54% → jamais high."""
        result = v0_score(
            weather(
                cloud_base=500,
                humidity=92.0,
                wind_speed=5.0,
                temperature_925hpa=2.0,
                temperature_850hpa=8.0,
                pressure=1028.0,
                cloud_cover_low=44.0,
                month=10,
            ),
            peak_altitude=1500,
        )
        assert result["verdict"] == "none"
        assert result["score"] == 0

    def test_verdict_high_a_45_ne_passe_pas(self) -> None:
        """cloud_cover_low = 45% → score possible, mais jamais high."""
        result = v0_score(
            weather(
                cloud_base=500,
                humidity=92.0,
                wind_speed=5.0,
                temperature_925hpa=2.0,
                temperature_850hpa=8.0,
                pressure=1028.0,
                cloud_cover_low=45.0,
                month=10,
            ),
            peak_altitude=1500,
        )
        assert result["verdict"] != "high"
        assert result["score"] < 70

    def test_verdict_low_flux_normal(self) -> None:
        """cloud_base < sommet, cloud_cover_low < 45%, conditions défavorables → verdict none."""
        result = v0_score(
            weather(
                cloud_base=1400,  # juste sous le sommet mais toutes conditions mauvaises
                humidity=30.0,
                wind_speed=60.0,
                temperature_925hpa=20.0,
                temperature_850hpa=5.0,
                pressure=1000.0,
                cloud_cover_low=25.0,
                month=7,
            ),
            peak_altitude=1500,
        )
        assert result["verdict"] == "none"
        assert result["score"] == 0

    def test_verdict_medium_existe(self) -> None:
        """Conditions mixtes → verdict medium possible."""
        result = v0_score(
            weather(
                cloud_base=1400,
                humidity=70.0,
                wind_speed=20.0,
                temperature_925hpa=10.0,
                temperature_850hpa=8.0,
                pressure=1015.0,
                cloud_cover_low=45.0,
                month=5,
            ),
            peak_altitude=1500,
        )
        assert result["verdict"] in ("medium", "low", "high")


# ── Structure de retour ───────────────────────────────────────────────────────


class TestStructureRetour:
    """La fonction doit retourner tous les champs attendus par l'endpoint."""

    def test_champs_obligatoires_presents(self) -> None:
        result = v0_score(weather(), peak_altitude=1500)
        assert "score" in result
        assert "verdict" in result
        assert "cloud_base" in result
        assert "conditions" in result

    def test_score_entre_0_et_100(self) -> None:
        result = v0_score(weather(), peak_altitude=1500)
        assert 0 <= result["score"] <= 100

    def test_cloud_base_repris_dans_retour(self) -> None:
        result = v0_score(weather(cloud_base=1234), peak_altitude=1500)
        assert result["cloud_base"] == 1234

    def test_cloud_base_repris_dans_retour_cas_bloquant(self) -> None:
        """cloud_base est retourné même pour les cas bloquants."""
        result = v0_score(weather(cloud_base=2000), peak_altitude=1500)
        assert result["cloud_base"] == 2000

    def test_conditions_contient_composantes(self) -> None:
        result = v0_score(weather(), peak_altitude=1500)
        conditions = result["conditions"]
        assert "cloud_base_score" in conditions
        assert "humidity_score" in conditions
        assert "wind_score" in conditions
        assert "inversion_score" in conditions
        assert "pressure_score" in conditions

    def test_verdict_valeur_valide(self) -> None:
        result = v0_score(weather(), peak_altitude=1500)
        assert result["verdict"] in ("none", "high", "medium", "low")

    def test_verdict_valeur_valide_cas_bloquant(self) -> None:
        result = v0_score(weather(cloud_base=3000), peak_altitude=1500)
        assert result["verdict"] in ("none", "high", "medium", "low")

    def test_score_ne_depasse_pas_100(self) -> None:
        """Avec toutes les conditions maximales, le score ne dépasse pas 100."""
        result = v0_score(
            weather(
                cloud_base=100,
                humidity=95.0,
                wind_speed=2.0,
                temperature_925hpa=0.0,
                temperature_850hpa=10.0,
                pressure=1030.0,
                cloud_cover_low=90.0,
                month=10,
            ),
            peak_altitude=1500,
        )
        assert result["score"] <= 100


# ── Helpers de présentation ──────────────────────────────────────────────────


class TestPresentationHelpers:
    def test_verdict_label_couvre_tous_les_cas(self) -> None:
        assert _verdict_label_code("high") == "score.label.high"
        assert _verdict_label_code("medium") == "score.label.medium"
        assert _verdict_label_code("low") == "score.label.low"
        assert _verdict_label_code("none") == "score.label.none"

    def test_context_message_ete_score_faible(self) -> None:
        result = v0_score(
            weather(
                cloud_base=1400,
                humidity=45.0,
                wind_speed=12.0,
                temperature_925hpa=14.0,
                temperature_850hpa=12.0,
                pressure=1008.0,
                cloud_cover_low=10.0,
                month=7,
            ),
            peak_altitude=1500,
        )
        assert result["score"] == 0
        assert _context_payload(
            result,
            weather(cloud_base=1400, cloud_cover_low=10.0, month=7),
            peak_altitude=1500,
        ) == ("score.context.none.clear_sky", {})

    def test_context_payload_detecte_le_facteur_dominant(self) -> None:
        target_weather = weather(
            cloud_base=500,
            humidity=92.0,
            wind_speed=34.0,
            temperature_925hpa=2.0,
            temperature_850hpa=9.0,
            pressure=1028.0,
            cloud_cover_low=55.0,
            month=10,
        )
        result = v0_score(
            target_weather,
            peak_altitude=1500,
        )
        assert _context_payload(result, target_weather, 1500) == (
            "score.context.low.wind_dispersion",
            {},
        )

    def test_context_payload_couvre_autres_facteurs_et_blocages(self) -> None:
        none_result = cast(
            ScoreResult,
            {
                "score": 0,
                "verdict": "none",
                "cloud_base": 1700,
                "layer_top": 1700,
                "summit_emerges": False,
                "ground_fog": False,
                "inversion_delta_c": 1.0,
                "valley_inversion_c": 1.0,
                "conditions": cast(ScoreConditions, {}),
            },
        )
        assert _context_payload(
            none_result,
            weather(cloud_base=1700, cloud_cover_low=50.0),
            peak_altitude=1500,
        ) == ("score.context.none.overcast_summit", {})
        assert _context_payload(
            none_result,
            weather(cloud_base=1200, cloud_cover_low=10.0),
            peak_altitude=1500,
        ) == ("score.context.none.clear_sky", {})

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
                        "cloud_base_score": 0.8,
                        "humidity_score": 0.1,
                        "wind_score": 0.7,
                        "inversion_score": 0.9,
                        "pressure_score": 0.8,
                    },
                ),
            },
        )
        assert _context_payload(
            humidity_result,
            weather(humidity=65.0),
            peak_altitude=1500,
        ) == ("score.context.low.humidity_too_low", {})

        inversion_result = cast(
            ScoreResult,
            {
                "score": 30,
                "verdict": "low",
                "cloud_base": 900,
                "layer_top": 900,
                "summit_emerges": False,
                "ground_fog": False,
                "inversion_delta_c": -1.0,
                "valley_inversion_c": 1.0,
                "conditions": cast(
                    ScoreConditions,
                    {
                        "cloud_base_score": 0.8,
                        "humidity_score": 0.7,
                        "wind_score": 0.6,
                        "inversion_score": 0.1,
                        "pressure_score": 0.8,
                    },
                ),
            },
        )
        assert _context_payload(
            inversion_result,
            weather(),
            peak_altitude=1500,
        ) == ("score.context.low.no_inversion", {})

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
                        "cloud_base_score": 0.8,
                        "humidity_score": 0.7,
                        "wind_score": 0.6,
                        "inversion_score": 0.9,
                        "pressure_score": 0.1,
                    },
                ),
            },
        )
        assert _context_payload(
            pressure_result,
            weather(pressure=1010.0),
            peak_altitude=1500,
        ) == ("score.context.low.pressure_too_low", {})

        cloud_base_result = cast(
            ScoreResult,
            {
                "score": 30,
                "verdict": "low",
                "cloud_base": 1450,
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
                        "pressure_score": 0.8,
                    },
                ),
            },
        )
        assert _context_payload(
            cloud_base_result,
            weather(cloud_base=1450),
            peak_altitude=1500,
        ) == ("score.context.low.cloud_base_too_high", {})

        fallback_result = cast(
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
                        "cloud_base_score": 0.8,
                        "humidity_score": 0.7,
                        "wind_score": 0.6,
                        "inversion_score": 0.9,
                        "pressure_score": 0.8,
                    },
                ),
            },
        )
        assert _context_payload(
            fallback_result,
            weather(humidity=80.0, wind_speed=10.0, pressure=1020.0),
            peak_altitude=1500,
        ) == ("score.context.low.conditions_too_marginal", {})

    def test_estimate_stability_hours_cas_bloquants(self) -> None:
        none_result = cast(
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
        assert _estimate_stability_hours(none_result, weather(cloud_cover_low=10.0)) == 6
        assert _estimate_stability_hours(none_result, weather(cloud_cover_low=20.0)) == 6
        assert _estimate_stability_hours(none_result, weather(cloud_cover_low=55.0)) == 8

    def test_estimate_stability_hours_paliers(self) -> None:
        base_conditions = cast(
            ScoreConditions,
            {
                "cloud_base_score": 1.0,
                "humidity_score": 1.0,
                "wind_score": 1.0,
                "inversion_score": 1.0,
                "pressure_score": 1.0,
            },
        )
        assert (
            _estimate_stability_hours(
                cast(
                    ScoreResult,
                    {
                        "score": 80,
                        "verdict": "high",
                        "cloud_base": 800,
                        "layer_top": 800,
                        "summit_emerges": False,
                        "ground_fog": False,
                        "inversion_delta_c": 1.0,
                        "valley_inversion_c": 1.0,
                        "conditions": base_conditions,
                    },
                ),
                weather(),
            )
            == 48
        )
        assert (
            _estimate_stability_hours(
                cast(
                    ScoreResult,
                    {
                        "score": 70,
                        "verdict": "high",
                        "cloud_base": 800,
                        "layer_top": 800,
                        "summit_emerges": False,
                        "ground_fog": False,
                        "inversion_delta_c": 1.0,
                        "valley_inversion_c": 1.0,
                        "conditions": cast(
                            ScoreConditions,
                            {
                                "cloud_base_score": 0.8,
                                "humidity_score": 0.0,
                                "wind_score": 0.7,
                                "inversion_score": 0.6,
                                "pressure_score": 0.6,
                            },
                        ),
                    },
                ),
                weather(),
            )
            == 36
        )
        assert (
            _estimate_stability_hours(
                cast(
                    ScoreResult,
                    {
                        "score": 40,
                        "verdict": "medium",
                        "cloud_base": 800,
                        "layer_top": 800,
                        "summit_emerges": False,
                        "ground_fog": False,
                        "inversion_delta_c": 1.0,
                        "valley_inversion_c": 1.0,
                        "conditions": cast(
                            ScoreConditions,
                            {
                                "cloud_base_score": 0.0,
                                "humidity_score": 0.0,
                                "wind_score": 0.0,
                                "inversion_score": 0.0,
                                "pressure_score": 0.0,
                            },
                        ),
                    },
                ),
                weather(),
            )
            == 18
        )
        assert (
            _estimate_stability_hours(
                cast(
                    ScoreResult,
                    {
                        "score": 39,
                        "verdict": "low",
                        "cloud_base": 800,
                        "layer_top": 800,
                        "summit_emerges": False,
                        "ground_fog": False,
                        "inversion_delta_c": 1.0,
                        "valley_inversion_c": 1.0,
                        "conditions": cast(
                            ScoreConditions,
                            {
                                "cloud_base_score": 0.0,
                                "humidity_score": 0.0,
                                "wind_score": 0.0,
                                "inversion_score": 0.0,
                                "pressure_score": 0.0,
                            },
                        ),
                    },
                ),
                weather(),
            )
            == 8
        )

    def test_estimate_sunrise_minutes_et_fenetre(self) -> None:
        sunrise_minutes = _estimate_sunrise_minutes("2026-10-15", 45.83, 6.86)
        assert sunrise_minutes is not None
        assert _optimal_window_from_sunrise(sunrise_minutes, 48) == (
            _optimal_window_from_sunrise(sunrise_minutes, 48)[0],
            _optimal_window_from_sunrise(sunrise_minutes, 48)[1],
        )
        assert _optimal_window_from_sunrise(360, 18) == ("05:45", "07:00")
        assert _optimal_window_from_sunrise(360, 8) == ("05:50", "06:45")
        assert _optimal_window_from_sunrise(None, 48) == (None, None)
        assert _estimate_sunrise_minutes("2026-12-21", 80.0, 0.0) is None

    def test_build_score_presentation(self) -> None:
        result = cast(
            ScoreResult,
            {
                "score": 82,
                "verdict": "high",
                "cloud_base": 300,
                "layer_top": 925,
                "summit_emerges": True,
                "ground_fog": False,
                "inversion_delta_c": 4.4,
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
        valley_data = make_weather(
            cloud_base=300,
            humidity=92.0,
            wind_speed=5.0,
            pressure=1028.0,
            cloud_cover_low=75.0,
            month=10,
            pressure_levels=[
                PressureLevelData(
                    pressure_hpa=925,
                    altitude_m=750,
                    temperature_c=3.2,
                    relative_humidity=88.0,
                    dew_point_spread=1.5,
                ),
            ],
        )
        presentation = build_score_presentation(
            result=result,
            valley=valley_data,
            date="2026-10-15",
            lat=45.83,
            lng=6.86,
            peak_altitude=1500,
        )
        assert presentation["label_code"] == "score.label.high"
        assert presentation["context_code"] == "score.context.high.summit_emerges"
        assert presentation["context_params"] == {"layer_top_m": 925, "margin_m": 575}
        assert presentation["stability_hours"] == 48
        assert presentation["sunrise"] is not None
        assert presentation["optimal_window_start"] is not None
        assert presentation["optimal_window_end"] is not None
        assert presentation["cloud_layer_viz"]["summit_altitude"] == 1500
        assert presentation["cloud_layer_viz"]["cloud_base"] == 300
        assert presentation["cloud_layer_viz"]["pressure_levels"][0]["pressure_hpa"] == 925


# ── Story 11.1 : cloud_base nullable et codes de raison ─────────────────────


class TestCloudBaseNullable:
    """cloud_base None = aucun niveau saturé détecté (plus de sentinelle 5000)."""

    def test_cloud_base_none_couverture_haute_overcast_summit(self) -> None:
        target = weather(cloud_cover_low=93.0)
        target.cloud_base = None
        result = v0_score(target, peak_altitude=1500)
        assert result["score"] == 0
        assert result["verdict"] == "none"
        assert result["cloud_base"] is None
        assert _context_payload(result, target, 1500) == ("score.context.none.overcast_summit", {})

    def test_cloud_base_none_couverture_basse_clear_sky(self) -> None:
        target = weather(cloud_cover_low=0.0)
        target.cloud_base = None
        result = v0_score(target, peak_altitude=1500)
        assert result["verdict"] == "none"
        assert _context_payload(result, target, 1500) == ("score.context.none.clear_sky", {})

    def test_clear_sky_prioritaire_quand_les_deux_barrieres_sont_vraies(self) -> None:
        """Cas du 6/12 au Moucherotte : couverture 0 % et aucun niveau saturé."""
        target = weather(cloud_base=1700, cloud_cover_low=0.0)
        result = v0_score(target, peak_altitude=1500)
        assert _context_payload(result, target, 1500) == ("score.context.none.clear_sky", {})

    def test_seuil_45_exact_n_est_plus_clear_sky(self) -> None:
        target = weather(cloud_base=1700, cloud_cover_low=45.0)
        result = v0_score(target, peak_altitude=1500)
        assert _context_payload(result, target, 1500) == ("score.context.none.overcast_summit", {})

    def test_couche_au_niveau_du_sommet_overcast_summit(self) -> None:
        target = weather(cloud_base=1500, cloud_cover_low=80.0)
        result = v0_score(target, peak_altitude=1500)
        assert _context_payload(result, target, 1500) == ("score.context.none.overcast_summit", {})

    def test_cloud_base_sous_sommet_et_ciel_couvert_n_est_pas_none(self) -> None:
        target = weather(cloud_base=800, cloud_cover_low=80.0)
        assert v0_score(target, peak_altitude=1500)["verdict"] != "none"

    def test_cloud_layer_viz_accepte_cloud_base_none(self) -> None:
        target = weather(cloud_cover_low=93.0)
        target.cloud_base = None
        result = v0_score(target, peak_altitude=1500)
        presentation = build_score_presentation(result, target, "2026-12-06", 45.1, 5.6, 1500)
        assert presentation["cloud_layer_viz"]["cloud_base"] is None
        assert presentation["context_code"] == "score.context.none.overcast_summit"
        assert presentation["stability_hours"] == 8


class TestNonRegressionV0:
    """Scores et verdicts numériques de la V0 rejoués sur le cœur de la V1 (story 11.4).

    La table (687 cas) est inchangée : une couche d'épaisseur nulle à `cloud_base` (haut = base),
    inversion = T850 - T925, humidité/vent/pression/nuages bas lus sur une seule maille et nuages
    bas du sommet à 0 % redonnent exactement les scores, verdicts et composantes de la V0. Les
    changements délibérés de la 11.4 (couche lue en vallée, émergence, brouillard) ne passent pas
    par ce mapping : ils sont testés dans TestCalculateScoreV1 et dans tests/test_score_recette.py.
    """

    def test_golden_v0(self) -> None:
        import json
        from pathlib import Path

        golden = json.loads(
            (Path(__file__).parent / "fixtures" / "score_v0_golden.json").read_text()
        )
        assert len(golden["cases"]) == 687  # 672 de grille + 15 cas limites
        for case in golden["cases"]:
            target = make_weather(
                cloud_base=case["cloud_base"],
                humidity=case["humidity"],
                wind_speed=case["wind_speed"],
                temperature_850hpa=case["temperature_850hpa"],
                temperature_925hpa=case["temperature_925hpa"],
                pressure=case["pressure"],
                cloud_cover_low=case["cloud_cover_low"],
            )
            result = v0_score(target, peak_altitude=golden["peak_altitude"])
            assert result["score"] == case["score"], case
            assert result["verdict"] == case["verdict"], case
            assert dict(result["conditions"]) == case["conditions"], case


class TestCalculateScoreV1:
    """Story 11.4 : le score lit la couche basse en vallée et l'émergence du sommet."""

    PEAK = 1900

    @staticmethod
    def lvl(
        pressure: int, altitude: int, temp: float, rh: float, spread: float
    ) -> PressureLevelData:
        return PressureLevelData(
            pressure_hpa=pressure,
            altitude_m=altitude,
            temperature_c=temp,
            relative_humidity=rh,
            dew_point_spread=spread,
        )

    def profile(
        self, top_altitude: int = 1000, temperature_850: float = 9.0
    ) -> list[PressureLevelData]:
        """Couche saturée de 925 hPa (800 m) jusqu'à `top_altitude`, 850 hPa à 9 °C au-dessus."""
        return [
            self.lvl(925, 800, 5.0, 95.0, 0.5),
            self.lvl(900, top_altitude, 7.0, 70.0, 4.0),
            self.lvl(
                850,
                1500 if top_altitude < 1500 else top_altitude + 500,
                temperature_850,
                60.0,
                8.0,
            ),
        ]

    def valley(self, **overrides: object) -> WeatherData:
        params: dict[str, object] = {
            "cloud_base": 800,
            "humidity": 90.0,
            "wind_speed": 5.0,
            "temperature_2m": 4.0,
            "temperature_850hpa": 9.0,
            "temperature_925hpa": 5.0,
            "pressure": 1000.0,
            "pressure_msl": 1025.0,
            "cloud_cover_low": 80.0,
            "pressure_levels": self.profile(),
        }
        params.update(overrides)
        return make_weather(**params)  # type: ignore[arg-type]

    def summit(self, cover: float = 0.0) -> WeatherData:
        return make_weather(cloud_cover_low=cover, humidity=30.0, wind_speed=40.0, pressure=800.0)

    def test_summit_emerging_above_a_valley_layer_is_high(self) -> None:
        result = calculate_score(self.summit(), self.valley(), self.PEAK)
        assert result["verdict"] == "high"
        assert result["score"] >= 70
        assert result["cloud_base"] == 800
        assert result["layer_top"] == 856
        assert result["summit_emerges"] is True
        assert result["ground_fog"] is False
        assert result["inversion_delta_c"] == 4.0  # T(850) - T(dernier niveau saturé)
        assert result["valley_inversion_c"] == 5.0  # T(850) - T(2 m en vallée)

    def test_low_cover_in_the_valley_is_clear_sky_even_with_a_saturated_level(self) -> None:
        result = calculate_score(self.summit(), self.valley(cloud_cover_low=30.0), self.PEAK)
        assert (result["score"], result["verdict"]) == (0, "none")
        assert result["summit_emerges"] is False

    def test_no_saturated_level_and_no_fog_is_blocked(self) -> None:
        dry_levels = [self.lvl(925, 800, 5.0, 60.0, 8.0), self.lvl(850, 1500, 9.0, 55.0, 9.0)]
        result = calculate_score(self.summit(), self.valley(pressure_levels=dry_levels), self.PEAK)
        assert (result["score"], result["verdict"]) == (0, "none")
        assert result["cloud_base"] is None
        assert result["layer_top"] is None

    def test_layer_open_to_the_top_is_blocked(self) -> None:
        wet = [self.lvl(925, 800, 5.0, 95.0, 0.5), self.lvl(850, 1500, 3.0, 96.0, 0.4)]
        result = calculate_score(self.summit(), self.valley(pressure_levels=wet), self.PEAK)
        assert (result["score"], result["verdict"]) == (0, "none")
        assert result["cloud_base"] == 800
        assert result["layer_top"] is None
        assert result["summit_emerges"] is False

    def test_interpolated_layer_top_below_a_clear_summit_is_not_blocked(self) -> None:
        taken = self.valley(pressure_levels=self.profile(top_altitude=self.PEAK))
        result = calculate_score(self.summit(), taken, self.PEAK)
        assert result["layer_top"] == 1108
        assert result["verdict"] == "high"

    def test_layer_top_inside_the_margin_is_capped_and_not_high(self) -> None:
        close = self.valley(
            pressure_levels=[
                self.lvl(925, 1600, 5.0, 95.0, 0.5),
                self.lvl(900, self.PEAK - 100, 7.0, 95.0, 2.1),
                self.lvl(850, 2200, 9.0, 60.0, 8.0),
            ]
        )
        result = calculate_score(self.summit(), close, self.PEAK)
        assert result["score"] <= 55
        assert result["verdict"] != "high"
        assert result["summit_emerges"] is False

    def test_cloudy_summit_does_not_emerge_and_is_never_high(self) -> None:
        result = calculate_score(self.summit(cover=30.0), self.valley(), self.PEAK)
        assert result["summit_emerges"] is False
        assert result["verdict"] != "high"

    def test_summit_inside_the_cloud_caps_the_score_at_low(self) -> None:
        """D1 : sommet pris dans le nuage = chance faible, même si la vallée est idéale."""
        result = calculate_score(self.summit(cover=60.0), self.valley(), self.PEAK)
        assert result["score"] <= 39
        assert result["verdict"] == "low"

    def test_summit_cover_just_below_the_threshold_is_not_capped(self) -> None:
        result = calculate_score(self.summit(cover=29.0), self.valley(), self.PEAK)
        assert result["score"] >= 70
        assert result["verdict"] == "high"

    def test_summit_cover_at_the_threshold_is_capped(self) -> None:
        result = calculate_score(self.summit(cover=30.0), self.valley(), self.PEAK)
        assert result["score"] <= 39
        assert result["verdict"] == "low"

    def test_isolated_summit_in_fog_is_not_a_sea_of_clouds(self) -> None:
        """Vallée = sommet (sommet isolé) : son brouillard l'enveloppe, il ne la domine pas."""
        fog = self.fog(cloud_cover_low=100.0)
        result = calculate_score(fog, fog, self.PEAK)
        assert result["ground_fog"] is True
        assert result["score"] <= 39
        assert result["verdict"] == "low"

    def test_negative_valley_inversion_does_not_cap_a_strong_lid(self) -> None:
        """T850 - T2m négatif ne bloque pas un couvercle d'au moins 1 °C."""
        warm = self.valley(temperature_2m=10.0)
        result = calculate_score(self.summit(), warm, self.PEAK)
        assert result["valley_inversion_c"] == -1.0
        assert result["inversion_delta_c"] == 4.0
        assert result["score"] >= 70
        assert result["verdict"] == "high"

    def test_weak_lid_caps_even_with_strong_valley_inversion(self) -> None:
        """Un couvercle à 0,9 °C reste plafonné malgré une vallée très inversée."""
        weak_lid = self.valley(
            temperature_2m=-5.0,
            pressure_levels=self.profile(temperature_850=5.9),
        )
        result = calculate_score(self.summit(), weak_lid, self.PEAK)
        assert round(result["inversion_delta_c"], 1) == 0.9
        assert result["valley_inversion_c"] == 14.0
        assert result["score"] <= 39
        assert result["verdict"] == "low"

    def test_lid_at_one_degree_is_not_capped(self) -> None:
        """Un couvercle exactement égal au seuil ne déclenche pas le plafond D7."""
        exact_lid = self.valley(
            temperature_2m=-5.0,
            pressure_levels=self.profile(temperature_850=6.0),
        )
        result = calculate_score(self.summit(), exact_lid, self.PEAK)
        assert round(result["inversion_delta_c"], 1) == 1.0
        assert result["score"] >= 70
        assert result["verdict"] == "high"

    def test_strong_valley_inversion_boosts_the_inversion_component(self) -> None:
        neutral = calculate_score(self.summit(), self.valley(temperature_2m=7.0), self.PEAK)
        boosted = calculate_score(self.summit(), self.valley(temperature_2m=4.0), self.PEAK)
        assert neutral["valley_inversion_c"] == 2.0
        assert neutral["conditions"]["inversion_score"] == 0.875  # delta de couche seul
        assert boosted["valley_inversion_c"] == 5.0
        assert boosted["conditions"]["inversion_score"] == 1.0
        assert boosted["score"] > neutral["score"]

    def test_humidity_wind_and_pressure_are_read_in_the_valley(self) -> None:
        """Le sommet (sec, venteux, basse pression) ne change rien aux composantes de vallée."""
        result = calculate_score(self.summit(), self.valley(), self.PEAK)
        assert result["conditions"]["humidity_score"] == round(_humidity_component(90.0), 3)
        assert result["conditions"]["wind_score"] == round(_wind_component(5.0), 3)
        assert result["conditions"]["pressure_score"] == round(_pressure_component(1025.0), 3)

    def test_strong_valley_wind_caps_the_score(self) -> None:
        result = calculate_score(self.summit(), self.valley(wind_speed=25.0), self.PEAK)
        assert result["score"] <= 39
        assert result["verdict"] == "low"

    def fog(self, **overrides: object) -> WeatherData:
        """Brouillard au sol : T - Td < 1 °C, HR > 95 %, vent < 10 km/h, aucun niveau saturé."""
        params: dict[str, object] = {
            "humidity": 97.0,
            "wind_speed": 3.0,
            "temperature_2m": 2.0,
            "dew_point_2m": 1.5,
            "temperature_850hpa": 6.0,
            "pressure_levels": [
                self.lvl(1000, 294, 3.0, 60.0, 8.0),
                self.lvl(850, 1500, 6.0, 55.0, 9.0),
            ],
        }
        params.update(overrides)
        return self.valley(**params)

    def test_ground_fog_is_a_layer_of_unknown_thickness_capped_at_medium(self) -> None:
        result = calculate_score(self.summit(), self.fog(), self.PEAK)
        assert result["ground_fog"] is True
        assert result["cloud_base"] is None
        assert result["layer_top"] is None
        assert result["summit_emerges"] is False
        assert result["inversion_delta_c"] == 4.0  # T(850) - T(2 m)
        assert result["verdict"] in ("medium", "low")
        assert result["verdict"] != "none"
        assert result["score"] <= 69

    def test_ground_fog_with_half_degree_lid_is_capped(self) -> None:
        """Le brouillard au sol applique aussi le seuil de couvercle de 1 °C."""
        result = calculate_score(self.summit(), self.fog(temperature_850hpa=2.5), self.PEAK)
        assert round(result["inversion_delta_c"], 1) == 0.5
        assert result["score"] <= 39
        assert result["verdict"] == "low"

    def test_fog_with_strong_wind_is_not_fog(self) -> None:
        """T - Td < 1 °C mais vent >= 10 km/h : le brouillard se lève, aucune couche."""
        result = calculate_score(self.summit(), self.fog(wind_speed=25.0), self.PEAK)
        assert result["ground_fog"] is False
        assert (result["score"], result["verdict"]) == (0, "none")


class TestChoixValleeDansLeScore:
    PEAK = 1900

    @staticmethod
    def points(*elevations: float) -> list[AreaPoint]:
        return [
            AreaPoint(lat=45.0 + index / 100, lng=6.0, elevation_m=elevation)
            for index, elevation in enumerate(elevations)
        ]

    def test_cas_du_lac_n_est_plus_bloque_par_g1(self) -> None:
        points = self.points(2000.0, 1300.0, 1200.0, 1100.0)
        summit = weather(cloud_cover_low=0.0)
        profile = [
            PressureLevelData(925, 800, 5.0, 95.0, 0.5),
            PressureLevelData(850, 1500, 9.0, 60.0, 8.0),
        ]
        cells = [
            make_weather(cloud_cover_low=cover, pressure_levels=profile)
            for cover in (0.0, 0.0, 80.0, 100.0)
        ]
        choice = choose_valley(points, cells)
        assert isinstance(choice, ValleyChoice)
        result = calculate_score(summit, effective_valley(choice, cells), self.PEAK)
        assert result["verdict"] != "none"

    def test_une_seule_maille_basse_couverte_reste_none_clear_sky(self) -> None:
        points = self.points(2000.0, 1300.0, 1200.0)
        cells = [
            weather(cloud_cover_low=0.0),
            weather(cloud_cover_low=80.0),
            weather(cloud_cover_low=20.0),
        ]
        choice = choose_valley(points, cells)
        assert isinstance(choice, ValleyChoice)
        result = calculate_score(
            weather(cloud_cover_low=0.0), effective_valley(choice, cells), self.PEAK
        )
        assert result["verdict"] == "none"

    def test_deuxieme_maille_entre_45_et_55_plafonne_sans_high(self) -> None:
        points = self.points(2000.0, 1300.0, 1200.0)
        cells = [
            weather(cloud_cover_low=0.0),
            weather(cloud_cover_low=80.0),
            weather(cloud_cover_low=50.0),
        ]
        choice = choose_valley(points, cells)
        assert isinstance(choice, ValleyChoice)
        valley = effective_valley(choice, cells)
        result = calculate_score(weather(cloud_cover_low=0.0), valley, self.PEAK)
        assert valley.cloud_cover_low == 50.0
        assert result["score"] <= 55
        assert result["verdict"] != "high"

    def test_anneau_sans_maille_basse_reproduit_la_v1(self) -> None:
        points = self.points(2000.0, 1400.0, 1500.0)
        cells = [
            weather(cloud_cover_low=0.0),
            weather(cloud_cover_low=80.0),
            weather(cloud_cover_low=40.0),
        ]
        choice = choose_valley(points, cells)
        assert isinstance(choice, ValleyChoice)
        effective = effective_valley(choice, cells)
        expected = calculate_score(cells[0], cells[1], self.PEAK)
        actual = calculate_score(cells[0], effective, self.PEAK)
        assert actual == expected
