"""Restricted PostgreSQL connection pools using Psycopg v3 and psycopg_pool.

Maintains two distinct thread-safe connection pools:
- app_pool: connects as brades_app_user (tenant tables & guarded commands)
- auth_pool: connects as brades_auth_user (credentials & sessions only)

Role identities, absence of superuser/bypassrls flags, and table privilege
isolation are actively validated on startup. Transaction-local context managers
bind app.current_user_id and app.current_tenant_id with is_local=true (SET LOCAL)
and guarantee that pooled connections retain no identity or tenant context
between transactions.
"""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
import threading
from typing import Dict, Generator, Optional
import psycopg
from psycopg_pool import ConnectionPool

logger = logging.getLogger("brades.db")

_active_tenant_conn: ContextVar[Optional[psycopg.Connection]] = ContextVar(
    "_active_tenant_conn", default=None
)
_thread_local_conn = threading.local()


def get_current_tenant_connection() -> Optional[psycopg.Connection]:
    """Return the active tenant_transaction connection in the current execution context, if any."""
    conn = _active_tenant_conn.get()
    if conn is not None:
        return conn
    stack = getattr(_thread_local_conn, "stack", None)
    if stack:
        return stack[-1]
    return None


def _reset_pooled_connection(conn: psycopg.Connection) -> None:
    """Ensure any returned connection has no open transaction or session context."""
    try:
        conn.rollback()
    except Exception:
        pass


class DatabasePoolManager:
    def __init__(self) -> None:
        self._app_pool: Optional[ConnectionPool] = None
        self._auth_pool: Optional[ConnectionPool] = None
        self._app_dsn: Optional[str] = None
        self._auth_dsn: Optional[str] = None

    def init_pools(
        self,
        app_dsn: str,
        auth_dsn: str,
        min_size: int = 1,
        max_size: int = 10,
    ) -> None:
        if self._app_pool is not None or self._auth_pool is not None:
            self.close_pools()
        self._app_dsn = app_dsn
        self._auth_dsn = auth_dsn

        try:
            logger.info("Initializing app connection pool with Psycopg v3 (expected: brades_app_user)")
            self._app_pool = ConnectionPool(
                conninfo=app_dsn,
                min_size=min_size,
                max_size=max_size,
                reset=_reset_pooled_connection,
                open=True,
            )

            logger.info("Initializing auth connection pool with Psycopg v3 (expected: brades_auth_user)")
            self._auth_pool = ConnectionPool(
                conninfo=auth_dsn,
                min_size=min_size,
                max_size=max_size,
                reset=_reset_pooled_connection,
                open=True,
            )

            # Validate role identities and privilege boundaries at startup
            self.validate_pool_identities()

        except Exception as exc:
            logger.error(f"Failed to initialize database connection pools: {exc}")
            # Ensure any partially opened pools are closed
            self.close_pools()
            raise

    def close_pools(self) -> None:
        if self._app_pool is not None:
            logger.info("Closing app connection pool")
            try:
                self._app_pool.close()
            except Exception as exc:
                logger.warning(f"Error closing app pool: {exc}")
            finally:
                self._app_pool = None

        if self._auth_pool is not None:
            logger.info("Closing auth connection pool")
            try:
                self._auth_pool.close()
            except Exception as exc:
                logger.warning(f"Error closing auth pool: {exc}")
            finally:
                self._auth_pool = None

    @contextmanager
    def get_app_connection(self) -> Generator[psycopg.Connection, None, None]:
        if self._app_pool is None:
            raise RuntimeError("App database pool is not initialized")
        with self._app_pool.connection() as conn:
            try:
                yield conn
            finally:
                try:
                    conn.rollback()
                except Exception:
                    pass

    @contextmanager
    def get_auth_connection(self) -> Generator[psycopg.Connection, None, None]:
        if self._auth_pool is None:
            raise RuntimeError("Auth database pool is not initialized")
        with self._auth_pool.connection() as conn:
            try:
                yield conn
            finally:
                try:
                    conn.rollback()
                except Exception:
                    pass

    @contextmanager
    def auth_transaction(self) -> Generator[psycopg.Connection, None, None]:
        """Run a transaction on the restricted auth pool (brades_auth_user)."""
        with self.get_auth_connection() as conn:
            with conn.transaction():
                yield conn

    @contextmanager
    def user_transaction(self, user_id: str) -> Generator[psycopg.Connection, None, None]:
        """Run a transaction on app_pool with transaction-local user context only.

        Used before a tenant is selected (or during tenant selection) to invoke
        narrow resolver functions for the signed-in user. Clears any tenant setting
        and resets automatically when the transaction ends.
        """
        cleaned_user = (user_id or "").strip()
        if not cleaned_user:
            raise ValueError("NO_REQUEST_CONTEXT: user_id is required for user_transaction")

        with self.get_app_connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT set_config('app.current_user_id', %s, true), "
                        "set_config('app.current_tenant_id', '', true)",
                        (cleaned_user,),
                    )
                yield conn

    @contextmanager
    def tenant_transaction(
        self,
        user_id: str,
        tenant_id: str,
    ) -> Generator[psycopg.Connection, None, None]:
        """Run a transaction on app_pool with transaction-local user and tenant context.

        Sets app.current_user_id and app.current_tenant_id with is_local=true (SET LOCAL)
        so context never persists beyond the transaction boundary.
        """
        cleaned_user = (user_id or "").strip()
        cleaned_tenant = (tenant_id or "").strip()
        if not cleaned_user or not cleaned_tenant:
            raise ValueError(
                "NO_REQUEST_CONTEXT: both user_id and tenant_id are required for tenant_transaction"
            )

        with self.get_app_connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT set_config('app.current_tenant_id', %s, true), "
                        "set_config('app.current_user_id', %s, true)",
                        (cleaned_tenant, cleaned_user),
                    )
                prev_conn = _active_tenant_conn.get()
                _active_tenant_conn.set(conn)
                stack = getattr(_thread_local_conn, "stack", None)
                if stack is None:
                    stack = []
                    _thread_local_conn.stack = stack
                stack.append(conn)
                try:
                    yield conn
                finally:
                    _active_tenant_conn.set(prev_conn)
                    curr_stack = getattr(_thread_local_conn, "stack", None)
                    if curr_stack and conn in curr_stack:
                        curr_stack.remove(conn)

    def validate_pool_identities(self) -> None:
        """Verify that connection pools connect as the intended restricted roles."""
        # 1. Validate App Pool (brades_app_user)
        with self.get_app_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT current_user, session_user, current_database(),
                           r.rolsuper, r.rolbypassrls,
                           has_schema_privilege(current_user, 'auth', 'USAGE')
                      FROM pg_roles r
                     WHERE r.rolname = current_user;
                    """
                )
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("Failed to query role metadata for app pool")
                user, s_user, dbname, is_super, bypass_rls, can_use_auth = row

                if user != "brades_app_user":
                    raise RuntimeError(
                        f"Security violation: app pool connected as '{user}', expected 'brades_app_user'"
                    )
                if is_super or bypass_rls:
                    raise RuntimeError(
                        f"Security violation: app pool role '{user}' has elevated privileges (superuser={is_super}, bypassrls={bypass_rls})"
                    )
                if can_use_auth:
                    cur.execute("SELECT has_table_privilege(current_user, 'auth.user_accounts', 'SELECT')")
                    if cur.fetchone()[0]:
                        raise RuntimeError(
                            f"Security violation: app pool role '{user}' has unauthorized SELECT on auth.user_accounts"
                        )
            conn.rollback()

        # 2. Validate Auth Pool (brades_auth_user)
        with self.get_auth_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT current_user, session_user, current_database(),
                           r.rolsuper, r.rolbypassrls,
                           has_table_privilege(current_user, 'tenants', 'SELECT')
                      FROM pg_roles r
                     WHERE r.rolname = current_user;
                    """
                )
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("Failed to query role metadata for auth pool")
                user, s_user, dbname, is_super, bypass_rls, can_read_tenants = row

                if user != "brades_auth_user":
                    raise RuntimeError(
                        f"Security violation: auth pool connected as '{user}', expected 'brades_auth_user'"
                    )
                if is_super or bypass_rls:
                    raise RuntimeError(
                        f"Security violation: auth pool role '{user}' has elevated privileges (superuser={is_super}, bypassrls={bypass_rls})"
                    )
                if can_read_tenants:
                    raise RuntimeError(
                        f"Security violation: auth pool role '{user}' has unauthorized SELECT on tenants"
                    )
            conn.rollback()

        logger.info("Connection pool identities and privilege boundaries verified successfully.")

    def check_readiness(self) -> Dict[str, str]:
        """Verify readiness by executing SELECT 1 and role checks on both pools."""
        results: Dict[str, str] = {}

        # 1. Check App Pool
        if self._app_pool is None:
            raise RuntimeError("App pool not initialized")
        with self.get_app_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1, current_user")
                val = cur.fetchone()
                if not val or val[0] != 1 or val[1] != "brades_app_user":
                    raise RuntimeError(f"App pool check failed (result: {val})")
            conn.rollback()
        results["app"] = "ok"

        # 2. Check Auth Pool
        if self._auth_pool is None:
            raise RuntimeError("Auth pool not initialized")
        with self.get_auth_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1, current_user")
                val = cur.fetchone()
                if not val or val[0] != 1 or val[1] != "brades_auth_user":
                    raise RuntimeError(f"Auth pool check failed (result: {val})")
            conn.rollback()
        results["auth"] = "ok"

        return results


pool_manager = DatabasePoolManager()


def get_app_connection():
    return pool_manager.get_app_connection()


def get_auth_connection():
    return pool_manager.get_auth_connection()
