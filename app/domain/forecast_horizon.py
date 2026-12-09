"""Horizon de prévision (story 12.6) : règles pures, sans I/O.

Le score est jugé fiable de J0 à J+2 (jour calendaire Europe/Paris). Au-delà, le verdict reste
celui de la formule (règle D1 : pas de verdict « incertain ») mais la réponse le signale comme
une tendance, pour que l'app avertisse. Les modèles météo perdent leur précision sur la couche
basse et l'inversion après deux ou trois jours : le banc de vérité ne valide que J0 à J+2.
"""

from typing import Literal
from datetime import date, datetime

from app.domain.score_context import PARIS_TZ

FULL_RELIABILITY_MAX_DAYS = 2

ForecastReliability = Literal["full", "trend"]


def horizon_days(target_date: date, now: datetime) -> int:
    """Écart en jours calendaires Paris entre `now` et `target_date` (0 = aujourd'hui).

    Négatif pour un jour passé (la semaine peut commencer la veille en UTC).
    """
    return (target_date - now.astimezone(PARIS_TZ).date()).days


def forecast_reliability(days: int) -> ForecastReliability:
    """`full` jusqu'à J+2 inclus (et pour un jour passé), `trend` au-delà."""
    return "full" if days <= FULL_RELIABILITY_MAX_DAYS else "trend"
