"""
Interface abstraite WeatherProvider.

Tout provider météo doit implémenter cette interface.
L'algo de score ne connaît que WeatherData — jamais le provider concret.

WeatherData — champs normalisés :
  cloud_base          : int | None  altitude de la base des nuages MSL (mètres), déduite par
                        Skew-T ; None = aucun niveau saturé détecté (pas une altitude)
  humidity            : float  humidité relative 2m en % (0-100)
  wind_speed          : float  vitesse du vent 10m en km/h
  temperature_2m      : float  température surface 2m (°C) — story 11.4 : critique (indicateur
                        d'inversion de vallée, règle du brouillard au sol)
  temperature_850hpa  : float  température à ~1500m / 850 hPa (°C)
  temperature_925hpa  : float  température à ~800m / 925 hPa (°C) — pour inversion
  pressure            : float  pression de surface en hPa
  cloud_cover_low     : float  couverture nuageuse basse en % (0-100)
  month               : int    mois de la prévision (1-12) — pour la saisonnalité
  pressure_levels     : list   profil vertical (PressureLevelData) des niveaux situés au-dessus
                        du sol de la maille + 50 m (les niveaux souterrains sont écartés)
  pressure_msl        : float  pression ramenée au niveau de la mer (hPa) — story 11.4 : critique
                        (composante pression lue en vallée)
  dew_point_2m        : float  point de rosée 2 m (°C), formule de Magnus depuis temperature_2m
                        et relative_humidity_2m — story 11.4 : critique (règle du brouillard)
  cloud_cover         : float | None  couverture nuageuse totale en % — informatif, jamais lu
                        par le score (le seul champ qui peut valoir None)

Aucune valeur par défaut : une donnée critique absente lève WeatherDataIncompleteError.

Zone (story 11.3) : get_forecast_area renvoie le sommet et un anneau de 8 points à 8 km, en un
seul appel. La zone effective conserve le profil de la maille basse la plus basse ; `valley`
porte ce profil avec les nuages bas représentatifs de toute la zone.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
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
    temperature_2m: float
    temperature_850hpa: float
    temperature_925hpa: float
    pressure: float
    pressure_msl: float
    dew_point_2m: float
    cloud_cover_low: float
    month: int
    pressure_levels: list[PressureLevelData] = field(default_factory=list)
    cloud_cover: float | None = None


@dataclass
class AreaPoint:
    """Une maille de la zone : coordonnées demandées et altitude DEM 90 m du point (m)."""

    lat: float
    lng: float
    elevation_m: float


@dataclass
class ForecastArea:
    """Une heure sur toute la zone, telle que le provider la renvoie.

    `points` et `weather` sont parallèles ; l'indice 0 est le sommet, les suivants sont l'anneau
    (du nord, puis tous les 45 degrés dans le sens horaire), sans les mailles dont l'altitude
    manque. Une maille dont une donnée critique manque est une UnavailableWeather : elle
    n'invalide pas les autres.
    """

    points: list[AreaPoint]
    weather: list[WeatherData | UnavailableWeather]


@dataclass
class WeekForecastArea:
    """Sept jours sur toute la zone, en un appel provider.

    `cells[date][hour]` est parallèle à `points`, comme `ForecastArea.weather`.
    """

    points: list[AreaPoint]
    cells: dict[str, dict[int, list[WeatherData | UnavailableWeather]]]


@dataclass(frozen=True)
class ValleyCache:
    """Relief mémorisé pour reconstruire une zone multi-mailles sans profil complet."""

    valley_index: int
    valley: AreaPoint
    low_cells: tuple[AreaPoint, ...]


@dataclass
class ZoneForecast:
    """Sommet et vallée effective pour une heure : sortie du service.

    `valley` est le profil de la maille basse la plus basse, avec les nuages bas égaux à la valeur
    représentative de la zone.
    """

    summit_point: AreaPoint
    valley_point: AreaPoint
    summit: WeatherData
    valley: WeatherData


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

    @abstractmethod
    async def get_forecast_area(
        self,
        lat: float,
        lng: float,
        date: str,
        hour: int = 6,
        valley: AreaPoint | None = None,
    ) -> ForecastArea:
        """Retourne une heure pour le sommet et l'anneau de 8 points à 8 km, en un seul appel.

        Les mailles dont une donnée critique manque sont renvoyées en UnavailableWeather.
        Avec `valley` (vallée déjà connue), seuls sommet et vallée sont interrogés : les points
        renvoyés sont [sommet, vallée] (story 11.4, quota Open-Meteo).
        """

    @abstractmethod
    async def get_week_forecast_area(
        self,
        lat: float,
        lng: float,
        start_date: str,
        hours: tuple[int, ...],
        valley: AreaPoint | None = None,
    ) -> WeekForecastArea:
        """Retourne les heures utiles de sept jours pour toute la zone, en un seul appel.

        Même règle `valley` que get_forecast_area.
        """

    @abstractmethod
    async def get_low_cloud_cover(
        self,
        points: Sequence[AreaPoint],
        start_date: str,
        end_date: str,
        hours: tuple[int, ...],
    ) -> dict[str, dict[int, list[float | UnavailableWeather]]]:
        """Retourne uniquement `cloud_cover_low` pour plusieurs mailles et créneaux."""
