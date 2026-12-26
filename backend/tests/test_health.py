from unittest.mock import MagicMock

from app.api.routes import health as health_routes
from app.core.rate_limit import (
    limit_by_authenticated_user,
    limit_by_ip,
    limit_sensitive_action_by_authenticated_user,
)
from app.main import app
from fastapi.testclient import TestClient
from fastapi_limiter import FastAPILimiter
from sqlalchemy.exc import OperationalError


def test_health_check() -> None:
    client = TestClient(app)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "x-request-id" in response.headers
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


def test_readiness_check_reports_ready_when_db_and_redis_up(monkeypatch) -> None:
    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_engine = MagicMock()
    fake_engine.connect.return_value = fake_conn
    monkeypatch.setattr(health_routes, "get_engine", lambda: fake_engine)

    class FakeRedis:
        async def ping(self) -> bool:
            return True

    monkeypatch.setattr(FastAPILimiter, "redis", FakeRedis())
    client = TestClient(app)
    response = client.get("/api/v1/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "connected",
        "redis": "connected",
    }


def test_readiness_check_returns_503_when_redis_or_db_down(monkeypatch) -> None:
    fake_engine = MagicMock()
    fake_engine.connect.side_effect = OperationalError("stmt", {}, Exception("down"))
    monkeypatch.setattr(health_routes, "get_engine", lambda: fake_engine)
    monkeypatch.setattr(FastAPILimiter, "redis", None)
    client = TestClient(app)
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "database": "disconnected",
        "redis": "disconnected",
    }


def test_users_me_unauthorized_without_token_strict_401() -> None:
    app.dependency_overrides[limit_by_ip] = lambda: None
    try:
        client = TestClient(app)
        response = client.get("/api/v1/users/me")
        assert response.status_code == 401
        assert response.json()["code"] == "unauthorized"

        app.dependency_overrides[limit_sensitive_action_by_authenticated_user] = lambda: None
        patch_res = client.patch("/api/v1/users/me", json={"full_name": "Test User"})
        assert patch_res.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_users_me_invalid_token_strict_401() -> None:
    app.dependency_overrides[limit_by_ip] = lambda: None
    app.dependency_overrides[limit_by_authenticated_user] = lambda: None
    try:
        client = TestClient(app)
        response = client.get(
            "/api/v1/users/me",
            headers={"Authorization": "Bearer invalid.token.value"},
        )
        assert response.status_code == 401
        assert response.json()["code"] == "unauthorized"
    finally:
        app.dependency_overrides.clear()
