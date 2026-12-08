"""
Interface abstraite WeatherProvider.

Tout provider météo doit implémenter cette interface.
L'algo de score ne connaît que WeatherData — jamais le provider concret.

WeatherData — champs normalisés :
  cloud_base          : int | None  altitude de la base des nuages MSL (mètres), déduite par
                        Skew-T ; None = aucun niveau saturé détecté (pas une altitude)
  humidity            : float  humidité relative 2m en % (0-100)
  wind_speed          : float  vitesse du vent 10m en km/h
  temperature_2m      : float | None  température surface 2m (°C), non utilisée par le calcul
                        (donc non critique : None si absente)
  temperature_850hpa  : float  température à ~1500m / 850 hPa (°C)
  temperature_925hpa  : float  température à ~800m / 925 hPa (°C) — pour inversion
  pressure            : float  pression de surface en hPa
  cloud_cover_low     : float  couverture nuageuse basse en % (0-100)
  month               : int    mois de la prévision (1-12) — pour la saisonnalité
  pressure_levels     : list   profil vertical complet (PressureLevelData)

Aucune valeur par défaut : une donnée absente lève WeatherDataIncompleteError.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class PressureLevelData:
    pressure_hpa: int
    altitude_m: int  # géopotentiel MSL
    temperature_c: float
    relative_humidity: float
    dew_point_spread: float  # T - Td


class WeatherDataIncompleteError(Exception):
    """Une donnée utilisée par le calcul est absente ou invalide dans la réponse du fournisseur.

    `field` porte le nom de la variable fournisseur concernée (ex: "cloud_cover_low").
    """

    def __init__(self, field: str) -> None:
        super().__init__(f"Donnée météo absente ou invalide : {field}")
        self.field = field


@dataclass
class UnavailableWeather:
    """Cellule horaire dont une donnée critique manque : aucun score ne doit en être déduit."""

    missing_field: str


@dataclass
class WeatherData:
    cloud_base: int | None
    humidity: float
    wind_speed: float
    temperature_2m: float | None
    temperature_850hpa: float
    temperature_925hpa: float
    pressure: float
    cloud_cover_low: float
    month: int
    pressure_levels: list[PressureLevelData] = field(default_factory=list)


class WeatherProvider(ABC):
    @abstractmethod
    async def get_forecast(self, lat: float, lng: float, date: str, hour: int = 6) -> WeatherData:
        """
        Retourne les données météo normalisées pour une coordonnée et une date.

        Args:
            lat  : latitude (ex: 45.8326)
            lng  : longitude (ex: 6.8652)
            date : date ISO 8601 (ex: "2026-10-15")
            hour : heure locale (0-23), défaut 6h (optimal pour mer de nuage)

        Returns:
            WeatherData normalisé — même structure quel que soit le provider

        Raises:
            WeatherDataIncompleteError : une donnée utilisée par le calcul est absente
        """

    @abstractmethod
    async def get_week_forecast(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, WeatherData | UnavailableWeather]]:
        """Retourne les prévisions utiles de sept jours en un appel provider.

        Une cellule dont une donnée critique manque est renvoyée en UnavailableWeather.
        """
