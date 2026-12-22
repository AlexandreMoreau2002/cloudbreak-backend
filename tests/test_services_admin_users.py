import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from collections.abc import AsyncIterator, Callable

import pytest
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.admin_audit_log import AdminAuditLog
from app.models.subscription import Subscription
from app.models.prediction import Prediction
from app.models.user import User
from app.models.peak import Peak
from app.services import admin_users

KEY = "k" * 32
ADMIN = "admin-uuid"
EMAIL = "Alex.Secret@example.com"


@pytest.fixture(autouse=True)
def _hash_key():
    with patch("app.services.admin_users.settings.audit_hash_key", KEY):
        yield


def _db(user: User | None = None, sub: Subscription | None = None, found_id: str | None = None):
    db = AsyncMock()
    db.add = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = found_id
    db.execute.return_value = result

    async def get(model, key, **kwargs):
        return user if model is User else sub

    db.get.side_effect = get
    return db


def _audits(db):
    return [c.args[0] for c in db.add.call_args_list if hasattr(c.args[0], "action")]


def test_hash_is_stable_case_insensitive_and_hides_email() -> None:
    digest = admin_users.hash_email(EMAIL)
    assert digest == admin_users.hash_email("  alex.secret@EXAMPLE.com ")
    assert len(digest) == 64 and "secret" not in digest


def test_hash_refuses_without_key() -> None:
    with patch("app.services.admin_users.settings.audit_hash_key", ""):
        with pytest.raises(admin_users.AuditDisabled):
            admin_users.hash_email(EMAIL)


async def test_lookup_found_audits_hash_and_user_id_without_email(caplog) -> None:
    sub = Subscription(user_id="u1", plan="premium", status="active", origin="granted")
    sub.expires_at = datetime.now(UTC) + timedelta(days=3)
    db = _db(found_id="u1", sub=sub)
    with caplog.at_level(logging.DEBUG):
        view = await admin_users.lookup_user(db, ADMIN, EMAIL)
    assert view.user_id == "u1" and view.premium_active and view.origin == "granted"
    (audit,) = _audits(db)
    assert audit.action == "user.lookup" and audit.result == "success"
    assert audit.actor_id == ADMIN and audit.target_user_id == "u1"
    assert audit.target_hash == admin_users.hash_email(EMAIL)
    dumped = " ".join(str(getattr(audit, c.name)) for c in audit.__table__.columns)
    assert "secret" not in dumped.lower() and "secret" not in caplog.text.lower()
    db.commit.assert_awaited_once()


async def test_lookup_without_subscription_is_free() -> None:
    view = await admin_users.lookup_user(_db(found_id="u1"), ADMIN, EMAIL)
    assert (view.plan, view.status, view.origin, view.premium_active) == (
        "free",
        "none",
        None,
        False,
    )


async def test_lookup_not_found_is_audited() -> None:
    db = _db()
    with pytest.raises(admin_users.UserNotFound):
        await admin_users.lookup_user(db, ADMIN, EMAIL)
    (audit,) = _audits(db)
    assert audit.result == "not_found" and audit.target_user_id is None
    assert audit.target_hash == admin_users.hash_email(EMAIL)
    db.commit.assert_awaited_once()


async def test_grant_creates_granted_subscription() -> None:
    db = _db(user=User(supabase_user_id="u1"))
    before = datetime.now(UTC)
    view = await admin_users.grant_premium(db, ADMIN, "u1", 30)
    assert view.premium_active and view.origin == "granted" and view.status == "active"
    assert view.expires_at is not None
    assert before + timedelta(days=30) <= view.expires_at <= datetime.now(UTC) + timedelta(days=30)
    audit = _audits(db)[0]
    assert (audit.action, audit.result, audit.grant_days) == ("subscription.grant", "success", 30)
    assert audit.target_user_id == "u1" and audit.target_hash is None


async def test_grant_extends_active_granted_subscription() -> None:
    end = datetime.now(UTC) + timedelta(days=10)
    sub = Subscription(user_id="u1", plan="premium", status="active", origin="granted")
    sub.expires_at = end
    view = await admin_users.grant_premium(
        _db(user=User(supabase_user_id="u1"), sub=sub), ADMIN, "u1", 5
    )
    assert view.expires_at == end + timedelta(days=5)


async def test_grant_restarts_from_now_when_expired_keeps_apple_ids() -> None:
    sub = Subscription(user_id="u1", plan="premium", status="expired", origin="apple")
    sub.expires_at = datetime.now(UTC) - timedelta(days=2)
    sub.original_transaction_id = "orig"
    view = await admin_users.grant_premium(
        _db(user=User(supabase_user_id="u1"), sub=sub), ADMIN, "u1", 7
    )
    assert view.premium_active and view.origin == "granted"
    assert sub.original_transaction_id == "orig"


@pytest.mark.parametrize("status", ["active", "trial"])
async def test_grant_refuses_active_apple_subscription(status: str) -> None:
    sub = Subscription(user_id="u1", plan="premium", status=status, origin="apple")
    sub.expires_at = datetime.now(UTC) + timedelta(days=20)
    db = _db(user=User(supabase_user_id="u1"), sub=sub)
    with pytest.raises(admin_users.AppleSubscriptionActive):
        await admin_users.grant_premium(db, ADMIN, "u1", 30)
    assert sub.origin == "apple" and sub.status == status
    assert _audits(db)[0].result == "conflict"
    db.commit.assert_awaited_once()


async def test_grant_unknown_user_is_audited() -> None:
    db = _db()
    with pytest.raises(admin_users.UserNotFound):
        await admin_users.grant_premium(db, ADMIN, "ghost", 30)
    assert _audits(db)[0].result == "not_found"


NOW = datetime.now(UTC)


def _account(user_id: str, email: str | None, age_days: int = 0) -> User:
    return User(
        supabase_user_id=user_id,
        email=email,
        auth_provider="apple",
        created_at=NOW - timedelta(days=age_days),
    )


def _list_db(total: int, rows: list, activity: list):
    db = AsyncMock()
    db.add = MagicMock()
    db.scalar.return_value = total
    accounts, counts = MagicMock(), MagicMock()
    accounts.all.return_value = rows
    counts.all.return_value = activity
    db.execute.side_effect = [accounts, counts]
    return db


def _compiled(statement):
    return statement.compile(dialect=postgresql.dialect())


async def test_list_maps_accounts_subscriptions_and_activity() -> None:
    trial = Subscription(user_id="u1", plan="premium", status="trial", origin="apple")
    trial.expires_at = NOW + timedelta(days=3)
    expired = Subscription(user_id="u2", plan="premium", status="expired", origin="apple")
    expired.expires_at = NOW - timedelta(days=3)
    rows = [
        (_account("u1", "a@b.fr"), trial),
        (_account("u2", "c@d.fr", 1), expired),
        (_account("u3", None, 2), None),
    ]
    db = _list_db(7, rows, [("u1", 3, NOW)])

    page = await admin_users.list_users(db, ADMIN, 3, 0)

    assert page.total == 7
    first, second, third = page.users
    assert first.model_dump() == {
        "email": "a@b.fr",
        "auth_provider": "apple",
        "created_at": NOW,
        "status": "trial",
        "premium_active": True,
        "peaks_viewed": 3,
        "last_activity_at": NOW,
    }
    assert (second.status, second.premium_active) == ("expired", False)
    assert (third.email, third.status, third.premium_active) == (None, "none", False)
    assert (third.peaks_viewed, third.last_activity_at) == (0, None)


async def test_list_queries_are_paginated_sorted_and_restricted_to_the_page() -> None:
    db = _list_db(1, [(_account("u1", "a@b.fr"), None)], [])

    await admin_users.list_users(db, ADMIN, 10, 20)

    accounts, activity = (_compiled(call.args[0]) for call in db.execute.await_args_list)
    assert "count(*)" in str(_compiled(db.scalar.await_args.args[0]))
    assert "LEFT OUTER JOIN subscriptions" in str(accounts)
    assert "ORDER BY users.created_at DESC, users.supabase_user_id" in str(accounts)
    assert {10, 20} <= set(accounts.params.values())
    assert "predictions.user_id IN" in str(activity) and "GROUP BY" in str(activity)
    assert activity.params == {"user_id_1": ["u1"]}


async def test_list_counts_distinct_peaks_not_prediction_rows() -> None:
    db = _list_db(1, [(_account("u1", "a@b.fr"), None)], [])

    await admin_users.list_users(db, ADMIN, 50, 0)

    sql = str(_compiled(db.execute.await_args_list[1].args[0]))
    assert "count(distinct(predictions.peak_id))" in sql
    assert "max(predictions.created_at)" in sql


async def test_list_empty_page_skips_activity_and_is_still_audited() -> None:
    db = _list_db(2, [], [])

    page = await admin_users.list_users(db, ADMIN, 50, 100)

    assert (page.total, page.users) == (2, [])
    db.execute.assert_awaited_once()
    assert _audits(db)[0].action == "user.list"
    db.commit.assert_awaited_once()


async def test_list_audits_without_email(caplog) -> None:
    db = _list_db(1, [(_account("u1", EMAIL), None)], [])

    with caplog.at_level(logging.DEBUG):
        await admin_users.list_users(db, ADMIN, 50, 0)

    (audit,) = _audits(db)
    assert (audit.actor_id, audit.action, audit.result) == (ADMIN, "user.list", "success")
    assert audit.target_hash is None and audit.target_user_id is None
    dumped = " ".join(str(getattr(audit, c.name)) for c in audit.__table__.columns)
    assert "secret" not in dumped.lower() and "secret" not in caplog.text.lower()
    db.commit.assert_awaited_once()


async def test_list_returns_nothing_when_audit_commit_fails() -> None:
    db = _list_db(1, [(_account("u1", EMAIL), None)], [])
    db.commit.side_effect = RuntimeError("audit down")

    with pytest.raises(RuntimeError, match="audit down"):
        await admin_users.list_users(db, ADMIN, 50, 0)


@pytest.fixture(scope="module")
def migrated_postgresql_url(
    postgresql_database_url: URL, upgrade_postgresql: Callable[[str], None]
) -> URL:
    upgrade_postgresql("head")
    return postgresql_database_url


@pytest.fixture
async def pg(migrated_postgresql_url: URL) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(migrated_postgresql_url)
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


async def test_list_users_against_postgresql(pg: AsyncSession) -> None:
    sub = Subscription(user_id="new-b", plan="premium", status="active", origin="granted")
    sub.expires_at = NOW + timedelta(days=3)
    for peak in ("peak-1", "peak-2"):
        pg.add(Peak(id=peak, slug=peak, name=peak, lat=45, lng=5, altitude=1500))
    pg.add_all([_account("old", "o@b.fr", 5), _account("new-b", "b@b.fr")])
    pg.add_all([_account("new-a", None), sub])
    await pg.flush()
    pg.add_all(
        Prediction(
            peak_id=peak,
            user_id=user_id,
            date="2026-12-22",
            hour=7,
            score=80,
            verdict="good",
            cloud_base=1200,
            created_at=NOW - timedelta(days=age),
        )
        for user_id, peak, age in (
            ("new-b", "peak-1", 0),
            ("new-b", "peak-1", 2),
            ("new-b", "peak-2", 3),
            ("old", "peak-1", 1),
            ("anonymous", "peak-2", 0),
        )
    )
    await pg.commit()

    first = await admin_users.list_users(pg, ADMIN, 2, 0)
    second = await admin_users.list_users(pg, ADMIN, 2, 2)

    assert first.total == second.total == 3
    assert [u.email for u in first.users] == [None, "b@b.fr"]
    assert (first.users[1].peaks_viewed, first.users[1].last_activity_at) == (2, NOW)
    assert first.users[1].premium_active
    assert [(u.email, u.peaks_viewed) for u in second.users] == [("o@b.fr", 1)]
    audits = (await pg.scalars(select(AdminAuditLog))).all()
    assert [a.action for a in audits] == ["user.list", "user.list"]
