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
    RING_POINT_COUNT,
    RING_RADIUS_KM,
    UNDERGROUND_MARGIN_M,
    dew_point_magnus,
    is_underground,
    ring_points,
    select_valley,
)
from app.domain.weather_types import AreaPoint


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
