"""Authentication, session lifecycle, and login throttling service.

Executes exclusively against auth_pool (brades_auth_user), which has restricted
permissions on auth.user_accounts, auth.sessions, and auth.login_attempts and
zero access to public tenant tables.
"""
from dataclasses import dataclass
from datetime import datetime
import hashlib
import secrets
import uuid
from typing import Any, Optional
import psycopg

from backend.app.auth.passwords import hash_password, verify_password
from backend.app.config import get_settings
from backend.app.db.pools import pool_manager


class AuthenticationError(Exception):
    """Raised when credentials or session state are invalid."""

    def __init__(self, message: str = "Invalid email or password", code: str = "INVALID_CREDENTIALS") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class LoginThrottledError(Exception):
    """Raised when too many failed sign-in attempts occur within the throttle window."""

    def __init__(self, retry_after_seconds: int = 300) -> None:
        super().__init__("Too many failed sign-in attempts. Please wait before trying again.")
        self.retry_after_seconds = retry_after_seconds
        self.code = "LOGIN_THROTTLED"


@dataclass(frozen=True)
class AuthenticatedSession:
    session_id: str
    user_id: str
    auth_email: str
    csrf_token: str
    active_tenant_id: Optional[str]
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class SignInResult:
    session: AuthenticatedSession
    raw_session_token: str


@dataclass(frozen=True)
class SessionInfo:
    session_id: str
    user_id: str
    raw_token: str
    csrf_token: str
    active_tenant_id: Optional[str]
    expires_at: datetime


def hash_session_token(raw_token: str) -> str:
    """Compute the SHA-256 hex digest of a raw session token."""
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _check_login_throttle(cur, email_norm: str, ip_address: str, window_seconds: int, max_failures: int) -> None:
    """Enforce login rate limiting using auth.login_attempts."""
    # Count failed attempts for this email within the window since the last successful login
    cur.execute(
        """
        SELECT count(*)
          FROM auth.login_attempts a
         WHERE a.email_normalized = %s
           AND a.succeeded = FALSE
           AND a.attempted_at >= clock_timestamp() - (%s * INTERVAL '1 second')
           AND a.attempted_at > COALESCE(
               (SELECT max(s.attempted_at)
                  FROM auth.login_attempts s
                 WHERE s.email_normalized = %s
                   AND s.succeeded = TRUE),
               '1970-01-01T00:00:00Z'::timestamptz
           );
        """,
        (email_norm, window_seconds, email_norm),
    )
    email_failures = cur.fetchone()[0]
    if email_failures >= max_failures:
        raise LoginThrottledError(retry_after_seconds=window_seconds)

    # Also protect against single-IP credential stuffing across many emails (3x threshold)
    if ip_address:
        cur.execute(
            """
            SELECT count(*)
              FROM auth.login_attempts a
             WHERE a.ip_address = %s
               AND a.succeeded = FALSE
               AND a.attempted_at >= clock_timestamp() - (%s * INTERVAL '1 second');
            """,
            (ip_address, window_seconds),
        )
        ip_failures = cur.fetchone()[0]
        if ip_failures >= max(max_failures * 3, 15):
            raise LoginThrottledError(retry_after_seconds=window_seconds)


def _record_login_attempt(cur, email_norm: str, ip_address: str, succeeded: bool) -> None:
    cur.execute(
        """
        INSERT INTO auth.login_attempts (email_normalized, ip_address, succeeded, attempted_at)
        VALUES (%s, %s, %s, clock_timestamp());
        """,
        (email_norm, ip_address or "", succeeded),
    )


def sign_in(
    email: str,
    password: str,
    ip_address: str = "",
    user_agent: str = "",
    ttl_seconds: Optional[int] = None,
) -> SignInResult:
    """Authenticate user credentials with Argon2id and create a new session."""
    settings = get_settings()
    email_norm = normalize_email(email)
    ip_clean = (ip_address or "").strip()[:64]
    ua_clean = (user_agent or "").strip()[:512]
    session_ttl = ttl_seconds if ttl_seconds is not None else settings.SESSION_TTL_SECONDS

    # Serialize both account attempts and cross-account attempts from one IP.
    # Transaction locks work across processes and release on commit/rollback.
    lock_names = [f"login-email:{email_norm}"]
    if ip_clean:
        lock_names.append(f"login-ip:{ip_clean}")
    lock_ids = sorted({
        int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)
        for name in lock_names
    })
    rejection = None
    with pool_manager.auth_transaction() as conn:
        with conn.cursor() as cur:
            for lock_id in lock_ids:
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))
            _check_login_throttle(
                cur, email_norm, ip_clean,
                settings.LOGIN_THROTTLE_WINDOW_SECONDS,
                settings.LOGIN_THROTTLE_MAX_FAILURES,
            )
            cur.execute(
                """
                SELECT user_id, auth_email, password_hash, is_suspended
                  FROM auth.user_accounts WHERE lower(auth_email) = %s;
                """,
                (email_norm,),
            )
            user_row = cur.fetchone()
            stored_hash = user_row[2] if user_row else None
            is_valid, needs_rehash = verify_password(stored_hash, password or "")
            if not user_row or not is_valid or not email_norm or not password:
                rejection = AuthenticationError()
            elif user_row[3]:
                rejection = AuthenticationError("Account is suspended", code="ACCOUNT_SUSPENDED")

            _record_login_attempt(cur, email_norm, ip_clean, succeeded=rejection is None)
            if rejection is None:
                user_id, auth_email, _, _ = user_row
                if needs_rehash:
                    cur.execute(
                        "UPDATE auth.user_accounts SET password_hash = %s WHERE user_id = %s",
                        (hash_password(password), user_id),
                    )
                raw_token = secrets.token_urlsafe(32)
                csrf_token = secrets.token_urlsafe(32)
                session_id = f"ses_{uuid.uuid4().hex}"
                cur.execute(
                    """
                    INSERT INTO auth.sessions (
                        session_id, user_id, token_hash, csrf_token,
                        active_tenant_id, ip_address, user_agent,
                        created_at, last_seen_at, expires_at
                    ) VALUES (%s, %s, %s, %s, NULL, %s, %s,
                              clock_timestamp(), clock_timestamp(),
                              clock_timestamp() + (%s * INTERVAL '1 second'))
                    RETURNING created_at, last_seen_at, expires_at;
                    """,
                    (session_id, user_id, hash_session_token(raw_token), csrf_token,
                     ip_clean or None, ua_clean or None, session_ttl),
                )
                created_at, last_seen_at, expires_at = cur.fetchone()

    # Failure records must commit before rejecting the credentials.
    if rejection is not None:
        raise rejection
    return SignInResult(
        session=AuthenticatedSession(
            session_id=session_id, user_id=user_id, auth_email=auth_email,
            csrf_token=csrf_token, active_tenant_id=None, created_at=created_at,
            last_seen_at=last_seen_at, expires_at=expires_at,
        ),
        raw_session_token=raw_token,
    )


def create_session(
    conn: psycopg.Connection,
    user_id: str,
    active_tenant_id: Optional[str] = None,
    ip_address: str = "",
    user_agent: str = "",
    session_ttl: Optional[int] = None,
) -> SessionInfo:
    """Directly create a new authenticated session for a user in auth.sessions."""
    ttl = session_ttl or get_settings().SESSION_TTL_SECONDS
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    session_id = f"ses_{uuid.uuid4().hex}"
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO auth.sessions (
                session_id, user_id, token_hash, csrf_token,
                active_tenant_id, ip_address, user_agent,
                created_at, last_seen_at, expires_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s,
                      clock_timestamp(), clock_timestamp(),
                      clock_timestamp() + (%s * INTERVAL '1 second'))
            RETURNING expires_at;
            """,
            (
                session_id, user_id, hash_session_token(raw_token), csrf_token,
                active_tenant_id, ip_address or None, user_agent or None, ttl,
            ),
        )
        expires_at = cur.fetchone()[0]
    return SessionInfo(
        session_id=session_id,
        user_id=user_id,
        raw_token=raw_token,
        csrf_token=csrf_token,
        active_tenant_id=active_tenant_id,
        expires_at=expires_at,
    )


def authenticate_or_register_invitee(
    email: str,
    password: str,
    ip_address: str = "",
) -> str:
    """Authenticate an existing invited account (with shared login throttling) or register a new one."""
    settings = get_settings()
    email_norm = normalize_email(email)
    ip_clean = (ip_address or "").strip()[:64]

    lock_names = [f"login-email:{email_norm}"]
    if ip_clean:
        lock_names.append(f"login-ip:{ip_clean}")
    lock_ids = sorted({
        int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)
        for name in lock_names
    })

    rejection: Optional[AuthenticationError] = None
    user_id: str = ""

    with pool_manager.auth_transaction() as conn:
        with conn.cursor() as cur:
            for lock_id in lock_ids:
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))

            cur.execute(
                """
                SELECT user_id, auth_email, password_hash, is_suspended
                  FROM auth.user_accounts WHERE lower(auth_email) = %s;
                """,
                (email_norm,),
            )
            existing_user = cur.fetchone()
            if existing_user:
                _check_login_throttle(
                    cur,
                    email_norm,
                    ip_clean,
                    settings.LOGIN_THROTTLE_WINDOW_SECONDS,
                    settings.LOGIN_THROTTLE_MAX_FAILURES,
                )
                uid, _, stored_hash, is_suspended = existing_user
                is_valid, needs_rehash = verify_password(stored_hash, password or "")
                if not is_valid or not password:
                    rejection = AuthenticationError(
                        "Incorrect password for existing account",
                        code="INVALID_CREDENTIALS",
                    )
                elif is_suspended:
                    rejection = AuthenticationError(
                        "Account is suspended",
                        code="ACCOUNT_SUSPENDED",
                    )

                _record_login_attempt(cur, email_norm, ip_clean, succeeded=rejection is None)
                if rejection is None:
                    user_id = uid
                    if needs_rehash:
                        cur.execute(
                            "UPDATE auth.user_accounts SET password_hash = %s WHERE user_id = %s",
                            (hash_password(password), user_id),
                        )
            else:
                user_id = f"usr_{uuid.uuid4().hex[:16]}"
                pwd_hash = hash_password(password)
                cur.execute(
                    """
                    INSERT INTO auth.user_accounts (
                        user_id, auth_email, password_hash
                    ) VALUES (%s, %s, %s);
                    """,
                    (user_id, email_norm, pwd_hash),
                )

    if rejection is not None:
        raise rejection
    return user_id


def validate_session_token(raw_token: str) -> AuthenticatedSession:
    """Validate a raw session token against auth.sessions and auth.user_accounts.

    Rejects missing, expired, or revoked sessions, as well as suspended user accounts.
    """
    if not raw_token or not raw_token.strip():
        raise AuthenticationError("Missing session token", code="SESSION_MISSING")

    token_hash = hash_session_token(raw_token.strip())

    with pool_manager.auth_transaction() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.session_id, s.user_id, u.auth_email, s.csrf_token,
                       s.active_tenant_id, s.created_at, s.last_seen_at,
                       s.expires_at, s.revoked_at, s.revoked_reason,
                       u.is_suspended,
                       (s.expires_at <= NOW()) AS is_expired
                  FROM auth.sessions s
                  JOIN auth.user_accounts u ON u.user_id = s.user_id
                 WHERE s.token_hash = %s;
                """,
                (token_hash,),
            )
            row = cur.fetchone()
            if row is None:
                raise AuthenticationError("Invalid session", code="SESSION_INVALID")

            (
                session_id,
                user_id,
                auth_email,
                csrf_token,
                active_tenant_id,
                created_at,
                last_seen_at,
                expires_at,
                revoked_at,
                revoked_reason,
                is_suspended,
                is_expired,
            ) = row

            if revoked_at is not None:
                raise AuthenticationError("Session has been revoked", code="SESSION_REVOKED")

            rejection = None
            if is_expired or is_suspended:
                reason = "EXPIRED" if is_expired else "USER_SUSPENDED"
                cur.execute(
                    """
                    UPDATE auth.sessions
                       SET revoked_at = NOW(), revoked_reason = %s, active_tenant_id = NULL
                     WHERE session_id = %s AND revoked_at IS NULL;
                    """,
                    (reason, session_id),
                )
                rejection = (
                    AuthenticationError("Session has expired", code="SESSION_EXPIRED")
                    if is_expired else
                    AuthenticationError("User account is suspended", code="ACCOUNT_SUSPENDED")
                )
            else:
                cur.execute(
                    """
                    UPDATE auth.sessions
                       SET last_seen_at = NOW()
                     WHERE session_id = %s
                    RETURNING last_seen_at;
                    """,
                    (session_id,),
                )
                updated_last_seen = cur.fetchone()[0]

    # Raise only after the transaction commits the durable revocation.
    if rejection is not None:
        raise rejection

    return AuthenticatedSession(
        session_id=session_id,
        user_id=user_id,
        auth_email=auth_email,
        csrf_token=csrf_token,
        active_tenant_id=active_tenant_id,
        created_at=created_at,
        last_seen_at=updated_last_seen,
        expires_at=expires_at,
    )


def revoke_session(raw_token: Optional[str] = None, session_id: Optional[str] = None, reason: str = "LOGOUT") -> bool:
    """Revoke a session by raw token or session_id."""
    if not raw_token and not session_id:
        return False

    with pool_manager.auth_transaction() as conn:
        with conn.cursor() as cur:
            if session_id:
                cur.execute(
                    """
                    UPDATE auth.sessions
                       SET revoked_at = COALESCE(revoked_at, NOW()),
                           revoked_reason = COALESCE(revoked_reason, %s),
                           active_tenant_id = NULL
                     WHERE session_id = %s;
                    """,
                    (reason, session_id),
                )
            else:
                token_hash = hash_session_token(raw_token or "")
                cur.execute(
                    """
                    UPDATE auth.sessions
                       SET revoked_at = COALESCE(revoked_at, NOW()),
                           revoked_reason = COALESCE(revoked_reason, %s),
                           active_tenant_id = NULL
                     WHERE token_hash = %s;
                    """,
                    (reason, token_hash),
                )
            return cur.rowcount > 0


def revoke_all_user_sessions(user_id: str, reason: str = "USER_REVOKED") -> int:
    """Revoke all active sessions for a given user."""
    with pool_manager.auth_transaction() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE auth.sessions
                   SET revoked_at = NOW(),
                       revoked_reason = %s,
                       active_tenant_id = NULL
                 WHERE user_id = %s
                   AND revoked_at IS NULL;
                """,
                (reason, user_id),
            )
            return cur.rowcount


def set_session_active_tenant(session_id: str, tenant_id: Optional[str]) -> None:
    """Persist the selected tenant on an active session."""
    with pool_manager.auth_transaction() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE auth.sessions
                   SET active_tenant_id = %s,
                       last_seen_at = NOW()
                 WHERE session_id = %s
                   AND revoked_at IS NULL
                   AND expires_at > NOW();
                """,
                (tenant_id, session_id),
            )
            if cur.rowcount != 1:
                raise AuthenticationError("Session is no longer active", code="SESSION_INACTIVE")
