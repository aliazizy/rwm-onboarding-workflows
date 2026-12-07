"""FastAPI dependencies for HttpOnly session cookies, CSRF protection, and tenant transactions."""
from dataclasses import dataclass
import hashlib
import hmac
from typing import Generator, List, Optional
from urllib.parse import parse_qs

import psycopg
from fastapi import Depends, HTTPException, Request, Response, status

from backend.app.auth.resolvers import (
    ResolvedPortalGrant,
    ResolvedStaffMembership,
    resolve_user_portal_grants,
    resolve_user_staff_memberships,
)
from backend.app.auth.service import (
    AuthenticatedSession,
    AuthenticationError,
    validate_session_token,
)
from backend.app.config import get_settings
from backend.app.db.pools import pool_manager

SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


@dataclass
class TenantContext:
    conn: psycopg.Connection
    session: AuthenticatedSession
    tenant_id: str
    staff_membership: Optional[ResolvedStaffMembership]
    portal_grants: List[ResolvedPortalGrant]

    @property
    def user_id(self) -> str:
        return self.session.user_id

    @property
    def is_staff(self) -> bool:
        return self.staff_membership is not None

    @property
    def is_client(self) -> bool:
        return len(self.portal_grants) > 0


def set_auth_cookies(
    response: Response,
    raw_session_token: str,
    csrf_token: str,
) -> None:
    """Attach HttpOnly session cookie and readable CSRF cookie to the response."""
    settings = get_settings()
    secure = settings.COOKIE_SECURE or (settings.APP_ENV in ("staging", "production"))

    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=raw_session_token,
        max_age=settings.SESSION_TTL_SECONDS,
        httponly=True,
        secure=secure,
        samesite=settings.COOKIE_SAMESITE,
        path="/",
    )
    response.set_cookie(
        key=settings.CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=settings.SESSION_TTL_SECONDS,
        httponly=False,
        secure=secure,
        samesite=settings.COOKIE_SAMESITE,
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    """Delete session and CSRF cookies from the client."""
    settings = get_settings()
    response.delete_cookie(key=settings.SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=settings.CSRF_COOKIE_NAME, path="/")


def generate_anonymous_csrf_token(secret_key: str, nonce: str) -> str:
    """Create an HMAC-signed CSRF token for pre-authentication forms."""
    sig = hmac.new(
        secret_key.encode("utf-8"),
        f"anon-csrf:{nonce}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{nonce}.{sig}"


def verify_anonymous_csrf_token(secret_key: str, token: str) -> bool:
    if not token or not token.isascii() or "." not in token:
        return False
    nonce, sig = token.split(".", 1)
    if not nonce or not sig:
        return False
    expected = generate_anonymous_csrf_token(secret_key, nonce)
    return hmac.compare_digest(token, expected)


def extract_session_token(request: Request) -> Optional[str]:
    settings = get_settings()
    cookie_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    return None


async def extract_request_csrf_token(request: Request) -> Optional[str]:
    """Extract CSRF token from X-CSRF-Token header, form body, or JSON body."""
    settings = get_settings()
    header_token = request.headers.get(settings.CSRF_HEADER_NAME)
    if header_token:
        return header_token.strip()

    content_type = (request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in content_type:
        try:
            body_bytes = await request.body()
            parsed = parse_qs(body_bytes.decode("utf-8"), keep_blank_values=True)
            vals = parsed.get("csrf_token")
            if vals and vals[0]:
                return vals[0].strip()
        except Exception:
            pass
    elif "application/json" in content_type:
        try:
            data = await request.json()
            if isinstance(data, dict) and isinstance(data.get("csrf_token"), str):
                return data["csrf_token"].strip()
        except Exception:
            pass
    return None


def get_optional_session(request: Request) -> Optional[AuthenticatedSession]:
    """Return the authenticated session if valid, or None if missing/invalid."""
    raw_token = extract_session_token(request)
    if not raw_token:
        return None
    try:
        return validate_session_token(raw_token)
    except AuthenticationError:
        return None


def require_authenticated_session(request: Request) -> AuthenticatedSession:
    """Require a valid, non-expired, unrevoked session cookie."""
    raw_token = extract_session_token(request)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "SESSION_MISSING", "message": "Authentication required"},
        )
    try:
        return validate_session_token(raw_token)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": exc.code, "message": exc.message},
        ) from exc


async def require_csrf_protected_session(
    request: Request,
    session: AuthenticatedSession = Depends(require_authenticated_session),
) -> AuthenticatedSession:
    """Enforce CSRF token verification on state-changing HTTP methods."""
    if request.method.upper() not in SAFE_HTTP_METHODS:
        supplied_csrf = await extract_request_csrf_token(request)
        if not supplied_csrf or not hmac.compare_digest(supplied_csrf, session.csrf_token):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "CSRF_VALIDATION_FAILED",
                    "message": "Missing or invalid CSRF token",
                },
            )
    return session


def require_tenant_context(
    session: AuthenticatedSession = Depends(require_csrf_protected_session),
) -> Generator[TenantContext, None, None]:
    """Establish a transaction-local user + tenant context and verify active membership/grant.

    Fails closed (403) if:
    - No tenant has been selected for the current session
    - The user's staff membership in the tenant is inactive (is_active = FALSE)
      and the user holds no unrevoked portal grants (is_revoked = FALSE) in the tenant
    """
    tenant_id = session.active_tenant_id
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "TENANT_NOT_SELECTED",
                "message": "Select an authorized tenant before accessing tenant resources",
            },
        )

    with pool_manager.tenant_transaction(
        user_id=session.user_id,
        tenant_id=tenant_id,
    ) as conn:
        memberships = resolve_user_staff_memberships(
            user_id=session.user_id,
            tenant_id=tenant_id,
            conn=conn,
        )
        grants = resolve_user_portal_grants(
            user_id=session.user_id,
            tenant_id=tenant_id,
            conn=conn,
        )
        staff_membership = memberships[0] if memberships else None

        if staff_membership is None and not grants:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "TENANT_ACCESS_DENIED",
                    "message": "User does not have an active staff membership or unrevoked portal grant in this tenant",
                },
            )

        yield TenantContext(
            conn=conn,
            session=session,
            tenant_id=tenant_id,
            staff_membership=staff_membership,
            portal_grants=grants,
        )
