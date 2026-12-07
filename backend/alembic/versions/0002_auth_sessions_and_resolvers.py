"""Phase 2 migration (0002): auth.sessions, restricted auth grants, narrow resolvers, and case authorization.

Applies database/02_auth_sessions_and_resolvers.sql transactionally.
"""
import hashlib
from pathlib import Path
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

EXPECTED_0002_SHA256 = (
    "535e4a5fcccc141efe1ee065dc27c665ca237c6ffd199bfecb41a10dc581bc41"
)

DOWNGRADE_SQL = """
-- Revoke grants added in 0002
REVOKE ALL ON TABLE auth.user_accounts FROM brades_auth_user;
REVOKE USAGE ON SCHEMA auth FROM brades_auth_user;

REVOKE EXECUTE ON FUNCTION
    public.resolve_user_staff_memberships(VARCHAR),
    public.resolve_user_portal_grants(VARCHAR),
    public.resolve_user_tenants(),
    public.app_authorize_case_access(VARCHAR, VARCHAR),
    public.app_authorize_engagement_access(VARCHAR, VARCHAR),
    public.app_list_authorized_cases(),
    public.app_list_authorized_engagements()
FROM brades_app_user;

-- Drop public resolver and authorization functions
DROP FUNCTION IF EXISTS public.app_list_authorized_engagements();
DROP FUNCTION IF EXISTS public.app_list_authorized_cases();
DROP FUNCTION IF EXISTS public.app_authorize_engagement_access(VARCHAR, VARCHAR);
DROP FUNCTION IF EXISTS public.app_authorize_case_access(VARCHAR, VARCHAR);
DROP FUNCTION IF EXISTS public.resolve_user_tenants();
DROP FUNCTION IF EXISTS public.resolve_user_portal_grants(VARCHAR);
DROP FUNCTION IF EXISTS public.resolve_user_staff_memberships(VARCHAR);

-- Revoke command owner usage on auth schema and drop auth helpers
REVOKE EXECUTE ON FUNCTION
    auth.is_context_user_active(),
    auth.resolve_active_staff_memberships(VARCHAR),
    auth.resolve_active_portal_grants(VARCHAR)
FROM brades_command_owner;
REVOKE USAGE ON SCHEMA auth FROM brades_command_owner;

REVOKE EXECUTE ON FUNCTION public.app_ctx_user(), public.app_ctx_tenant() FROM brades_schema_owner;
REVOKE USAGE ON SCHEMA public FROM brades_schema_owner;

DROP FUNCTION IF EXISTS auth.resolve_active_portal_grants(VARCHAR);
DROP FUNCTION IF EXISTS auth.resolve_active_staff_memberships(VARCHAR);
DROP FUNCTION IF EXISTS auth.is_context_user_active();

-- Drop narrow resolver RLS policies
DROP POLICY IF EXISTS resolver_party_lookup ON public.client_parties;
DROP POLICY IF EXISTS resolver_engagement_lookup ON public.service_engagements;
DROP POLICY IF EXISTS resolver_portal_grant_lookup ON public.portal_access_grants;
DROP POLICY IF EXISTS resolver_staff_lookup ON public.staff_memberships;
DROP POLICY IF EXISTS resolver_tenant_lookup ON public.tenants;

-- Drop auth tables added in 0002
DROP TABLE IF EXISTS auth.login_attempts;
DROP TABLE IF EXISTS auth.sessions;
"""


def upgrade() -> None:
    sql_path = Path(__file__).parent / "0002_auth_sessions_and_resolvers.sql"
    if not sql_path.exists():
        sql_path = Path(__file__).parents[3] / "database" / "02_auth_sessions_and_resolvers.sql"

    if not sql_path.exists():
        raise FileNotFoundError(f"Migration SQL file not found at {sql_path}")

    sql_content = sql_path.read_text(encoding="utf-8")
    actual_hash = hashlib.sha256(sql_content.encode("utf-8")).hexdigest()

    if actual_hash != EXPECTED_0002_SHA256:
        raise ValueError(
            f"Migration 0002 SQL hash mismatch! Expected {EXPECTED_0002_SHA256}, got {actual_hash}."
        )

    bind = op.get_bind()
    raw_conn = bind.connection.dbapi_connection
    with raw_conn.cursor() as cur:
        cur.execute(sql_content)


def downgrade() -> None:
    bind = op.get_bind()
    raw_conn = bind.connection.dbapi_connection
    with raw_conn.cursor() as cur:
        cur.execute(DOWNGRADE_SQL)
