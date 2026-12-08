"""Alertes push favoris (story 5.2) : sélection des candidats, score, déduplication, envoi.

Appelé par `POST /internal/notifications/run-favorites` (cron). Aucune alerte régionale.
"""

import asyncio
import logging
from uuid import uuid4
from typing import Any, cast
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.peak import Peak
from app.models.user import User
from app.models.favorite import Favorite
from app.services.analytics import track
from app.domain.score import calculate_score
from app.services.weather import WeatherService
from app.models.subscription import Subscription
from app.services.notifications import send_push_to_user
from app.domain.entitlement import ACTIVE_STATUSES, PREMIUM_PLANS, is_entitlement_active
from app.domain.favorite_alerts import (
    ALERT_HOUR,
    DEDUPE_TTL_SECONDS,
    alert_dedupe_key,
    is_alert_worthy,
    target_alert_date,
    build_favorite_alert,
)

logger = logging.getLogger(__name__)

MAX_ROWS = 2000
MAX_ALERTS_PER_RUN = 500
WEATHER_CONCURRENCY = 5
MAX_CONSECUTIVE_SEND_FAILURES = 5
LOCK_KEY = "lock:favorite-alerts"
LOCK_TTL_SECONDS = 600
# Compare-et-supprime atomique : ne libère le verrou que s'il appartient toujours à ce run.
_RELEASE_LOCK_SCRIPT = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
)

SendFn = Callable[..., Awaitable[bool]]


@dataclass
class Candidate:
    user: User
    peak: Peak


async def fetch_candidates(db: AsyncSession, now: datetime | None = None) -> list[Candidate]:
    """Couples (utilisateur Premium actif, sommet favori) à évaluer.

    Le filtre Premium est appliqué en SQL (avant la limite) pour que des non-Premium ne
    puissent pas évincer des abonnés ; `is_entitlement_active` reste le filet de sécurité
    (même source de vérité des plans et statuts).
    """
    moment = now or datetime.now(UTC)
    statement = (
        select(User, Peak, Subscription)
        .join(Favorite, Favorite.user_id == User.supabase_user_id)
        .join(Peak, Peak.id == Favorite.peak_id)
        .join(Subscription, Subscription.user_id == User.supabase_user_id)
        .where(
            Subscription.plan.in_(sorted(PREMIUM_PLANS)),
            Subscription.status.in_(sorted(ACTIVE_STATUSES)),
            Subscription.expires_at > moment,
            User.notif_favorites.is_(True),
            User.push_token.is_not(None),
            User.push_token_valid.is_(True),
        )
        .order_by(User.supabase_user_id, Peak.id)
        .limit(MAX_ROWS)
    )
    rows = (await db.execute(statement)).all()
    if len(rows) >= MAX_ROWS:
        logger.warning("favorite_alerts_truncated", extra={"limit": MAX_ROWS})
    return [
        Candidate(user=user, peak=peak)
        for user, peak, subscription in rows
        if subscription is not None
        and is_entitlement_active(
            cast(str | None, subscription.plan),
            cast(str | None, subscription.status),
            cast(datetime | None, subscription.expires_at),
            moment,
        )
    ]


@dataclass
class AlertSummary:
    candidates: int = 0
    peaks_scored: int = 0
    alerts_sent: int = 0
    skipped_not_ideal: int = 0
    skipped_already_sent: int = 0
    skipped_cap: int = 0
    send_failed: int = 0
    weather_failed: int = 0
    skipped_locked: int = 0
    skipped_circuit_open: int = 0


async def _score_peak(
    weather_service: WeatherService, peak: Peak, date: str
) -> dict[str, Any] | None:
    """Score du sommet pour `date` 6h, ou None si la météo est indisponible. Ne lève jamais."""
    try:
        zone = await weather_service.get_forecast_area(
            lat=float(cast(float, peak.lat)),
            lng=float(cast(float, peak.lng)),
            date=date,
            hour=ALERT_HOUR,
        )
        return cast(
            dict[str, Any],
            calculate_score(zone.summit, zone.valley, peak_altitude=int(cast(int, peak.altitude))),
        )
    except Exception as error:
        logger.error(
            "favorite_alert_weather_failed",
            extra={"peak_id": str(peak.id), "date": date, "error": type(error).__name__},
        )
        return None


async def process_candidates(
    candidates: list[Candidate],
    *,
    redis: Redis,
    weather_service: WeatherService,
    date: str,
    send: SendFn = send_push_to_user,
) -> AlertSummary:
    summary = AlertSummary(candidates=len(candidates))

    distinct_peaks: dict[str, Peak] = {}
    for candidate in candidates:
        distinct_peaks.setdefault(str(candidate.peak.id), candidate.peak)
    semaphore = asyncio.Semaphore(WEATHER_CONCURRENCY)

    async def _limited_score(peak: Peak) -> dict[str, Any] | None:
        async with semaphore:
            return await _score_peak(weather_service, peak, date)

    results = await asyncio.gather(*(_limited_score(p) for p in distinct_peaks.values()))
    scores: dict[str, dict[str, Any] | None] = dict(zip(distinct_peaks, results, strict=True))
    summary.peaks_scored = sum(1 for r in results if r is not None)
    summary.weather_failed = len(results) - summary.peaks_scored

    consecutive_failures = 0
    for index, candidate in enumerate(candidates):
        peak_id = str(candidate.peak.id)
        result = scores[peak_id]
        if result is None:
            continue
        if not is_alert_worthy(str(result["verdict"])):
            summary.skipped_not_ideal += 1
            continue
        if summary.alerts_sent >= MAX_ALERTS_PER_RUN:
            summary.skipped_cap += 1
            continue

        user_id = str(candidate.user.supabase_user_id)
        key = alert_dedupe_key(user_id, peak_id, date)
        if not await redis.set(key, "1", nx=True, ex=DEDUPE_TTL_SECONDS):
            summary.skipped_already_sent += 1
            continue

        title, body = build_favorite_alert(
            str(candidate.peak.name), int(result["score"]), cast(str | None, candidate.user.locale)
        )
        data = {"type": "favorite_alert", "slug": str(candidate.peak.slug), "peak_id": peak_id}
        try:
            sent = await send(candidate.user, title, body, data)
        except Exception as error:
            logger.error(
                "favorite_alert_send_raised",
                extra={"user_id": user_id, "peak_id": peak_id, "error": type(error).__name__},
            )
            sent = False
        if sent:
            consecutive_failures = 0
            summary.alerts_sent += 1
            track(
                "favorite_alert_sent", user_id, {"peak_id": peak_id, "score": int(result["score"])}
            )
        else:
            await redis.delete(key)
            summary.send_failed += 1
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_SEND_FAILURES:
                # Expo semble indisponible : inutile d'enchaîner des timeouts de 10 s.
                summary.skipped_circuit_open = len(candidates) - index - 1
                logger.warning(
                    "favorite_alerts_circuit_open",
                    extra={"consecutive_failures": consecutive_failures},
                )
                break

    logger.info("favorite_alerts_run", extra=asdict(summary))
    return summary


async def run_favorite_alerts(
    db: AsyncSession,
    redis: Redis,
    weather_service: WeatherService,
    now: datetime | None = None,
) -> AlertSummary:
    token = uuid4().hex
    if not await redis.set(LOCK_KEY, token, nx=True, ex=LOCK_TTL_SECONDS):
        logger.info("favorite_alerts_already_running")
        return AlertSummary(skipped_locked=1)
    try:
        moment = now or datetime.now(UTC)
        candidates = await fetch_candidates(db, moment)
        return await process_candidates(
            candidates,
            redis=redis,
            weather_service=weather_service,
            date=target_alert_date(moment),
        )
    finally:
        try:
            await redis.eval(_RELEASE_LOCK_SCRIPT, 1, LOCK_KEY, token)  # type: ignore[misc]
        except Exception as error:
            # Ne masque ni le résultat du run ni l'erreur d'origine ; le TTL expirera le verrou.
            logger.error(
                "favorite_alerts_lock_release_failed", extra={"error": type(error).__name__}
            )
