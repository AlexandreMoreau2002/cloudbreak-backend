from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_redis, require_admin
from app.db.session import get_db
from app.models.user import User
from app.main import app


def test_admin_overview_writes_an_audit_entry_for_each_successful_call() -> None:
    db = AsyncMock(spec=AsyncSession)
    app.dependency_overrides[require_admin] = lambda: {"id": "admin-id"}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_redis] = lambda: AsyncMock()
    response_body = {
        "generated_at": "2026-11-23T00:00:00Z",
        "kpis": {"users_total": {"value": 3, "delta_7d": None}},
        "checks_daily": [],
        "series_90d": [{"date": "2026-11-23", "users_total": None}],
        "crons": [],
        "server": {},
    }
    with patch("app.api.v1.endpoints.admin.build_overview", AsyncMock(return_value=response_body)):
        response = TestClient(app).get("/api/v1/admin/overview")
    app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json() == response_body
    assert response.json()["kpis"]["users_total"]["delta_7d"] is None
    assert "users_total" in response.json()["series_90d"][0]
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


def test_admin_overview_rolls_back_before_auditing_an_error() -> None:
    db = AsyncMock(spec=AsyncSession)
    app.dependency_overrides[require_admin] = lambda: {"id": "admin-id"}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_redis] = lambda: AsyncMock()
    with patch("app.api.v1.endpoints.admin.build_overview", AsyncMock(side_effect=RuntimeError)):
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/api/v1/admin/overview")
    app.dependency_overrides.clear()
    assert response.status_code == 500
    db.rollback.assert_awaited_once()
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


def test_admin_user_list_returns_no_data_when_the_audit_fails() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.add = MagicMock()
    db.scalar.return_value = 1
    accounts, activity = MagicMock(), MagicMock()
    account = User(
        supabase_user_id="user-id-1",
        email="secret@example.com",
        auth_provider="email",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    accounts.all.return_value = [(account, None)]
    activity.all.return_value = []
    db.execute.side_effect = [accounts, activity]
    db.commit.side_effect = RuntimeError
    app.dependency_overrides[require_admin] = lambda: {"id": "admin-id"}
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/api/v1/admin/users")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 500
    assert "secret" not in response.text and "user-id-1" not in response.text
