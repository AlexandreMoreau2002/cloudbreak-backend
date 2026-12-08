import hmac
import logging
import uuid
from uuid import UUID
from typing import Any, cast
from hashlib import sha256
from datetime import UTC, datetime

from sqlalchemy import select
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from app.db.session import get_db
from app.core.config import settings
from app.core.errors import ApiError, ErrorCode
from app.services.analytics import track
from app.models.subscription import Subscription
from app.models.admin_audit_log import AdminAuditLog
from app.core.security import decode_supabase_jwt
from app.domain.entitlement import is_entitlement_active
from app.services.quota import QuotaService, QuotaExceededException
from app.services.rate_limit import RateLimitService, RateLimitExceededException

logger = logging.getLogger(__name__)


class Bearer403(HTTPBearer):
    """HTTPBearer qui garde le contrat historique : 403 quand Authorization est absent.

    FastAPI >= 0.122 renvoie 401 ; le client mobile et les tests s'appuient sur 403.
    """

    def make_not_authenticated_error(self) -> HTTPException:
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authenticated")


bearer_scheme = Bearer403()


class AdminBearer(HTTPBearer):
    """Normalise les en-têtes Bearer malformés vers le refus admin."""

    async def __call__(self, request: HTTPConnection) -> HTTPAuthorizationCredentials | None:
        try:
            return await super().__call__(request)
        except HTTPException:
            return None


admin_bearer_scheme = AdminBearer(auto_error=False)

# Redis singleton
_redis: Redis | None = None


def _identifier_hash(identifier: object) -> str:
    """Retourne un digest journalisable sans exposer l'identifiant source."""
    return sha256(str(identifier).encode()).hexdigest()


def _parse_installation_uuid4(value: str | None) -> UUID:
    """Valide le signal d'installation anonyme attendu par l'API score."""
    try:
        installation_uuid = UUID(value) if value else None
    except (ValueError, AttributeError, TypeError):
        installation_uuid = None

    if installation_uuid is None or installation_uuid.version != 4:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "Identifiant d'installation invalide",
            ErrorCode.INSTALLATION_ID_INVALID,
        )
    return installation_uuid


def decode_user_payload(payload: dict[str, Any]) -> dict[str, object]:
    """Construit le contexte utilisateur métier depuis les claims Supabase validés."""
    app_metadata = payload.get("app_metadata")
    provider = "email"
    if isinstance(app_metadata, dict) and isinstance(app_metadata.get("provider"), str):
        provider = app_metadata["provider"]
    return {
        "id": payload["sub"],
        "email": payload.get("email"),
        "is_anonymous": payload.get("is_anonymous") is True,
        "auth_provider": provider,
    }


async def get_redis() -> Redis:
    """Retourne le client Redis (singleton)."""
    global _redis
    if _redis is None:
        _redis = Redis.from_url(settings.redis_url, decode_responses=False)
    return _redis


MIN_CRON_SECRET_LENGTH = 32
_weak_secret_warned = False


def require_cron_secret(x_cron_secret: str | None = Header(default=None)) -> None:
    """Protège les jobs internes (cron) : secret partagé en header, comparaison à temps constant.

    Désactivé (503) tant que INTERNAL_CRON_SECRET n'est pas configuré ou s'il fait moins de
    32 caractères (secret faible refusé) : fail closed.
    """
    global _weak_secret_warned
    configured = settings.internal_cron_secret
    if configured and len(configured) < MIN_CRON_SECRET_LENGTH:
        if not _weak_secret_warned:
            _weak_secret_warned = True
            logger.warning(
                "internal_cron_secret_too_weak", extra={"min_length": MIN_CRON_SECRET_LENGTH}
            )
        configured = ""
    if not configured:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Jobs internes désactivés",
            ErrorCode.INTERNAL_JOBS_DISABLED,
        )
    if not x_cron_secret or not hmac.compare_digest(x_cron_secret.encode(), configured.encode()):
        raise ApiError(status.HTTP_403_FORBIDDEN, "Accès refusé", ErrorCode.INTERNAL_AUTH_FAILED)


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> dict[str, object]:
    """Valide JWT Supabase et retourne l'utilisateur actuel."""
    token = credentials.credentials
    try:
        payload = decode_supabase_jwt(token, settings.supabase_jwt_jwks, settings.supabase_url)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalide ou expiré",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalide",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return decode_user_payload(payload)


async def require_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(admin_bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """Refuse par défaut tout accès qui n'est pas un administrateur explicitement autorisé."""
    actor_id: str | None = None
    if credentials is None:
        await _audit_admin_overview(db, actor_id, "denied")
        raise ApiError(status.HTTP_403_FORBIDDEN, "Accès refusé", ErrorCode.ADMIN_FORBIDDEN)
    try:
        payload = decode_supabase_jwt(
            credentials.credentials, settings.supabase_jwt_jwks, settings.supabase_url
        )
    except ValueError:
        await _audit_admin_overview(db, actor_id, "denied")
        raise ApiError(
            status.HTTP_403_FORBIDDEN, "Accès refusé", ErrorCode.ADMIN_FORBIDDEN
        ) from None
    sub = payload.get("sub")
    actor_id = sub if isinstance(sub, str) else None
    metadata = payload.get("app_metadata")
    allowed = {value.strip() for value in settings.admin_user_ids.split(",") if value.strip()}
    if (
        not isinstance(sub, str)
        or not isinstance(metadata, dict)
        or metadata.get("role") != "admin"
        or sub not in allowed
    ):
        await _audit_admin_overview(db, actor_id, "denied")
        raise ApiError(status.HTTP_403_FORBIDDEN, "Accès refusé", ErrorCode.ADMIN_FORBIDDEN)
    return {"id": sub}


async def _audit_admin_overview(db: AsyncSession, actor_id: str | None, result: str) -> None:
    db.add(
        AdminAuditLog(
            id=str(uuid.uuid4()),
            actor_id=actor_id,
            action="read",
            resource="overview",
            result=result,
        )
    )
    await db.commit()


def get_permanent_user(
    user: dict[str, object] = Depends(get_current_user),
) -> dict[str, object]:
    """Refuse les actions réservées à un compte Supabase permanent."""
    if user.get("is_anonymous") is True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"detail": "Compte requis", "code": ErrorCode.ACCOUNT_REQUIRED},
        )
    return user


async def get_user_subscription(user_id: str, db: AsyncSession) -> Subscription | None:
    """
    Récupère la souscription active d'un utilisateur (Premium/Pro).

    Args:
        user_id: ID utilisateur Supabase
        db: Session DB

    Returns:
        Record Subscription ou None si absent
    """
    result = await db.execute(select(Subscription).where(Subscription.user_id == user_id))
    subscription = result.scalar_one_or_none()
    logger.debug(
        "subscription_lookup",
        extra={
            "user_hash": _identifier_hash(user_id),
            "plan": subscription.plan if subscription else None,
        },
    )
    return subscription


async def check_quota(
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
    redis: Redis = Depends(get_redis),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    Vérifie le quota quotidien Redis pour les utilisateurs freemium.

    Premium/Pro bypass automatiquement.
    Freemium : max 1 check/jour, reset minuit UTC.

    Args:
        user: Utilisateur actuel (JWT validé)
        redis: Client Redis
        db: Session DB

    Returns:
        user si OK

    Raises:
        HTTPException(429) si quota dépassé
    """
    user_id = user["id"]

    # Vérifier si Premium/Pro
    subscription = await get_user_subscription(user_id, db)
    is_premium = subscription is not None and is_entitlement_active(
        cast(str | None, subscription.plan),
        cast(str | None, subscription.status),
        cast(datetime | None, subscription.expires_at),
    )
    if is_premium and subscription is not None:
        logger.debug(
            "quota_bypassed",
            extra={
                "user_hash": _identifier_hash(user_id),
                "plan": subscription.plan,
            },
        )
        track("quota_bypassed", user_id, {"plan": subscription.plan})
        user["plan"] = subscription.plan
        return user

    # Freemium : vérifier le quota
    today = datetime.now(UTC).strftime("%Y-%m-%d")

    peak_id = request.query_params.get("peak_id", "")
    if not peak_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"detail": "peak_id requis", "code": "VALIDATION_ERROR"},
        )

    installation_hash: str | None = None
    if user.get("is_anonymous") is True:
        installation_uuid = _parse_installation_uuid4(
            request.headers.get("X-Cloudbreak-Installation-Id")
        )
        installation_hash = _identifier_hash(installation_uuid)
        if request.client is None:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Adresse IP client indisponible",
                ErrorCode.CLIENT_IP_UNAVAILABLE,
            )
        client_ip = request.client.host
        try:
            await RateLimitService(redis).check_anonymous_score(client_ip)
        except RateLimitExceededException:
            logger.warning(
                "anonymous_score_rate_limited",
                extra={
                    "plan": "free",
                    "peak_id": peak_id,
                    "installation_hash": installation_hash,
                },
            )
            raise ApiError(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Trop de requêtes",
                ErrorCode.RATE_LIMIT_EXCEEDED,
            ) from None

    quota_service = QuotaService(redis)
    installation_unlocked = False
    try:
        if installation_hash is not None:
            installation_unlocked = await quota_service.check_and_increment_installation(
                installation_hash, today, peak_id
            )
        user_unlocked = await quota_service.check_and_increment(str(user_id), today, peak_id)
    except QuotaExceededException:
        if installation_hash is not None and installation_unlocked:
            # Le compte refuse : l'installation ne doit pas garder ce sommet pour la journée
            await refund_quota(
                {
                    "id": user_id,
                    "quota_unlock": {
                        "date": today,
                        "peak_id": peak_id,
                        "user": False,
                        "installation_hash": installation_hash,
                    },
                },
                redis,
            )
        logger.warning(
            "score_quota_exceeded",
            extra={
                "plan": "free",
                "peak_id": peak_id,
                "user_hash": _identifier_hash(user_id),
                "installation_hash": installation_hash,
            },
        )
        track("quota_exceeded", user_id, {"peak_id": peak_id, "plan": "free"})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "detail": "Quota journalier atteint",
                "code": ErrorCode.QUOTA_EXCEEDED,
            },
        ) from None

    # Ce que cette requête a déverrouillé, pour le rendre si la réponse échoue (refund_quota)
    user["quota_unlock"] = {
        "date": today,
        "peak_id": peak_id,
        "user": user_unlocked,
        "installation_hash": installation_hash if installation_unlocked else None,
    }
    user["plan"] = "free"
    return user


async def refund_quota(user: dict[str, Any], redis: Redis) -> None:
    """Rend le sommet que cette requête a déverrouillé, quand elle échoue sans score (503).

    Ne touche qu'aux SET que la requête a remplis : un sommet ouvert plus tôt dans la
    journée reste ouvert. Best-effort : une panne Redis est loggée et ne remplace jamais
    l'erreur d'origine.
    """
    unlock = user.pop("quota_unlock", None)
    if not unlock:
        return
    quota_service = QuotaService(redis)
    released: list[bool] = []
    try:
        if unlock["installation_hash"] is not None:
            released.append(
                await quota_service.release_installation(
                    unlock["installation_hash"], unlock["date"], unlock["peak_id"]
                )
            )
        if unlock["user"]:
            released.append(
                await quota_service.release(str(user["id"]), unlock["date"], unlock["peak_id"])
            )
    except Exception:
        logger.warning(
            "quota_refund_failed",
            extra={"peak_id": unlock["peak_id"], "user_hash": _identifier_hash(user["id"])},
            exc_info=True,
        )
        return
    if not released:
        return
    logger.info(
        "quota_refunded" if all(released) else "quota_refund_skipped",
        extra={
            "peak_id": unlock["peak_id"],
            "user_hash": _identifier_hash(user["id"]),
            "released": released,
        },
    )
