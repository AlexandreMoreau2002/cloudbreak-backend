from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient, ASGITransport
from fastapi.testclient import TestClient

from app.main import app
from app.services.quota import RELEASE_SCRIPT


client = TestClient(app)
SECRET = "s" * 32


def test_get_me_without_token() -> None:
    response = client.get("/api/v1/user/me")
    assert response.status_code == 403


def test_get_me_invalid_token() -> None:
    response = client.get(
        "/api/v1/user/me",
        headers={"Authorization": "Bearer token.invalide.ici"},
    )
    assert response.status_code == 401


def test_get_me_valid_token() -> None:
    payload = {"sub": "user-123", "email": "test@cloudbreak.app"}
    with (
        patch("app.core.dependencies.decode_supabase_jwt", return_value=payload),
        patch(
            "app.api.v1.endpoints.user.get_user_profile",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        response = client.get(
            "/api/v1/user/me",
            headers={"Authorization": "Bearer valid.token.here"},
        )
    assert response.status_code == 200
    assert response.json()["id"] == "user-123"
    assert response.json()["email"] == "test@cloudbreak.app"


def test_current_user_exposes_anonymous_claim() -> None:
    """Le JWT Supabase anonyme conserve son statut jusqu'aux dépendances métier."""
    from app.core.dependencies import decode_user_payload

    user = decode_user_payload({"sub": "guest", "is_anonymous": True})

    assert user == {
        "id": "guest",
        "email": None,
        "is_anonymous": True,
        "auth_provider": "email",
    }


def test_current_user_defaults_to_permanent_when_claim_is_absent() -> None:
    """Les JWT permanents existants sans claim explicite restent compatibles."""
    from app.core.dependencies import decode_user_payload

    user = decode_user_payload({"sub": "user-123", "email": "test@cloudbreak.app"})

    assert user["is_anonymous"] is False


def test_current_user_reads_provider_from_app_metadata() -> None:
    """Le provider Supabase (ex: apple) est exposé comme auth_provider."""
    from app.core.dependencies import decode_user_payload

    user = decode_user_payload({"sub": "user-123", "app_metadata": {"provider": "apple"}})

    assert user["auth_provider"] == "apple"


def test_get_me_token_without_sub() -> None:
    payload = {"email": "test@cloudbreak.app"}
    with patch("app.core.dependencies.decode_supabase_jwt", return_value=payload):
        response = client.get(
            "/api/v1/user/me",
            headers={"Authorization": "Bearer valid.token.here"},
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_get_redis_returns_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import dependencies

    fake_redis = object()
    monkeypatch.setattr(dependencies, "_redis", None)

    with patch.object(
        dependencies.Redis,  # type: ignore[attr-defined]
        "from_url",
        return_value=fake_redis,
    ) as from_url:
        first = await dependencies.get_redis()
        second = await dependencies.get_redis()

    assert first is fake_redis
    assert second is fake_redis
    from_url.assert_called_once()

    monkeypatch.setattr(dependencies, "_redis", None)


@pytest.mark.asyncio
async def test_check_quota_sans_peak_id_retourne_422() -> None:
    """check_quota sans peak_id dans les query params → 422 (FastAPI validation)."""
    from app.core.dependencies import get_current_user, get_redis

    mock_redis = AsyncMock()
    mock_redis.sismember.return_value = False
    mock_redis.scard.return_value = 0

    async def mock_get_redis_impl() -> AsyncMock:
        return mock_redis

    try:
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "user-123",
            "email": "test@cloudbreak.app",
        }
        app.dependency_overrides[get_redis] = mock_get_redis_impl

        with patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                # Appel sans peak_id — date et hour requis pour passer la validation FastAPI
                response = await client.get(
                    "/api/v1/score",
                    params={"date": "2026-10-15", "hour": 7},
                )

        assert response.status_code == 422
        body = response.json()
        assert body is not None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_check_quota_peak_id_vide_retourne_422() -> None:
    """check_quota avec peak_id='' (chaîne vide) → 422 + code VALIDATION_ERROR."""
    from app.core.dependencies import get_current_user, get_redis

    mock_redis = AsyncMock()
    mock_redis.sismember.return_value = False
    mock_redis.scard.return_value = 0

    async def mock_get_redis_impl() -> AsyncMock:
        return mock_redis

    try:
        app.dependency_overrides[get_current_user] = lambda: {
            "id": "user-123",
            "email": "test@cloudbreak.app",
        }
        app.dependency_overrides[get_redis] = mock_get_redis_impl

        with patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                # peak_id vide explicitement → check_quota lève 422
                response = await client.get(
                    "/api/v1/score",
                    params={"peak_id": "", "date": "2026-10-15", "hour": 7},
                )

        assert response.status_code == 422
        body = response.json()
        detail = body.get("detail")
        # Quand c'est notre HTTPException custom, detail est un dict avec "code"
        if isinstance(detail, dict):
            assert detail.get("code") == "VALIDATION_ERROR"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_get_user_subscription_returns_db_record() -> None:
    from app.core.dependencies import get_user_subscription

    subscription = MagicMock(plan="pro")
    result_proxy = MagicMock()
    result_proxy.scalar_one_or_none.return_value = subscription
    db = AsyncMock()
    db.execute.return_value = result_proxy

    result = await get_user_subscription("user-123", db)

    assert result is subscription
    db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_quota_bypass_appelle_track_quota_bypassed() -> None:
    from app.core.dependencies import check_quota
    from datetime import UTC, datetime, timedelta

    subscription = MagicMock(
        plan="premium",
        status="active",
        expires_at=datetime.now(UTC) + timedelta(days=10),
    )
    db = AsyncMock()
    request = MagicMock()
    request.query_params = {"peak_id": "peak-1"}

    with (
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=subscription,
        ),
        patch("app.core.dependencies.track") as mock_track,
    ):
        result = await check_quota(
            request=request, user={"id": "user-123"}, redis=AsyncMock(), db=db
        )

    assert result == {"id": "user-123", "plan": "premium"}
    mock_track.assert_called_once_with("quota_bypassed", "user-123", {"plan": "premium"})


@pytest.mark.asyncio
async def test_check_quota_exceeded_appelle_track_quota_exceeded() -> None:
    from app.core.dependencies import check_quota
    from app.services.quota import QuotaExceededException

    db = AsyncMock()
    request = MagicMock()
    request.query_params = {"peak_id": "peak-1"}

    with (
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.core.dependencies.QuotaService.check_and_increment",
            new_callable=AsyncMock,
            side_effect=QuotaExceededException("quota atteint"),
        ),
        patch("app.core.dependencies.track") as mock_track,
    ):
        with pytest.raises(Exception):
            await check_quota(request=request, user={"id": "user-123"}, redis=AsyncMock(), db=db)

    mock_track.assert_called_once_with(
        "quota_exceeded", "user-123", {"peak_id": "peak-1", "plan": "free"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "installation_id",
    [None, "", "not-a-uuid", "6ba7b810-9dad-11d1-80b4-00c04fd430c8"],
)
async def test_anonymous_quota_rejects_invalid_installation_id_without_redis(
    installation_id: str | None,
) -> None:
    """Un invité sans UUID v4 valide reçoit 400 avant tout accès Redis."""
    from app.core.dependencies import check_quota
    from app.core.errors import ApiError

    request = MagicMock()
    request.query_params = {"peak_id": "peak-1"}
    request.headers = (
        {"X-Cloudbreak-Installation-Id": installation_id} if installation_id is not None else {}
    )
    request.client = MagicMock(host="198.51.100.8")
    redis = AsyncMock()

    with patch(
        "app.core.dependencies.get_user_subscription",
        new_callable=AsyncMock,
        return_value=None,
    ):
        with pytest.raises(ApiError) as raised:
            await check_quota(
                request=request,
                user={"id": "guest-123", "is_anonymous": True},
                redis=redis,
                db=AsyncMock(),
            )

    assert raised.value.status_code == 400
    assert raised.value.code == "INSTALLATION_ID_INVALID"
    redis.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_anonymous_quota_rejects_client_ip_unavailable_without_redis() -> None:
    """Un invité sans IP pair est refusé après validation de son UUID d'installation."""
    from app.core.dependencies import check_quota
    from app.core.errors import ApiError

    request = MagicMock()
    request.query_params = {"peak_id": "peak-1"}
    request.headers = {"X-Cloudbreak-Installation-Id": "550e8400-e29b-41d4-a716-446655440000"}
    request.client = None
    redis = AsyncMock()

    with patch(
        "app.core.dependencies.get_user_subscription",
        new_callable=AsyncMock,
        return_value=None,
    ):
        with pytest.raises(ApiError) as raised:
            await check_quota(
                request=request,
                user={"id": "guest-123", "is_anonymous": True},
                redis=redis,
                db=AsyncMock(),
            )

    assert raised.value.status_code == 503
    assert raised.value.code == "CLIENT_IP_UNAVAILABLE"
    redis.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_anonymous_quota_runs_rate_installation_then_user_quota() -> None:
    """Le pipeline invité respecte l'ordre IP, installation hachée, puis utilisateur."""
    from datetime import UTC, datetime
    from app.core.dependencies import check_quota

    calls: list[tuple[str, ...]] = []
    request = MagicMock()
    request.query_params = {"peak_id": "peak-1"}
    request.headers = {
        "X-Cloudbreak-Installation-Id": "550e8400-e29b-41d4-a716-446655440000",
        "X-Forwarded-For": "203.0.113.99",
    }
    request.client = MagicMock(host="198.51.100.8")

    async def record_rate_limit(client_ip: str) -> None:
        calls.append(("rate", client_ip))

    async def record_installation_quota(installation_hash: str, date: str, peak_id: str) -> None:
        calls.append(("installation", installation_hash, date, peak_id))

    async def record_user_quota(user_id: str, date: str, peak_id: str) -> None:
        calls.append(("user", user_id, date, peak_id))

    with (
        patch("app.core.dependencies.datetime") as mock_datetime,
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.core.dependencies.RateLimitService.check_anonymous_score",
            new_callable=AsyncMock,
            side_effect=record_rate_limit,
        ),
        patch(
            "app.core.dependencies.QuotaService.check_and_increment_installation",
            new_callable=AsyncMock,
            side_effect=record_installation_quota,
        ),
        patch(
            "app.core.dependencies.QuotaService.check_and_increment",
            new_callable=AsyncMock,
            side_effect=record_user_quota,
        ),
    ):
        mock_datetime.now.return_value = datetime(2026, 9, 28, tzinfo=UTC)
        result = await check_quota(
            request=request,
            user={"id": "guest-123", "is_anonymous": True},
            redis=AsyncMock(),
            db=AsyncMock(),
        )

    assert result["plan"] == "free"
    assert calls == [
        ("rate", "198.51.100.8"),
        (
            "installation",
            "a3a9e1ed9732cab28868127be00f1ce921acaefdd5c3b23a6e9e0072bd9c1a34",
            "2026-09-28",
            "peak-1",
        ),
        ("user", "guest-123", "2026-09-28", "peak-1"),
    ]


@pytest.mark.asyncio
async def test_anonymous_rate_limit_maps_to_stable_429_error() -> None:
    """Le dépassement IP est exposé comme une erreur API stable sans continuer les quotas."""
    from app.core.dependencies import check_quota
    from app.core.errors import ApiError
    from app.services.rate_limit import RateLimitExceededException

    request = MagicMock()
    request.query_params = {"peak_id": "peak-1"}
    request.headers = {"X-Cloudbreak-Installation-Id": "550e8400-e29b-41d4-a716-446655440000"}
    request.client = MagicMock(host="198.51.100.8")

    with (
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.core.dependencies.RateLimitService.check_anonymous_score",
            new_callable=AsyncMock,
            side_effect=RateLimitExceededException("limit reached"),
        ),
        patch(
            "app.core.dependencies.QuotaService.check_and_increment_installation",
            new_callable=AsyncMock,
        ) as installation_quota,
        patch(
            "app.core.dependencies.QuotaService.check_and_increment",
            new_callable=AsyncMock,
        ) as user_quota,
    ):
        with pytest.raises(ApiError) as raised:
            await check_quota(
                request=request,
                user={"id": "guest-123", "is_anonymous": True},
                redis=AsyncMock(),
                db=AsyncMock(),
            )

    assert raised.value.status_code == 429
    assert raised.value.code == "RATE_LIMIT_EXCEEDED"
    installation_quota.assert_not_awaited()
    user_quota.assert_not_awaited()


def test_require_cron_secret_disabled_when_not_configured_returns_503() -> None:
    from app.core.errors import ApiError
    from app.core.dependencies import require_cron_secret

    with patch("app.core.dependencies.settings.internal_cron_secret", ""):
        with pytest.raises(ApiError) as raised:
            require_cron_secret("anything")
    assert raised.value.status_code == 503
    assert raised.value.code == "INTERNAL_JOBS_DISABLED"


@pytest.mark.parametrize("provided", [None, "", "wrong"])
def test_require_cron_secret_rejects_missing_or_wrong_secret_with_403(
    provided: str | None,
) -> None:
    from app.core.errors import ApiError
    from app.core.dependencies import require_cron_secret

    with patch("app.core.dependencies.settings.internal_cron_secret", SECRET):
        with pytest.raises(ApiError) as raised:
            require_cron_secret(provided)
    assert raised.value.status_code == 403
    assert raised.value.code == "INTERNAL_AUTH_FAILED"


def test_require_cron_secret_accepts_the_configured_secret() -> None:
    from app.core.dependencies import require_cron_secret

    with patch("app.core.dependencies.settings.internal_cron_secret", SECRET):
        assert require_cron_secret(SECRET) is None


def test_require_cron_secret_weak_secret_returns_503_and_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.core import dependencies
    from app.core.errors import ApiError
    from app.core.dependencies import require_cron_secret

    dependencies._weak_secret_warned = False
    with patch("app.core.dependencies.settings.internal_cron_secret", "weak-secret"):
        with caplog.at_level("WARNING"):
            for _ in range(2):
                with pytest.raises(ApiError) as raised:
                    require_cron_secret("weak-secret")
                assert raised.value.status_code == 503
                assert raised.value.code == "INTERNAL_JOBS_DISABLED"
    warnings = [r for r in caplog.records if r.message == "internal_cron_secret_too_weak"]
    assert len(warnings) == 1
    assert "weak-secret" not in caplog.text


def _free_request(peak_id: str = "peak-1", installation_id: str | None = None) -> MagicMock:
    """Requête de score d'un compte sans abonnement."""
    request = MagicMock()
    request.query_params = {"peak_id": peak_id}
    request.headers = (
        {"X-Cloudbreak-Installation-Id": installation_id} if installation_id is not None else {}
    )
    request.client = MagicMock(host="198.51.100.8")
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(("script_result", "unlocked"), [(1, True), (0, False)])
async def test_check_quota_records_whether_this_request_unlocked_the_peak(
    script_result: int, unlocked: bool
) -> None:
    """check_quota retient le sommet ouvert par la requête, pour pouvoir le rendre."""
    from datetime import UTC, datetime
    from app.core.dependencies import check_quota

    redis = AsyncMock()
    redis.eval.return_value = script_result

    with (
        patch("app.core.dependencies.datetime") as mock_datetime,
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        mock_datetime.now.return_value = datetime(2026, 12, 8, tzinfo=UTC)
        result = await check_quota(
            request=_free_request(), user={"id": "user-123"}, redis=redis, db=AsyncMock()
        )

    assert result["quota_unlock"] == {
        "date": "2026-12-08",
        "peak_id": "peak-1",
        "user": unlocked,
        "installation_hash": None,
    }


@pytest.mark.asyncio
async def test_check_quota_records_the_installation_unlock_of_a_guest() -> None:
    """Un invité garde aussi le hash de l'installation qui vient d'ouvrir le sommet."""
    from app.core.dependencies import check_quota

    redis = AsyncMock()
    redis.eval.return_value = 1
    request = _free_request(installation_id="550e8400-e29b-41d4-a716-446655440000")

    with (
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.core.dependencies.RateLimitService.check_anonymous_score",
            new_callable=AsyncMock,
        ),
    ):
        result = await check_quota(
            request=request,
            user={"id": "guest-123", "is_anonymous": True},
            redis=redis,
            db=AsyncMock(),
        )

    assert result["quota_unlock"]["user"] is True
    assert result["quota_unlock"]["installation_hash"] == (
        "a3a9e1ed9732cab28868127be00f1ce921acaefdd5c3b23a6e9e0072bd9c1a34"
    )


@pytest.mark.asyncio
async def test_refund_quota_releases_only_what_this_request_unlocked() -> None:
    """Le remboursement retire le sommet des SET que la requête a remplis, et d'eux seuls."""
    from app.core.dependencies import refund_quota

    redis = AsyncMock()
    user = {
        "id": "guest-123",
        "quota_unlock": {
            "date": "2026-12-08",
            "peak_id": "peak-1",
            "user": True,
            "installation_hash": "a" * 64,
        },
    }

    await refund_quota(user, redis)

    installation_key = f"quota:installation:{'a' * 64}:2026-12-08"
    removed = [call.args for call in redis.eval.await_args_list]
    assert removed == [
        (RELEASE_SCRIPT, 2, installation_key, f"{installation_key}:shared", "peak-1"),
        (
            RELEASE_SCRIPT,
            2,
            "quota:guest-123:2026-12-08",
            "quota:guest-123:2026-12-08:shared",
            "peak-1",
        ),
    ]
    assert "quota_unlock" not in user


@pytest.mark.asyncio
async def test_refund_quota_logs_a_skip_when_another_request_used_the_peak(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si une autre requête s'est appuyée sur le sommet, le script refuse et on le trace."""
    import logging
    from app.core.dependencies import refund_quota

    redis = AsyncMock()
    redis.eval.return_value = 0
    user = {
        "id": "user-123",
        "quota_unlock": {
            "date": "2026-12-08",
            "peak_id": "peak-1",
            "user": True,
            "installation_hash": None,
        },
    }

    with caplog.at_level(logging.INFO, logger="app.core.dependencies"):
        await refund_quota(user, redis)

    assert [r.message for r in caplog.records] == ["quota_refund_skipped"]


@pytest.mark.asyncio
async def test_refund_quota_keeps_a_peak_unlocked_by_an_earlier_request() -> None:
    """Un sommet déjà ouvert plus tôt dans la journée n'est pas rendu."""
    from app.core.dependencies import refund_quota

    redis = AsyncMock()
    user = {
        "id": "user-123",
        "quota_unlock": {
            "date": "2026-12-08",
            "peak_id": "peak-1",
            "user": False,
            "installation_hash": None,
        },
    }

    await refund_quota(user, redis)

    redis.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_refund_quota_does_nothing_for_a_premium_user() -> None:
    """Sans quota consommé (Premium), il n'y a rien à rendre."""
    from app.core.dependencies import refund_quota

    redis = AsyncMock()

    await refund_quota({"id": "user-123", "plan": "premium"}, redis)

    redis.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_refund_quota_swallows_a_redis_failure() -> None:
    """Une panne Redis pendant le remboursement ne masque pas l'erreur météo d'origine."""
    from app.core.dependencies import refund_quota

    redis = AsyncMock()
    redis.eval.side_effect = ConnectionError("redis down")
    user = {
        "id": "user-123",
        "quota_unlock": {
            "date": "2026-12-08",
            "peak_id": "peak-1",
            "user": True,
            "installation_hash": None,
        },
    }

    await refund_quota(user, redis)

    redis.eval.assert_awaited_once()


def _guest_patches():  # type: ignore[no-untyped-def]
    """Abonnement absent et rate limit IP neutre pour un invité."""
    return (
        patch(
            "app.core.dependencies.get_user_subscription",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.core.dependencies.RateLimitService.check_anonymous_score",
            new_callable=AsyncMock,
        ),
    )


@pytest.mark.asyncio
async def test_guest_refused_by_account_quota_releases_the_installation_unlock() -> None:
    """Si le compte refuse après que l'installation a accepté, l'installation est rendue."""
    from fastapi import HTTPException
    from app.core.dependencies import check_quota

    redis = AsyncMock()
    redis.eval.side_effect = [1, -1, 1]
    request = _free_request(installation_id="550e8400-e29b-41d4-a716-446655440000")
    subscription_patch, rate_patch = _guest_patches()

    with subscription_patch, rate_patch, pytest.raises(HTTPException) as raised:
        await check_quota(
            request=request,
            user={"id": "guest-123", "is_anonymous": True},
            redis=redis,
            db=AsyncMock(),
        )

    assert raised.value.status_code == 429
    script, _numkeys, removed_key, shared_key, removed_peak = redis.eval.await_args.args
    assert script == RELEASE_SCRIPT
    assert removed_key.startswith("quota:installation:a3a9e1ed")
    assert shared_key == f"{removed_key}:shared"
    assert removed_peak == "peak-1"


@pytest.mark.asyncio
async def test_guest_refused_on_an_installation_peak_opened_earlier_keeps_it() -> None:
    """Un sommet que l'installation avait déjà ouvert n'est pas rendu sur un refus du compte."""
    from fastapi import HTTPException
    from app.core.dependencies import check_quota

    redis = AsyncMock()
    redis.eval.side_effect = [0, -1]
    request = _free_request(installation_id="550e8400-e29b-41d4-a716-446655440000")
    subscription_patch, rate_patch = _guest_patches()

    with subscription_patch, rate_patch, pytest.raises(HTTPException):
        await check_quota(
            request=request,
            user={"id": "guest-123", "is_anonymous": True},
            redis=redis,
            db=AsyncMock(),
        )

    assert redis.eval.await_count == 2  # les deux vérifications, aucun script de remboursement
