"""Schémas Pydantic v2 — endpoint score."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.domain.forecast_horizon import ForecastReliability


class PressureLevelSchema(BaseModel):
    pressure_hpa: int = Field(description="Niveau de pression en hPa")
    altitude_m: int = Field(description="Altitude MSL du niveau en mètres")
    temperature_c: float = Field(description="Température au niveau de pression en °C")
    relative_humidity: float = Field(description="Humidité relative au niveau de pression (%)")
    dew_point_spread: float = Field(description="Écart température/point de rosée en °C")


class ScoreCloudLayerVizSchema(BaseModel):
    summit_altitude: int = Field(description="Altitude du sommet en mètres")
    cloud_base: int | None = Field(
        description=(
            "Altitude MSL de la base de la couche basse de la VALLÉE (maille la plus basse de "
            "la zone), en mètres ; null si aucun niveau saturé en vallée"
        )
    )
    pressure_levels: list[PressureLevelSchema] = Field(
        default_factory=list,
        description=(
            "Profil vertical de la VALLÉE (niveaux au-dessus du sol de la vallée, altitudes MSL) "
            "utilisé pour le diagramme couche/sommet"
        ),
    )


class ScoreConditionsSchema(BaseModel):
    cloud_base_score: float = Field(description="Composante cloud_base (0.0-1.0)")
    humidity_score: float = Field(description="Composante humidité (0.0-1.0)")
    wind_score: float = Field(description="Composante vent (0.0-1.0)")
    inversion_score: float = Field(description="Composante inversion thermique (0.0-1.0)")
    pressure_score: float = Field(description="Composante pression atmosphérique (0.0-1.0)")
    cloud_base_m: int | None = Field(
        description="Base de la couche basse de la vallée en mètres, null si aucun niveau saturé"
    )
    layer_top_m: int | None = Field(
        description=(
            "Haut estimé (interpolé entre niveaux de pression) de la couche basse de la vallée "
            "en mètres ; null si aucune couche, "
            "brouillard au sol ou couche ouverte vers le haut"
        )
    )
    humidity_pct: float = Field(description="Humidité relative 2m en vallée en %")
    wind_speed_kmh: float = Field(description="Vitesse du vent 10m en vallée en km/h")
    inversion_delta_c: float = Field(
        description=(
            "Inversion au-dessus de la couche basse de la vallée en °C "
            "(T du niveau supérieur - T du dernier niveau saturé) ; 0.0 si non mesurable"
        )
    )
    inversion_detected: bool = Field(
        description="Couvercle au-dessus de la couche basse : T 850 hPa − T haut de couche >= 1 °C"
    )
    valley_inversion_c: float = Field(description="T 850 hPa - T 2 m en vallée, en °C")
    pressure_hpa: float = Field(description="Pression ramenée au niveau de la mer en vallée (hPa)")
    cloud_cover_low_pct: float = Field(description="Couverture nuageuse basse en vallée en %")


class ScoreResponse(BaseModel):
    available: Literal[True] = Field(
        default=True, description="Toujours true : la cellule est calculée"
    )
    score: int = Field(ge=0, le=100, description="Score de probabilité en %")
    verdict: str = Field(description="none | high | medium | low")
    label_code: str = Field(description="Clé i18n stable associée au verdict")
    context_code: str = Field(description="Clé i18n stable du message contextuel")
    context_params: dict[str, str | int | float | bool | None] = Field(
        default_factory=dict,
        description="Paramètres interpolables pour le message contextuel",
    )
    cloud_base: int | None = Field(
        description=(
            "Base de la couche basse de la vallée en mètres ; null = aucune couche mesurée "
            "(jamais une valeur par défaut)"
        )
    )
    peak_slug: str = Field(description="Slug du sommet pour le deep link")
    prediction_id: str = Field(
        description="Id de la prédiction persistée, référencée par une validation terrain"
    )
    optimal_window_start: str | None = Field(
        default=None,
        description="Début de la fenêtre optimale (HH:MM local)",
    )
    optimal_window_end: str | None = Field(
        default=None,
        description="Fin de la fenêtre optimale (HH:MM local)",
    )
    sunrise: str | None = Field(
        default=None,
        description="Heure estimée du lever du soleil (HH:MM local)",
    )
    stability_hours: int = Field(description="Stabilité estimée de la prévision en heures")
    horizon_days: int = Field(
        description=(
            "Écart en jours calendaires Europe/Paris entre aujourd'hui et la date demandée "
            "(0 = aujourd'hui, négatif pour un jour passé)"
        )
    )
    forecast_reliability: ForecastReliability = Field(
        description=(
            "full jusqu'à J+2 inclus ; trend au-delà : le verdict reste celui de la formule mais "
            "n'est qu'une tendance, l'app avertit (story 12.6)"
        )
    )
    conditions: ScoreConditionsSchema
    cloud_layer_viz: ScoreCloudLayerVizSchema
    peak_name: str
    peak_altitude: int
    peak_region: str | None = None


class UnavailableScoreCell(BaseModel):
    """Cellule horaire non calculable : une donnée critique manque chez le fournisseur.

    Ce n'est pas un verdict météo : ni score, ni verdict, ni code de raison météo.
    Aucune ligne `predictions` n'existe pour cette cellule.
    """

    available: Literal[False] = False
    score: None = None
    reason_code: str = Field(
        default="score.unavailable.weather_incomplete",
        description="Clé i18n stable : donnée météo incomplète",
    )
    missing_field: str = Field(description="Variable fournisseur absente ou invalide")


class WeekScoreResponse(BaseModel):
    """Ensemble complet des scores horaires utiles pour une semaine."""

    by_date: dict[
        str,
        dict[
            int, Annotated[ScoreResponse | UnavailableScoreCell, Field(discriminator="available")]
        ],
    ]
