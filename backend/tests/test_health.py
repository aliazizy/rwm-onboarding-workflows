"""Tests for health and readiness endpoints."""
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch
from backend.app.main import app
from backend.app.db.pools import pool_manager, DatabasePoolManager
from backend.app.config import Settings, get_settings
from backend.scripts.db import get_bootstrap_dsn


def test_health_liveness() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "app_env" in data
    assert "app_name" in data


def test_health_readiness_healthy() -> None:
    with TestClient(app) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ready"
        assert data["database"]["app"] == "ok"
        assert data["database"]["auth"] == "ok"


def test_health_readiness_unhealthy() -> None:
    with TestClient(app) as client:
        # Simulate connection failure in readiness check
        with patch.object(pool_manager, "check_readiness", side_effect=RuntimeError("Connection refused")):
            response = client.get("/health/ready")
            assert response.status_code == 503
            data = response.json()
            assert data["status"] == "unavailable"
            assert data["detail"] == "Database connection unhealthy"
            # Ensure raw exception text is not leaked
            assert "error" not in data


def test_pool_identity_validation_rejects_wrong_role() -> None:
    """Verifies that attempting to initialize app pool with an unpermitted role fails fast."""
    mgr = DatabasePoolManager()
    # Attempt to initialize with postgres/superuser instead of brades_app_user
    with pytest.raises(RuntimeError, match="Security violation"):
        mgr.init_pools(
            app_dsn=get_bootstrap_dsn("brades_dev"),  # isolated cluster bootstrap role
            auth_dsn=get_settings().AUTH_DATABASE_URL,
        )
    # Ensure cleanup ran and pools were closed
    assert mgr._app_pool is None
    assert mgr._auth_pool is None


def test_production_settings_rejects_insecure_secret() -> None:
    """Settings validator rejects default or insecure secret in production."""
    with pytest.raises(ValueError, match="Insecure SECRET_KEY is not permitted"):
        Settings(
            APP_ENV="production",
            SECRET_KEY="dev-insecure-secret-key-change-in-production",
        )

    with pytest.raises(ValueError, match="at least 32 characters"):
        Settings(
            APP_ENV="production",
            SECRET_KEY="too-short",
        )
