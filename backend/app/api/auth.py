"""Authentication and tenant selection API endpoints."""
from dataclasses import asdict
from typing import Any, Dict, Tuple
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from backend.app.auth.dependencies import (
    clear_auth_cookies,
    require_authenticated_session,
    require_csrf_protected_session,
    set_auth_cookies,
)
from backend.app.auth.resolvers import resolve_user_access
from backend.app.auth.service import (
    AuthenticatedSession,
    AuthenticationError,
    LoginThrottledError,
    revoke_session,
    set_session_active_tenant,
    sign_in,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


async def _parse_payload(request: Request) -> Dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            data = await request.json()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}
    if "application/x-www-form-urlencoded" in content_type:
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        return {k: v[0] if v else "" for k, v in parsed.items()}
    return {}


def _get_client_metadata(request: Request) -> Tuple[str, str]:
    ip_addr = ""
    if request.client and request.client.host:
        ip_addr = request.client.host
    user_agent = request.headers.get("user-agent", "")
    return ip_addr, user_agent


@router.post("/login")
def api_login(request: Request, response: Response, payload: Dict[str, Any] = Depends(_parse_payload)) -> Dict[str, Any]:
    # Browser forms cannot submit JSON; reject simple cross-origin form requests.
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Login requires application/json")
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    ip_addr, user_agent = _get_client_metadata(request)

    try:
        result = sign_in(
            email=email,
            password=password,
            ip_address=ip_addr,
            user_agent=user_agent,
        )
    except LoginThrottledError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": exc.code, "message": str(exc)},
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except AuthenticationError as exc:
        status_code = (
            status.HTTP_403_FORBIDDEN
            if exc.code == "ACCOUNT_SUSPENDED"
            else status.HTTP_401_UNAUTHORIZED
        )
        raise HTTPException(
            status_code=status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    access = resolve_user_access(result.session.user_id)
    set_auth_cookies(
        response=response,
        raw_session_token=result.raw_session_token,
        csrf_token=result.session.csrf_token,
    )

    return {
        "status": "authenticated",
        "user": {
            "user_id": result.session.user_id,
            "email": result.session.auth_email,
        },
        "session": {
            "session_id": result.session.session_id,
            "csrf_token": result.session.csrf_token,
            "active_tenant_id": result.session.active_tenant_id,
            "expires_at": result.session.expires_at.isoformat(),
        },
        "tenants": [asdict(t) for t in access.tenants],
        "staff_memberships": [asdict(m) for m in access.staff_memberships],
        "portal_grants": [asdict(g) for g in access.portal_grants],
    }


@router.post("/logout")
def api_logout(
    response: Response,
    session: AuthenticatedSession = Depends(require_csrf_protected_session),
) -> Dict[str, Any]:
    revoke_session(session_id=session.session_id, reason="LOGOUT")
    clear_auth_cookies(response)
    return {"status": "signed_out"}


@router.get("/me")
def api_me(
    session: AuthenticatedSession = Depends(require_authenticated_session),
) -> Dict[str, Any]:
    access = resolve_user_access(session.user_id)
    active_tenant = session.active_tenant_id
    if active_tenant and not access.is_authorized_for_tenant(active_tenant):
        active_tenant = None

    return {
        "user": {
            "user_id": session.user_id,
            "email": session.auth_email,
        },
        "session": {
            "session_id": session.session_id,
            "csrf_token": session.csrf_token,
            "active_tenant_id": active_tenant,
            "expires_at": session.expires_at.isoformat(),
        },
        "tenants": [asdict(t) for t in access.tenants],
        "staff_memberships": [asdict(m) for m in access.staff_memberships],
        "portal_grants": [asdict(g) for g in access.portal_grants],
    }


@router.get("/tenants")
def api_list_user_tenants(
    session: AuthenticatedSession = Depends(require_authenticated_session),
) -> Dict[str, Any]:
    access = resolve_user_access(session.user_id)
    return {
        "active_tenant_id": (
            session.active_tenant_id
            if session.active_tenant_id and access.is_authorized_for_tenant(session.active_tenant_id)
            else None
        ),
        "tenants": [asdict(t) for t in access.tenants],
        "staff_memberships": [asdict(m) for m in access.staff_memberships],
        "portal_grants": [asdict(g) for g in access.portal_grants],
    }


@router.post("/select-tenant")
def api_select_tenant(
    request: Request,
    payload: Dict[str, Any] = Depends(_parse_payload),
    session: AuthenticatedSession = Depends(require_csrf_protected_session),
) -> Dict[str, Any]:
    tenant_id = str(payload.get("tenant_id") or "").strip()
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "tenant_id is required"},
        )

    access = resolve_user_access(session.user_id, tenant_id=tenant_id)
    if not access.is_authorized_for_tenant(tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "NOT_AUTHORIZED_FOR_TENANT",
                "message": "User is not authorized to access the requested tenant",
            },
        )

    set_session_active_tenant(session.session_id, tenant_id)
    staff_membership = access.get_staff_membership(tenant_id)
    portal_grants = access.get_portal_grants(tenant_id)

    return {
        "status": "tenant_selected",
        "active_tenant_id": tenant_id,
        "tenant": asdict(access.tenants[0]) if access.tenants else {"tenant_id": tenant_id},
        "staff_membership": asdict(staff_membership) if staff_membership else None,
        "portal_grants": [asdict(g) for g in portal_grants],
    }
