"""Client invitation public resolution, registration, and acceptance endpoints."""
from typing import Any, Dict
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from backend.app.auth.dependencies import (
    AuthenticatedSession,
    TenantContext,
    require_csrf_protected_session,
    require_tenant_context,
    set_auth_cookies,
)
from backend.app.auth.service import (
    AuthenticationError,
    LoginThrottledError,
    authenticate_or_register_invitee,
    create_session,
    set_session_active_tenant,
)
from backend.app.config import get_settings
from backend.app.db.pools import get_app_connection, get_auth_connection, pool_manager
from backend.app.invitations.service import (
    accept_invitation,
    resolve_invitation_token,
)
from backend.app.outbox.service import local_outbox

router = APIRouter(prefix="/api/invitations", tags=["invitations"])


@router.get("/resolve/{token}")
def resolve_invitation_endpoint(token: str) -> Dict[str, Any]:
    """Pre-auth public endpoint to resolve invitation details and branding from a token."""
    with get_app_connection() as conn:
        invitation = resolve_invitation_token(conn, token)
    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "INVITATION_NOT_FOUND", "message": "Invalid or unknown invitation token"},
        )
    return invitation


@router.post("/accept")
def accept_invitation_endpoint(
    request: Request,
    body: Dict[str, Any],
    session: AuthenticatedSession = Depends(require_csrf_protected_session),
) -> Dict[str, Any]:
    """Authenticated client accepts an invitation for their active tenant context."""
    invitation_id = body.get("invitation_id")
    token = body.get("token")
    supplied_tenant_id = body.get("tenant_id")
    if not invitation_id and not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "invitation_id or token is required"},
        )

    if token:
        with get_app_connection() as conn:
            inv = resolve_invitation_token(conn, token)
        if not inv:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "INVITATION_NOT_FOUND", "message": "Invalid or unknown invitation token"},
            )
        if invitation_id and invitation_id != inv["invitation_id"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_INPUT", "message": "invitation_id does not match token"},
            )
        if supplied_tenant_id and supplied_tenant_id != inv["tenant_id"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_INPUT", "message": "tenant_id does not match token"},
            )
        tenant_id = inv["tenant_id"]
        invitation_id = inv["invitation_id"]
    else:
        tenant_id = supplied_tenant_id or session.active_tenant_id

    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "TENANT_REQUIRED", "message": "tenant_id could not be determined"},
        )

    try:
        with pool_manager.tenant_transaction(user_id=session.user_id, tenant_id=tenant_id) as conn:
            result = accept_invitation(conn, invitation_id)
        if result.get("status") == "EXPIRED":
            raise HTTPException(status_code=410, detail={"code": "INVITATION_EXPIRED", "message": "Invitation has expired"})
        set_session_active_tenant(session.session_id, tenant_id)
        return {"tenant_id": tenant_id, **result}
    except psycopg.Error as exc:
        msg = str(exc)
        if "INVITATION_ALREADY_ACCEPTED" in msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "ALREADY_ACCEPTED", "message": "Invitation has already been accepted"},
            ) from exc
        if "INVITATION_EXPIRED" in msg:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail={"code": "INVITATION_EXPIRED", "message": "Invitation has expired"},
            ) from exc
        if "INVITATION_REVOKED" in msg:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "INVITATION_REVOKED", "message": "Invitation has been revoked"},
            ) from exc
        if "NOT_AUTHORIZED" in msg:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "NOT_AUTHORIZED", "message": "Authenticated user does not match invitation recipient"},
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ACCEPT_FAILED", "message": msg.splitlines()[0]},
        ) from exc


@router.post("/register-and-accept")
def register_and_accept_endpoint(
    body: Dict[str, Any],
    request: Request,
    response: Response,
) -> Dict[str, Any]:
    """Public registration and invitation acceptance for new or existing clients."""
    token = body.get("token")
    password = body.get("password")
    if not token or not password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "token and password are required"},
        )
    if len(password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "WEAK_PASSWORD", "message": "Password must be at least 8 characters"},
        )

    # 1. Resolve invitation
    with get_app_connection() as conn:
        invitation = resolve_invitation_token(conn, token)
    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "INVITATION_NOT_FOUND", "message": "Invalid invitation token"},
        )
    if invitation.get("is_expired") or invitation.get("status") != "Issued":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVITATION_INACTIVE", "message": f"Invitation is {invitation.get('status')}"},
        )

    recipient_email = invitation["recipient_email"]
    tenant_id = invitation["tenant_id"]
    invitation_id = invitation["invitation_id"]
    client_ip = request.client.host if request.client else ""

    # 2. Authenticate existing account (with shared login throttling) or register new user
    try:
        user_id = authenticate_or_register_invitee(
            email=recipient_email,
            password=password,
            ip_address=client_ip,
        )
    except LoginThrottledError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": exc.code, "message": str(exc)},
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except AuthenticationError as exc:
        if exc.code == "ACCOUNT_SUSPENDED":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "USER_SUSPENDED", "message": exc.message},
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    # Accept first: failed or expired invitations must not create sessions.
    with pool_manager.tenant_transaction(user_id=user_id, tenant_id=tenant_id) as app_conn:
        accept_res = accept_invitation(app_conn, invitation_id)
    if accept_res.get("status") == "EXPIRED":
        raise HTTPException(status_code=410, detail={"code": "INVITATION_EXPIRED", "message": "Invitation has expired"})

    with get_auth_connection() as auth_conn:
        session_info = create_session(
            auth_conn,
            user_id=user_id,
            active_tenant_id=tenant_id,
            ip_address=request.client.host if request.client else "",
            user_agent=request.headers.get("user-agent", ""),
        )
        auth_conn.commit()

    # 5. Set session cookie
    set_auth_cookies(response, session_info.raw_token, session_info.csrf_token)

    return {
        "status": "ACCEPTED",
        "user_id": user_id,
        "email": recipient_email,
        "tenant_id": tenant_id,
        "case_id": accept_res.get("case_id"),
        "grant_id": accept_res.get("grant_id"),
        "csrf_token": session_info.csrf_token,
    }
