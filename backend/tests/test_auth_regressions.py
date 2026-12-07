"""Focused login boundary and revocation regressions without a database."""
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import auth, ui
from backend.app.auth import service


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(ui.router)
    return TestClient(app)


def test_login_form_csrf(client, monkeypatch):
    login = MagicMock(side_effect=service.AuthenticationError("Invalid credentials"))
    monkeypatch.setattr(ui, "sign_in", login)
    page = client.get("/login")
    token = client.cookies["brades_login_csrf"]
    assert f'value="{token}"' in page.text
    for supplied in (None, "forged", "é"):
        data = {"email": "user@example.com", "password": "pw"}
        if supplied:
            data["csrf_token"] = supplied
        assert client.post("/login", data=data).status_code == 403
    login.assert_not_called()
    assert client.post("/login", data={"csrf_token": token}).status_code == 401
    assert token in client.post("/login", data={"csrf_token": token}).text
    other = TestClient(client.app)
    assert other.post("/login", data={"csrf_token": token}).status_code == 403


def test_api_requires_json_and_ignores_forwarded_ip(client, monkeypatch):
    login = MagicMock(side_effect=service.AuthenticationError("Invalid credentials"))
    monkeypatch.setattr(auth, "sign_in", login)
    assert client.post("/api/auth/login", data={"email": "a", "password": "b"}).status_code == 415
    login.assert_not_called()
    assert client.post("/api/auth/login", json={"email": "a", "password": "b"},
                       headers={"X-Forwarded-For": "198.51.100.1"}).status_code == 401
    assert login.call_args.kwargs["ip_address"] == "testclient"
    assert login.call_args.kwargs["password"] == "b"


@pytest.mark.parametrize("expired,suspended,code,reason", [
    (False, True, "ACCOUNT_SUSPENDED", "USER_SUSPENDED"),
    (True, False, "SESSION_EXPIRED", "EXPIRED"),
])
def test_revocation_commits_before_rejection(monkeypatch, expired, suspended, code, reason):
    cursor = MagicMock()
    cursor.fetchone.return_value = ("s", "u", "u@example.com", "csrf", "tenant",
                                   None, None, None, None, None, suspended, expired)
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    outcomes = []

    @contextmanager
    def transaction():
        try:
            yield conn
        except Exception:
            outcomes.append("rollback")
            raise
        else:
            outcomes.append("commit")

    monkeypatch.setattr(service.pool_manager, "auth_transaction", transaction)
    with pytest.raises(service.AuthenticationError) as exc:
        service.validate_session_token("raw-token")
    assert exc.value.code == code
    assert outcomes == ["commit"]
    assert cursor.execute.call_args.args[1] == (reason, "s")


def test_login_work_does_not_block_event_loop(monkeypatch):
    import asyncio
    import threading
    import httpx

    entered = threading.Event()
    release = threading.Event()

    def slow_sign_in(**kwargs):
        entered.set()
        assert release.wait(2), "login work blocked the event loop"
        raise service.AuthenticationError()

    monkeypatch.setattr(auth, "sign_in", slow_sign_in)
    app = FastAPI()
    app.include_router(auth.router)

    @app.get("/probe")
    async def probe():
        release.set()
        return {"ok": True}

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            task = asyncio.create_task(client.post("/api/auth/login", json={"email": "a", "password": "b"}))
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                assert (await asyncio.wait_for(client.get("/probe"), 1)).status_code == 200
                assert (await task).status_code == 401
            finally:
                release.set()
                await task

    asyncio.run(scenario())


def test_invitation_registration_requires_browser_and_invitation_bound_csrf(client, monkeypatch):
    connection = MagicMock()
    monkeypatch.setattr(ui, "get_optional_session", lambda request: None)
    monkeypatch.setattr(ui, "get_app_connection", connection)
    monkeypatch.setattr(ui, "resolve_invitation_token", lambda conn, token: {
        "is_expired": False, "status": "Issued", "tenant_trade_name": "Demo",
        "tenant_legal_name": "Demo", "recipient_email": "new@example.com", "expires_at": "tomorrow",
    })
    page = client.get("/invite/first")
    token = client.cookies["brades_invite_csrf"]
    assert f'name="csrf_token" value="{token}"' in page.text
    assert page.headers["cache-control"] == "no-store"
    cookie = page.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/invite/first" in cookie

    # Every invalid request must stop before account lookup or invitation work.
    connection.side_effect = AssertionError("invalid CSRF reached the database")
    create_session = MagicMock(side_effect=AssertionError("invalid CSRF created a session"))
    monkeypatch.setattr(ui, "create_session", create_session)
    url = "/invite/first/register-and-accept"
    for supplied in (None, "forged", "é"):
        data = {"password": "Password123!"}
        if supplied is not None:
            data["csrf_token"] = supplied
        response = client.post(url, data=data)
        assert response.status_code == 403
        assert "set-cookie" not in response.headers

    other = TestClient(client.app)
    assert other.post(url, data={"password": "Password123!", "csrf_token": token}).status_code == 403
    # Even an equal cookie/body pair needs a valid signature.
    other.cookies.set("brades_invite_csrf", "forged.same", path="/invite/first")
    assert other.post(url, data={"password": "Password123!", "csrf_token": "forged.same"}).status_code == 403
    # A signed token for one invitation cannot be used for another invitation.
    other.cookies.set("brades_invite_csrf", token, path="/invite/second")
    assert other.post("/invite/second/register-and-accept", data={"password": "Password123!", "csrf_token": token}).status_code == 403
    # A valid token gets past CSRF and reaches password validation.
    assert client.post(url, data={"password": "short", "csrf_token": token}).status_code == 400
    create_session.assert_not_called()
