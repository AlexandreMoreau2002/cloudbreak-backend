"""Assemblage de deux modèles pour le banc de vérité, sans appel réseau.

La vallée du second modèle suit la règle multi-mailles de la 12.1.
"""

from typing import Any
from dataclasses import replace
from collections.abc import Sequence
from datetime import date as date_type

from app.domain.weather_types import AreaPoint
from app.domain.valley_profile import choose_valley_from_covers
from app.domain.model_consensus import PRIMARY_ONLY, ModelOpinion, consensus_verdict

from .engine import Fixture, ReplayRow


Sunshine = tuple[float | None, float | None]
RawSunshineHourKey = tuple[str, int]
SunshineHourKey = tuple[str, int, int | None]
SunshineKey = tuple[float, float, str, int, int | None]
RowKey = tuple[float, float, str, int, int | None]


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _point_key(lat: object, lng: object) -> tuple[float, float] | None:
    latitude = _number(lat)
    longitude = _number(lng)
    if latitude is None or longitude is None:
        return None
    return (latitude, longitude)


def _hour_key(timestamp: object) -> RawSunshineHourKey | None:
    if not isinstance(timestamp, str) or len(timestamp) < 13:
        return None
    try:
        return timestamp[:10], int(timestamp[11:13])
    except ValueError:
        return None


def _sunshine(hourly: object) -> dict[RawSunshineHourKey, float | None]:
    if not isinstance(hourly, dict):
        return {}
    times = hourly.get("time")
    values = hourly.get("sunshine_duration")
    if not isinstance(times, list):
        return {}
    return {
        key: _number(values[index]) if isinstance(values, list) and index < len(values) else None
        for index, timestamp in enumerate(times)
        if (key := _hour_key(timestamp)) is not None
    }


def _hourly_number(hourly: object, field: str, stamp: str) -> float | None:
    if not isinstance(hourly, dict):
        return None
    times = hourly.get("time")
    values = hourly.get(field)
    if not isinstance(times, list) or not isinstance(values, list) or stamp not in times:
        return None
    index = times.index(stamp)
    return _number(values[index]) if index < len(values) else None


def sunshine_by_hour(fixture: Fixture) -> dict[SunshineHourKey, Sunshine]:
    """Extrait l’ensoleillement du sommet et de la vallée choisie par le moteur."""
    raw_points = fixture.document.get("points", [])
    responses = fixture.document.get("response", [])
    if not isinstance(raw_points, list) or not isinstance(responses, list):
        return {}

    response_by_point: dict[tuple[float, float], dict[str, Any]] = {}
    other_points: list[tuple[AreaPoint, dict[str, Any]]] = []
    summit_point = _point_key(fixture.lat, fixture.lng)
    for position, raw_point in enumerate(raw_points):
        if not isinstance(raw_point, dict) or position >= len(responses):
            continue
        point = _point_key(raw_point.get("lat"), raw_point.get("lng"))
        response = responses[position]
        if point is None or not isinstance(response, dict):
            continue
        response_by_point[point] = response
        elevation = _number(response.get("elevation"))
        if elevation is not None and point != summit_point:
            other_points.append(
                (AreaPoint(lat=point[0], lng=point[1], elevation_m=elevation), response)
            )

    if summit_point is None or not other_points:
        return {}
    summit_response = response_by_point.get(summit_point)
    if summit_response is None:
        return {}
    summit_elevation = _number(summit_response.get("elevation"))
    if summit_elevation is None:
        return {}
    area_points = [AreaPoint(fixture.lat, fixture.lng, summit_elevation)] + [
        point for point, _ in other_points
    ]
    ordered_responses = [summit_response] + [response for _, response in other_points]
    summit_values = _sunshine(summit_response.get("hourly"))
    all_sunshine = [_sunshine(response.get("hourly")) for response in ordered_responses]
    keys = set().union(*all_sunshine)
    values: dict[SunshineHourKey, Sunshine] = {}
    for key in keys:
        stamp = f"{key[0]}T{key[1]:02d}:00"
        covers = [
            _hourly_number(response.get("hourly"), "cloud_cover_low", stamp)
            for response in ordered_responses
        ]
        choice = choose_valley_from_covers(area_points, covers)
        valley_values = all_sunshine[choice.index] if choice is not None else {}
        horizon = (
            (date_type.fromisoformat(key[0]) - date_type.fromisoformat(fixture.issued)).days
            if fixture.issued is not None
            else None
        )
        values[(*key, horizon)] = (summit_values.get(key), valley_values.get(key))
    return values


def surface_rows(fixture: Fixture, hours: Sequence[int]) -> list[ReplayRow]:
    """Rejoue le second modèle avec ses seules données de surface.

    ICON-CH2 ne fournit pas les niveaux de pression utilisés par V1. Il ne faut donc pas
    le faire passer par ``replay_hour`` : son indisponibilité V1 ne signifie pas que sa
    surface est indisponible pour le consensus.
    """
    raw_points = fixture.document.get("points", [])
    responses = fixture.document.get("response", [])
    if not isinstance(raw_points, list) or not isinstance(responses, list):
        return []
    locations: list[tuple[AreaPoint, dict[str, Any]]] = []
    for raw_point, response in zip(raw_points, responses, strict=False):
        if not isinstance(raw_point, dict) or not isinstance(response, dict):
            continue
        point = _point_key(raw_point.get("lat"), raw_point.get("lng"))
        elevation = _number(response.get("elevation"))
        if point is None or elevation is None:
            continue
        locations.append((AreaPoint(point[0], point[1], elevation), response))
    summit = next(
        (item for item in locations if item[0].lat == fixture.lat and item[0].lng == fixture.lng),
        None,
    )
    if summit is None or len(locations) < 2:
        return []
    locations = [summit] + [item for item in locations if item is not summit]
    sunshine = sunshine_by_hour(fixture)
    rows: list[ReplayRow] = []
    for date in fixture.dates:
        for hour in hours:
            horizon = (
                (date_type.fromisoformat(date) - date_type.fromisoformat(fixture.issued)).days
                if fixture.issued is not None
                else None
            )
            key = (date, hour, horizon)
            summit_hourly = summit[1].get("hourly", {})
            summit_times = summit_hourly.get("time", []) if isinstance(summit_hourly, dict) else []
            stamp = f"{date}T{hour:02d}:00"
            summit_index = summit_times.index(stamp) if stamp in summit_times else None
            summit_cloud = (
                _number(summit_hourly.get("cloud_cover_low", [])[summit_index])
                if (
                    summit_index is not None
                    and isinstance(summit_hourly, dict)
                    and isinstance(summit_hourly.get("cloud_cover_low"), list)
                    and summit_index < len(summit_hourly["cloud_cover_low"])
                )
                else None
            )
            covers = [
                _hourly_number(response.get("hourly"), "cloud_cover_low", stamp)
                for _, response in locations
            ]
            choice = choose_valley_from_covers([point for point, _ in locations], covers)
            valley_cloud = choice.cloud_cover_low if choice is not None else None
            rows.append(
                ReplayRow(
                    peak=fixture.name,
                    lat=fixture.lat,
                    lng=fixture.lng,
                    altitude=fixture.altitude,
                    model=fixture.model,
                    variant=fixture.model,
                    date=date,
                    hour=hour,
                    v0_score=None,
                    v0_verdict=None,
                    v0_cloud_base=None,
                    v1_score=None,
                    v1_verdict=None,
                    v1_layer_top=None,
                    v1_summit_emerges=None,
                    v1_ground_fog=None,
                    v1_valley_inversion_c=None,
                    ref_alert=None,
                    valley_cloud_cover_low=valley_cloud,
                    summit_cloud_cover_low=summit_cloud,
                    unavailable_field=None if key in sunshine else "time",
                    v1_gate=None,
                    horizon_days=horizon,
                )
            )
    return rows


def surface_rows_all(fixtures: Sequence[Fixture], hours: Sequence[int]) -> list[ReplayRow]:
    """Rejoue toutes les captures d'un modèle de surface, sans appel réseau."""
    rows: list[ReplayRow] = []
    for fixture in fixtures:
        rows.extend(surface_rows(fixture, hours))
    return rows


def _row_key(row: ReplayRow) -> RowKey:
    return (round(row.lat, 3), round(row.lng, 3), row.date, row.hour, row.horizon_days)


def combine(
    primary_rows: Sequence[ReplayRow],
    second_rows: Sequence[ReplayRow],
    sunshine: dict[SunshineKey, Sunshine],
    rule: str,
    second_model: str | None = None,
) -> tuple[list[ReplayRow], int]:
    """Combine les lignes du principal avec le second et compte les replis."""
    second_by_key = {_row_key(row): row for row in second_rows}
    combined: list[ReplayRow] = []
    fallback_hours = 0
    for primary in primary_rows:
        second = second_by_key.get(_row_key(primary))
        sunshine_values = sunshine.get(
            (
                round(primary.lat, 3),
                round(primary.lng, 3),
                primary.date,
                primary.hour,
                primary.horizon_days,
            )
        )
        second_available = (
            second is not None
            if rule == PRIMARY_ONLY
            else (
                second is not None
                and second.summit_cloud_cover_low is not None
                and second.valley_cloud_cover_low is not None
                and sunshine_values is not None
                and sunshine_values[0] is not None
                and sunshine_values[1] is not None
            )
        )
        if not second_available:
            fallback_hours += 1
        primary_opinion = ModelOpinion(
            verdict=primary.v1_verdict,
            summit_cloud_cover_low=primary.summit_cloud_cover_low,
            valley_cloud_cover_low=primary.valley_cloud_cover_low,
        )
        second_opinion = ModelOpinion(
            verdict=second.v1_verdict if second_available and second is not None else None,
            summit_cloud_cover_low=second.summit_cloud_cover_low if second else None,
            valley_cloud_cover_low=second.valley_cloud_cover_low if second else None,
            summit_sunshine_s=sunshine_values[0] if second_available and sunshine_values else None,
            valley_sunshine_s=sunshine_values[1] if second_available and sunshine_values else None,
        )
        verdict = consensus_verdict(primary_opinion, second_opinion, rule)
        gate = "OK" if verdict == "high" else primary.v1_gate
        if primary.v1_verdict == "high" and verdict != "high":
            gate = "consensus_retenue"
        model_name = second_model or (second.model if second else "indisponible")
        combined.append(
            replace(
                primary,
                v1_verdict=verdict,
                variant=f"consensus-{rule}",
                model=f"{primary.model}+{model_name}",
                v1_gate=gate,
            )
        )
    return combined, fallback_hours
