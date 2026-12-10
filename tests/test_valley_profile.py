"""
Tests des fonctions pures du profil de vallée (story 11.3).

Couvre :
- ring_points : anneau de 8 points à 8 km autour du sommet (D3)
- dew_point_magnus : point de rosée recalculé depuis T et HR
- is_underground : niveau de pression situé sous le sol de la maille (+ 50 m)
- select_valley : la maille la plus basse sert de vallée
"""

import math

import pytest

from app.domain.valley_profile import (
    LOW_CELL_MIN_DROP_M,
    RING_POINT_COUNT,
    RING_RADIUS_KM,
    UNDERGROUND_MARGIN_M,
    ValleyChoice,
    choose_valley,
    choose_valley_from_covers,
    dew_point_magnus,
    effective_valley,
    is_underground,
    low_cell_indices,
    ring_points,
    select_valley,
)
from app.domain.weather_types import AreaPoint, UnavailableWeather, WeatherData


def _weather(cloud_cover_low: float) -> WeatherData:
    return WeatherData(
        cloud_base=1000,
        humidity=90.0,
        wind_speed=5.0,
        temperature_2m=0.0,
        temperature_850hpa=4.0,
        temperature_925hpa=2.0,
        pressure=950.0,
        pressure_msl=1030.0,
        dew_point_2m=-1.0,
        cloud_cover_low=cloud_cover_low,
        month=12,
    )


def _points(*elevations: float) -> list[AreaPoint]:
    return [
        AreaPoint(lat=45.0 + index / 100, lng=6.0, elevation_m=elevation)
        for index, elevation in enumerate(elevations)
    ]


def _distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distance haversine, indépendante du code testé."""
    radius = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_lambda = math.radians(lng2 - lng1)
    y = math.sin(d_lambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lambda)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class TestRingPoints:
    def test_constantes_du_plan(self) -> None:
        assert RING_POINT_COUNT == 8
        assert RING_RADIUS_KM == 8.0

    def test_huit_points_par_defaut(self) -> None:
        assert len(ring_points(45.147603, 5.639453)) == 8

    def test_chaque_point_est_a_8_km(self) -> None:
        for lat, lng in ring_points(45.147603, 5.639453):
            assert _distance_km(45.147603, 5.639453, lat, lng) == pytest.approx(8.0, abs=0.05)

    def test_points_repartis_tous_les_45_degres_depuis_le_nord(self) -> None:
        points = ring_points(45.147603, 5.639453)
        bearings = [_bearing_deg(45.147603, 5.639453, lat, lng) for lat, lng in points]
        for index, bearing in enumerate(bearings):
            assert bearing == pytest.approx(index * 45.0, abs=0.2) or bearing == pytest.approx(
                360.0, abs=0.2
            )

    def test_coordonnees_arrondies_a_4_decimales(self) -> None:
        for lat, lng in ring_points(45.147603, 5.639453):
            assert lat == round(lat, 4)
            assert lng == round(lng, 4)

    def test_resultat_deterministe(self) -> None:
        assert ring_points(45.8326, 6.8652) == ring_points(45.8326, 6.8652)

    def test_rayon_et_nombre_personnalises(self) -> None:
        points = ring_points(45.0, 6.0, radius_km=4.0, count=4)
        assert len(points) == 4
        assert _distance_km(45.0, 6.0, *points[1]) == pytest.approx(4.0, abs=0.05)

    def test_longitude_ramenee_dans_la_plage_autour_de_l_antimeridien(self) -> None:
        points = ring_points(0.0, 179.99)
        assert all(-180.0 <= lng <= 180.0 for _, lng in points)

    def test_nombre_de_points_invalide(self) -> None:
        with pytest.raises(ValueError):
            ring_points(45.0, 6.0, count=0)

    def test_rayon_invalide(self) -> None:
        with pytest.raises(ValueError):
            ring_points(45.0, 6.0, radius_km=0.0)


class TestDewPointMagnus:
    def test_saturation_point_de_rosee_egal_temperature(self) -> None:
        assert dew_point_magnus(5.0, 100.0) == pytest.approx(5.0, abs=1e-9)

    def test_valeurs_de_reference(self) -> None:
        # Relevé Open-Meteo du 6/12/2026 à 12 h, Grenoble 950 hPa : T 0,8 °C, HR 99 %, Td 0,7 °C
        assert dew_point_magnus(0.8, 99.0) == pytest.approx(0.7, abs=0.1)
        # Moucherotte 925 hPa : T 7,3 °C, HR 46 %, Td -3,7 °C
        assert dew_point_magnus(7.3, 46.0) == pytest.approx(-3.7, abs=0.15)

    def test_air_sec_point_de_rosee_bien_sous_la_temperature(self) -> None:
        assert dew_point_magnus(20.0, 30.0) < 3.0

    def test_humidite_nulle_ne_plante_pas(self) -> None:
        assert dew_point_magnus(5.0, 0.0) < -50.0

    def test_humidite_negative_invalide(self) -> None:
        with pytest.raises(ValueError):
            dew_point_magnus(5.0, -1.0)

    def test_humidite_superieure_a_100_invalide(self) -> None:
        with pytest.raises(ValueError):
            dew_point_magnus(5.0, 100.5)

    def test_entrees_non_finies_invalides(self) -> None:
        with pytest.raises(ValueError):
            dew_point_magnus(float("nan"), 50.0)
        with pytest.raises(ValueError):
            dew_point_magnus(5.0, float("inf"))


class TestIsUnderground:
    def test_marge_de_50_m(self) -> None:
        assert UNDERGROUND_MARGIN_M == 50

    def test_niveau_sous_la_maille(self) -> None:
        assert is_underground(altitude_m=916.0, elevation_m=1862.0) is True

    def test_niveau_juste_sous_le_seuil_est_exclu(self) -> None:
        assert is_underground(altitude_m=1911.9, elevation_m=1862.0) is True

    def test_niveau_exactement_au_seuil_est_conserve(self) -> None:
        assert is_underground(altitude_m=1912.0, elevation_m=1862.0) is False

    def test_niveau_au_dessus_du_sol(self) -> None:
        assert is_underground(altitude_m=2060.0, elevation_m=1862.0) is False

    def test_niveau_entre_le_sol_et_la_marge_est_exclu(self) -> None:
        assert is_underground(altitude_m=1880.0, elevation_m=1862.0) is True


class TestSelectValley:
    def test_choisit_la_maille_la_plus_basse(self) -> None:
        points = [
            AreaPoint(lat=45.15, lng=5.64, elevation_m=1862.0),
            AreaPoint(lat=45.22, lng=5.64, elevation_m=1161.0),
            AreaPoint(lat=45.20, lng=5.72, elevation_m=215.0),
            AreaPoint(lat=45.12, lng=5.69, elevation_m=244.0),
        ]
        assert select_valley(points) == 2

    def test_le_sommet_peut_etre_la_vallee(self) -> None:
        points = [
            AreaPoint(lat=45.0, lng=6.0, elevation_m=400.0),
            AreaPoint(lat=45.1, lng=6.0, elevation_m=900.0),
        ]
        assert select_valley(points) == 0

    def test_egalite_premier_point_dans_l_ordre(self) -> None:
        points = [
            AreaPoint(lat=45.0, lng=6.0, elevation_m=1500.0),
            AreaPoint(lat=45.1, lng=6.0, elevation_m=300.0),
            AreaPoint(lat=45.2, lng=6.0, elevation_m=300.0),
        ]
        assert select_valley(points) == 1

    def test_liste_vide_invalide(self) -> None:
        with pytest.raises(ValueError):
            select_valley([])


class TestChoixValleeMultiMailles:
    def test_couvertures_seules_sans_maille_basse(self) -> None:
        points = _points(1200.0, 700.0, 800.0)
        assert choose_valley_from_covers(points, [20.0, 80.0, 40.0]) == ValleyChoice(
            1, (), 1, 1, 80.0
        )

    def test_couvertures_seules_avec_une_maille_basse(self) -> None:
        points = _points(2000.0, 1399.0, 1500.0)
        assert choose_valley_from_covers(points, [20.0, 80.0, 10.0]) == ValleyChoice(
            1, (1,), 1, 1, 80.0
        )

    def test_couvertures_seules_avec_une_maille_indisponible(self) -> None:
        points = _points(2000.0, 1300.0, 1200.0)
        assert choose_valley_from_covers(points, [20.0, None, 80.0]) == ValleyChoice(
            2, (1, 2), 1, 1, 80.0
        )

    def test_couvertures_seules_toutes_indisponibles(self) -> None:
        points = _points(2000.0, 1300.0, 1200.0)
        assert choose_valley_from_covers(points, [20.0, None, None]) is None

    def test_couverture_prend_le_max_de_la_plus_basse_et_de_la_deuxieme(self) -> None:
        points = _points(2500.0, 1800.0, 1700.0, 1600.0)
        weather = [_weather(0.0), _weather(80.0), _weather(100.0), _weather(20.0)]

        choice = choose_valley(points, weather)

        assert choice == ValleyChoice(3, (1, 2, 3), 2, 2, 80.0)

    def test_plus_basse_couverte_reste_le_profil(self) -> None:
        points = _points(2500.0, 1800.0, 1700.0, 1600.0)
        weather = [_weather(0.0), _weather(20.0), _weather(100.0), _weather(80.0)]

        choice = choose_valley(points, weather)

        assert choice == ValleyChoice(3, (1, 2, 3), 2, 2, 80.0)

    def test_plus_basse_seche_ne_change_pas_le_profil(self) -> None:
        points = _points(2500.0, 1800.0, 1700.0, 1600.0)
        weather = [_weather(0.0), _weather(20.0), _weather(80.0), _weather(100.0)]

        choice = choose_valley(points, weather)

        assert choice == ValleyChoice(3, (1, 2, 3), 2, 2, 100.0)

    def test_seuil_de_denivele_strictement_superieur_a_600(self) -> None:
        points = _points(2000.0, 1400.0, 1399.0)
        assert LOW_CELL_MIN_DROP_M == 600
        assert low_cell_indices(points) == [2]

    def test_aucune_maille_basse_replie_sur_la_plus_basse(self) -> None:
        points = _points(1200.0, 700.0, 800.0)
        weather = [_weather(20.0), _weather(80.0), _weather(40.0)]
        choice = choose_valley(points, weather)
        assert choice == ValleyChoice(1, (), 1, 1, 80.0)

    def test_une_seule_maille_basse_suffit(self) -> None:
        points = _points(2000.0, 1399.0, 1500.0)
        choice = choose_valley(points, [_weather(20.0), _weather(80.0), _weather(10.0)])
        assert choice == ValleyChoice(1, (1,), 1, 1, 80.0)

    def test_lac_ignore_et_retient_la_deuxieme_plus_forte(self) -> None:
        points = _points(2000.0, 1300.0, 1200.0, 1100.0)
        weather = [_weather(20.0), _weather(0.0), _weather(80.0), _weather(100.0)]
        choice = choose_valley(points, weather)
        assert choice == ValleyChoice(3, (1, 2, 3), 2, 2, 100.0)

    def test_une_seule_maille_couverte_reste_sous_le_seuil(self) -> None:
        points = _points(2500.0, 1800.0, 1700.0, 1600.0, 1500.0)
        weather = [
            _weather(20.0),
            _weather(80.0),
            _weather(20.0),
            _weather(20.0),
            _weather(20.0),
        ]
        choice = choose_valley(points, weather)
        assert isinstance(choice, ValleyChoice)
        assert choice.cloud_cover_low == 20.0
        assert choice.covered == 1

    def test_egalite_retient_la_maille_la_plus_basse(self) -> None:
        points = _points(2000.0, 1300.0, 1200.0)
        choice = choose_valley(points, [_weather(20.0), _weather(80.0), _weather(80.0)])
        assert choice.index == 2

    def test_mailles_basses_indisponibles_sont_ecartees(self) -> None:
        points = _points(2000.0, 1300.0, 1200.0)
        weather = [_weather(20.0), UnavailableWeather("cloud_cover_low"), _weather(80.0)]
        choice = choose_valley(points, weather)
        assert choice == ValleyChoice(2, (1, 2), 1, 1, 80.0)

    def test_toutes_les_mailles_basses_indisponibles(self) -> None:
        points = _points(2000.0, 1300.0, 1200.0)
        unavailable = UnavailableWeather("cloud_cover_low")
        assert choose_valley(points, [_weather(20.0), unavailable, unavailable]) == unavailable

    def test_repli_indisponible(self) -> None:
        points = _points(1200.0, 700.0, 800.0)
        unavailable = UnavailableWeather("cloud_cover_low")
        assert choose_valley(points, [_weather(20.0), unavailable, _weather(40.0)]) == unavailable

    def test_effective_valley_ne_remplace_que_les_nuages_bas(self) -> None:
        source = _weather(80.0)
        weather = [_weather(20.0), source]
        choice = ValleyChoice(1, (1,), 1, 1, 100.0)
        result = effective_valley(choice, weather)
        assert result == source.__class__(**{**source.__dict__, "cloud_cover_low": 100.0})
        assert result is not source

    def test_effective_valley_refuse_une_maille_indisponible(self) -> None:
        choice = ValleyChoice(1, (1,), 1, 0, 0.0)

        with pytest.raises(ValueError, match="profil complet"):
            effective_valley(choice, [_weather(20.0), UnavailableWeather("cloud_cover_low")])
