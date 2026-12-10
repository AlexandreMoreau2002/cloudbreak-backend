"""
Moteur de rejeu du banc de recette (story 11.5) : relevés Open-Meteo enregistrés -> V0, V1, repère.

Aucun appel réseau. Le relevé (JSON : sommet + anneau de 8 points, plusieurs jours possibles) est
servi à l'`OpenMeteoProvider` de production par un faux client HTTP : la chaîne V1 est donc
exactement celle de l'API (extraction, niveaux souterrains écartés, choix de la vallée, score).
V0 est rejouée depuis le seul point du sommet par la copie figée `replay/v0.py`.

Le fichier de relevé est celui de `tests/fixtures/generate_open_meteo_area_fixture.py` ou de
`scripts/capture_open_meteo.py` : `request` (dont `models` si ce n'est pas `best_match`),
`points` (indice 0 = sommet) et `response` (une entrée par point). Un bloc optionnel
`peak: {name, slug, altitude}` donne l'altitude du sommet ; sans lui, elle est cherchée dans
`app/db/peaks_data.json` par les coordonnées.

Un relevé de prévision (`issued`, scripts/capture_forecast.py) donne l'horizon de chaque heure ;
`v1_gate` dit quelle porte de la chaîne V1 a empêché l'annonce.
"""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date as date_type
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.domain.score import calculate_score
from app.domain.valley_profile import select_valley
from app.domain.weather_types import UnavailableWeather, WeatherData
from app.services.weather import _zone_from_area
from app.services.weather_providers import open_meteo
from app.services.weather_providers.open_meteo import OpenMeteoProvider

from .gates import gate_of
from .reference import reference_alert
from .v0 import calculate_v0_score, v0_weather_from_hourly

ROOT = Path(__file__).resolve().parent.parent.parent
PEAKS_FILE = ROOT / "app" / "db" / "peaks_data.json"
DEFAULT_MODEL = "best_match"
DEFAULT_HOURS = (6, 9, 12, 15, 18)
COORDINATE_TOLERANCE = 0.0005  # degrés (~50 m) : deux relevés du même sommet


@dataclass
class Fixture:
    path: Path
    name: str
    slug: str
    lat: float
    lng: float
    altitude: int
    model: str
    dates: list[str]
    document: dict[str, Any]
    issued: str | None = None  # jour d'émission d'une prévision capturée


@dataclass(frozen=True)
class ReplayRow:
    """Une heure rejouée : V0, V1, repère. Champs V1 à None si la cellule est indisponible."""

    peak: str
    lat: float
    lng: float
    altitude: int
    model: str
    variant: str
    date: str
    hour: int
    v0_score: int | None
    v0_verdict: str | None
    v0_cloud_base: int | None
    v1_score: int | None
    v1_verdict: str | None
    v1_layer_top: int | None
    v1_summit_emerges: bool | None
    v1_ground_fog: bool | None
    v1_valley_inversion_c: float | None
    ref_alert: bool | None
    valley_cloud_cover_low: float | None
    summit_cloud_cover_low: float | None
    unavailable_field: str | None
    v1_gate: str | None = None  # porte V1 qui empêche l'annonce (replay/gates.py)
    horizon_days: int | None = None  # date - jour d'émission ; None pour un relevé historique


def same_peak(lat_a: float, lng_a: float, lat_b: float, lng_b: float) -> bool:
    return abs(lat_a - lat_b) <= COORDINATE_TOLERANCE and abs(lng_a - lng_b) <= COORDINATE_TOLERANCE


def row_key(row: ReplayRow) -> tuple[float, float, str, str, int, int | None]:
    """Identité d'une heure rejouée : sommet, variante, date, heure et horizon de prévision."""
    return (
        round(row.lat, 3),
        round(row.lng, 3),
        row.variant,
        row.date,
        row.hour,
        row.horizon_days,
    )


def dedupe_rows(rows: Sequence[ReplayRow]) -> list[ReplayRow]:
    """Une seule ligne par heure : la première rencontrée gagne (ordre des relevés).

    Deux relevés peuvent couvrir les mêmes jours (relevés d'incident d'un jour et capture de
    14 jours du même sommet) : sans ce filtre, chaque heure commune serait comptée deux fois.
    """
    seen: set[tuple[float, float, str, str, int, int | None]] = set()
    unique = []
    for row in rows:
        if row_key(row) not in seen:
            seen.add(row_key(row))
            unique.append(row)
    return unique


def load_peaks(path: Path = PEAKS_FILE) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def find_peak(
    peaks: Sequence[dict[str, Any]], *, slug: str | None = None, lat: float = 0.0, lng: float = 0.0
) -> dict[str, Any] | None:
    """Sommet de la base par slug, ou par coordonnées si aucun slug n'est donné."""
    if slug is not None:
        return next((peak for peak in peaks if peak["slug"] == slug), None)
    return next((p for p in peaks if same_peak(p["lat"], p["lng"], lat, lng)), None)


def _date_range(start: str, end: str) -> list[str]:
    first, last = date_type.fromisoformat(start), date_type.fromisoformat(end)
    return [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]


def load_fixture(path: Path, peaks: Sequence[dict[str, Any]] | None = None) -> Fixture:
    """Charge un relevé ; ValueError si le sommet (altitude) ne peut pas être identifié."""
    document = json.loads(path.read_text(encoding="utf-8"))
    request = document["request"]
    lat, lng = document["points"][0]["lat"], document["points"][0]["lng"]
    peak = document.get("peak")
    if peak is None:
        peak = find_peak(load_peaks() if peaks is None else peaks, lat=lat, lng=lng)
    if peak is None:
        raise ValueError(f"{path.name} : sommet inconnu (ajouter un bloc `peak` au relevé)")
    return Fixture(
        path=path,
        name=str(peak["name"]),
        slug=str(peak["slug"]),
        lat=lat,
        lng=lng,
        altitude=int(peak["altitude"]),
        model=str(request.get("models") or DEFAULT_MODEL),
        dates=_date_range(request["start_date"], request["end_date"]),
        document=document,
        issued=document.get("issued"),
    )


def expand_fixture_paths(entries: Sequence[Path]) -> list[Path]:
    """Fichiers donnés tels quels ; un dossier donne ses `*.json` de relevés (triés)."""
    paths: list[Path] = []
    for entry in entries:
        if entry.is_dir():
            paths.extend(sorted(entry.glob("open_meteo_*.json")))
            paths.extend(sorted(entry.glob("capture_*.json")))
        else:
            paths.append(entry)
    return paths


def missing_variables(fixture: Fixture) -> list[str]:
    """Variables horaires entièrement null (ou absentes) sur tous les points et heures."""
    requested = str(fixture.document["request"]["hourly"]).split(",")
    missing = []
    for name in requested:
        values = [
            value
            for location in fixture.document["response"]
            for value in location.get("hourly", {}).get(name, [])
        ]
        if not any(value is not None for value in values):
            missing.append(name)
    return missing


def missing_pressure_levels(fixture: Fixture) -> list[int]:
    """Niveaux de pression dont une variable est entièrement absente du relevé."""
    levels = {
        int(name.split("_")[-1].removesuffix("hPa"))
        for name in missing_variables(fixture)
        if name.endswith("hPa")
    }
    return sorted(levels)


class _FakeResponse:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self._payload


class FixtureClient:
    """Faux client HTTP : renvoie toujours la réponse enregistrée (aucun réseau)."""

    def __init__(self, document: dict[str, Any]) -> None:
        self._payload = document["response"]

    async def __aenter__(self) -> "FixtureClient":
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False

    async def get(self, url: str, params: dict[str, str], timeout: float) -> _FakeResponse:
        return _FakeResponse(self._payload)


@contextmanager
def without_pressure_levels(levels: Sequence[int]) -> Iterator[None]:
    """Retire des niveaux de pression de l'extraction du provider (variante « tolérante »).

    Sert à mesurer ce que donnerait un modèle dont certains niveaux manquent (ex. 975 hPa chez
    meteofrance_seamless), sans toucher au provider de production.
    """
    kept = [level for level in open_meteo.PRESSURE_LEVELS if level not in levels]
    with patch.object(open_meteo, "PRESSURE_LEVELS", kept):
        yield


def _v0_outcome(
    fixture: Fixture, date: str, hour: int
) -> tuple[int | None, str | None, int | None]:
    hourly = fixture.document["response"][0]["hourly"]
    stamp = f"{date}T{hour:02d}:00"
    times = hourly.get("time", [])
    if stamp not in times:
        return None, None, None
    try:
        weather = v0_weather_from_hourly(hourly, times.index(stamp))
    except ValueError:
        return None, None, None
    result = calculate_v0_score(weather, fixture.altitude)
    return result.score, result.verdict, result.cloud_base


async def replay_hour(
    fixture: Fixture,
    date: str,
    hour: int,
    variant: str,
) -> ReplayRow:
    """Rejoue une heure : V0 (sommet seul), V1 (zone, chaîne de production) et repère."""
    provider = OpenMeteoProvider(client=FixtureClient(fixture.document))  # type: ignore[arg-type]
    area = await provider.get_forecast_area(fixture.lat, fixture.lng, date, hour)
    zone = _zone_from_area(area.points, area.weather)
    reference_index = select_valley(area.points)
    reference_summit = area.weather[0]
    reference_valley = area.weather[reference_index]
    ref_alert = (
        None
        if not isinstance(reference_summit, WeatherData)
        or not isinstance(reference_valley, WeatherData)
        else reference_alert(
            reference_valley.cloud_cover_low,
            reference_summit.cloud_cover_low,
        )
    )
    v0_score, v0_verdict, v0_cloud_base = _v0_outcome(fixture, date, hour)
    horizon = (
        None
        if fixture.issued is None
        else (date_type.fromisoformat(date) - date_type.fromisoformat(fixture.issued)).days
    )

    common: dict[str, Any] = {
        "peak": fixture.name,
        "lat": fixture.lat,
        "lng": fixture.lng,
        "altitude": fixture.altitude,
        "model": fixture.model,
        "variant": variant,
        "date": date,
        "hour": hour,
        "v0_score": v0_score,
        "v0_verdict": v0_verdict,
        "v0_cloud_base": v0_cloud_base,
        "horizon_days": horizon,
    }
    if isinstance(zone, UnavailableWeather):
        return ReplayRow(
            **common,
            v1_score=None,
            v1_verdict=None,
            v1_layer_top=None,
            v1_summit_emerges=None,
            v1_ground_fog=None,
            v1_valley_inversion_c=None,
            ref_alert=ref_alert,
            valley_cloud_cover_low=None,
            summit_cloud_cover_low=None,
            unavailable_field=zone.missing_field,
        )

    result = calculate_score(zone.summit, zone.valley, fixture.altitude)
    return ReplayRow(
        **common,
        v1_score=result["score"],
        v1_verdict=result["verdict"],
        v1_layer_top=result["layer_top"],
        v1_summit_emerges=result["summit_emerges"],
        v1_ground_fog=result["ground_fog"],
        v1_valley_inversion_c=result["valley_inversion_c"],
        ref_alert=ref_alert,
        valley_cloud_cover_low=zone.valley.cloud_cover_low,
        summit_cloud_cover_low=zone.summit.cloud_cover_low,
        unavailable_field=None,
        v1_gate=gate_of(zone.summit, zone.valley, fixture.altitude, result["verdict"]),
    )


async def replay_fixture(
    fixture: Fixture,
    hours: Sequence[int] = DEFAULT_HOURS,
    *,
    skip_levels: Sequence[int] = (),
) -> list[ReplayRow]:
    """Toutes les heures demandées de tous les jours du relevé."""
    variant = (
        fixture.model
        if not skip_levels
        else f"{fixture.model}-sans-{'-'.join(map(str, skip_levels))}hPa"
    )
    rows: list[ReplayRow] = []
    with without_pressure_levels(skip_levels):
        for date in fixture.dates:
            for hour in hours:
                rows.append(await replay_hour(fixture, date, hour, variant))
    return rows
