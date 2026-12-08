"""
Service quota — vérification du quota journalier freemium.

Système :
  - Clé Redis historique : quota:{user_id}:{date_iso}
  - Stockage : SET de peak_ids déverrouillés (pas un compteur)
  - Limite freemium : 1 sommet unique/jour
  - Règle : toutes les heures d'un même sommet passent sans consommer de quota
  - TTL : minuit UTC (auto-reset)
  - Premium/Pro : bypass automatique (voir dependencies.py)

Format erreur :
  {"detail": "Quota journalier atteint", "code": "QUOTA_EXCEEDED"}
"""

import logging
from datetime import UTC, datetime, timedelta
from math import ceil

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

CHECK_AND_INCREMENT_SCRIPT = """
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 1 then
    redis.call('SADD', KEYS[2], ARGV[1])
    redis.call('EXPIRE', KEYS[2], ARGV[3])
    return 0
end

if redis.call('SCARD', KEYS[1]) >= tonumber(ARGV[2]) then
    return -1
end

redis.call('SADD', KEYS[1], ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""

# Rend un sommet seulement si aucune autre requête ne s'est appuyée sur lui (SET `:shared`,
# rempli par le script ci-dessus quand le sommet était déjà ouvert). Sans ce garde-fou, une
# requête qui échoue exprès pourrait vider le SET pendant qu'une autre est servie sur le même
# sommet, et ouvrir un nouveau sommet gratuit à chaque tour (audit 2026-12-08).
RELEASE_SCRIPT = """
if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then
    return 0
end
return redis.call('SREM', KEYS[1], ARGV[1])
"""


def _shared_key(quota_key: str) -> str:
    """SET des sommets demandés par plus d'une requête dans la journée (jamais rendus)."""
    return f"{quota_key}:shared"


def _escape_glob(value: str) -> str:
    """Échappe les métacaractères glob Redis (`MATCH`) d'une valeur littérale."""
    return "".join(f"\\{c}" if c in "\\*?[]" else c for c in value)


class QuotaExceededException(Exception):
    """Levée quand le quota journalier freemium est dépassé."""

    pass


class QuotaService:
    """Gère le quota journalier des utilisateurs freemium."""

    def __init__(self, redis: Redis, daily_limit: int = 1):
        """
        Initialise le service quota.

        Args:
            redis: Client Redis pour le stockage du SET de sommets déverrouillés
            daily_limit: Nombre de sommets uniques autorisés par jour (défaut: 1)
        """
        self._redis = redis
        self._daily_limit = daily_limit

    async def check_and_increment(self, user_id: str, date: str, peak_id: str) -> bool:
        """
        Vérifie le quota et déverrouille le sommet si nécessaire.

        Si le sommet est déjà déverrouillé aujourd'hui → toutes ses heures passent.
        Si le quota de sommets uniques est atteint → lève QuotaExceededException.
        Sinon → déverrouille le sommet et set le TTL.

        Args:
            user_id: ID utilisateur Supabase
            date: Date ISO 8601 (ex: "2026-04-01")
            peak_id: ID du sommet consulté

        Returns:
            True si cette requête vient de déverrouiller le sommet, False s'il l'était déjà

        Raises:
            QuotaExceededException: Si quota de sommets uniques dépassé
        """
        return await self._check_and_increment(self._user_quota_key(user_id, date), peak_id)

    async def check_and_increment_installation(
        self, installation_hash: str, date: str, peak_id: str
    ) -> bool:
        """Vérifie le quota quotidien attaché à une installation hachée.

        Returns:
            True si cette requête vient de déverrouiller le sommet, False s'il l'était déjà
        """
        return await self._check_and_increment(
            self._installation_quota_key(installation_hash, date), peak_id
        )

    async def release(self, user_id: str, date: str, peak_id: str) -> bool:
        """Rend un sommet déverrouillé à tort (réponse en échec) au quota utilisateur.

        Returns:
            True si le sommet a été rendu, False s'il était absent ou utilisé par une autre requête
        """
        return await self._release(self._user_quota_key(user_id, date), peak_id)

    async def release_installation(self, installation_hash: str, date: str, peak_id: str) -> bool:
        """Rend un sommet déverrouillé à tort au quota de l'installation (voir `release`)."""
        return await self._release(self._installation_quota_key(installation_hash, date), peak_id)

    async def _release(self, quota_key: str, peak_id: str) -> bool:
        result = await self._redis.eval(
            RELEASE_SCRIPT, 2, quota_key, _shared_key(quota_key), peak_id
        )  # type: ignore[misc]
        return bool(result == 1)

    async def _check_and_increment(self, quota_key: str, peak_id: str) -> bool:
        """Déverrouille un sommet dans un SET quotidien, dans la limite configurée."""
        now_utc = datetime.now(UTC)
        tomorrow = now_utc.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        ttl = max(1, ceil((tomorrow - now_utc).total_seconds()))
        result = await self._redis.eval(
            CHECK_AND_INCREMENT_SCRIPT,
            2,
            quota_key,
            _shared_key(quota_key),
            peak_id,
            str(self._daily_limit),
            str(ttl),
        )  # type: ignore[misc]

        if result == -1:
            logger.warning(
                "quota_exceeded",
                extra={
                    "peak_id": peak_id,
                },
            )
            raise QuotaExceededException("Daily quota exceeded")
        return bool(result == 1)

    @staticmethod
    def _user_quota_key(user_id: str, date: str) -> str:
        """Construit la clé quota utilisateur historique."""
        return f"quota:{user_id}:{date}"

    @staticmethod
    def _installation_quota_key(installation_hash: str, date: str) -> str:
        """Construit la clé quota d'une installation hachée."""
        return f"quota:installation:{installation_hash}:{date}"

    async def get_remaining_checks(self, user_id: str, date: str) -> int:
        """
        Retourne le nombre de sommets uniques restants.

        Args:
            user_id: ID utilisateur Supabase
            date: Date ISO 8601

        Returns:
            Nombre de sommets uniques restants (0 ou 1 pour limit=1)
        """
        quota_key = self._user_quota_key(user_id, date)
        unlocked_count = await self._redis.scard(quota_key)  # type: ignore[misc]
        return max(0, self._daily_limit - int(unlocked_count))

    async def delete_user_keys(self, user_id: str) -> None:
        """Supprime les clés quota d'un utilisateur (suppression de compte, RGPD).

        Best-effort : une panne Redis est loggée mais ne fait jamais échouer l'appelant.
        Les clés `quota:installation:*` (hash d'installation) ne sont pas liées au compte.
        """
        try:
            keys = [
                key
                async for key in self._redis.scan_iter(
                    match=self._user_quota_key(_escape_glob(user_id), "*"), count=100
                )
            ]
            if keys:
                await self._redis.delete(*keys)
        except Exception:
            logger.warning("quota_keys_cleanup_failed", exc_info=True)
