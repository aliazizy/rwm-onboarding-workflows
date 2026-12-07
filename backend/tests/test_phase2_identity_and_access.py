"""Comprehensive Phase 2 tests: Identity, sessions, CSRF, throttling, resolvers,
tenant context isolation, case-level authorization, and UI screens.
"""
import uuid
import psycopg2
from psycopg2.extras import Json
import pytest
from fastapi.testclient import TestClient

from backend.app.auth.passwords import hash_password, verify_password
from backend.app.config import get_settings
from backend.app.db.pools import DatabasePoolManager, pool_manager
from backend.app.main import app
from backend.scripts.db import (
    bootstrap_roles,
    create_database,
    drop_database,
    get_app_dsn,
    get_auth_dsn,
    get_bootstrap_dsn,
     get_alembic_config,
    run_migrations,
    verify_baseline_schema,
)
from alembic import command


@pytest.fixture(scope="module")
def phase2_db():
    """Provision an isolated brades_verify_* database migrated to head (0002) with rich multi-tenant fixtures."""
    dbname = f"brades_verify_p2_{uuid.uuid4().hex[:10]}"
    bootstrap_roles()
    create_database(dbname)
    run_migrations(dbname, "head")

    admin_dsn = get_bootstrap_dsn(dbname)
    app_dsn = get_app_dsn(dbname)
    auth_dsn = get_auth_dsn(dbname)

    pw_hash = hash_password("CorrectHorseBatteryStaple!2026")

    tenants = {
        "alpha": "t_alpha",
        "beta": "t_beta",
        "gamma_unauth": "t_gamma",
    }

    users = {
        "op_assigned": "u_op_assigned",
        "op_other": "u_op_other",
        "mgr_all": "u_mgr_all",
        "compliance": "u_compliance",
        "auditor": "u_auditor",
        "inactive_staff": "u_inactive_staff",
        "client_a": "u_client_a",
        "client_b": "u_client_b",
        "client_view_only": "u_client_view_only",
        "client_revoked": "u_client_revoked",
        "multi_tenant_user": "u_multi_tenant",
        "suspended_user": "u_suspended",
    }

    conn = psycopg2.connect(admin_dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            # 1. Seed user accounts
            for key, uid in users.items():
                cur.execute(
                    """
                    INSERT INTO auth.user_accounts (user_id, auth_email, password_hash, is_suspended)
                    VALUES (%s, %s, %s, %s);
                    """,
                    (uid, f"{key}@brades.test", pw_hash, key == "suspended_user"),
                )

            # 2. Seed tenants
            cur.execute(
                """
                INSERT INTO public.tenants (tenant_id, legal_name, trade_name, jurisdiction_code, status)
                VALUES
                    ('t_alpha', 'Alpha Wealth Partners LLP', 'Alpha Wealth', 'GBR', 'ACTIVE'),
                    ('t_beta', 'Beta Advisory Group Ltd', 'Beta Advisory', 'GBR', 'ACTIVE'),
                    ('t_gamma', 'Gamma Private Office Ltd', 'Gamma Private', 'GBR', 'ACTIVE');
                """
            )

            # 3. Seed Alpha tenant data
            cur.execute("SELECT set_config('app.current_tenant_id', 't_alpha', false);")

            # Staff memberships in t_alpha
            alpha_staff = [
                ("m_op_assigned", users["op_assigned"], ["AdviserOperator"], "ASSIGNED_ONLY", True),
                ("m_op_other", users["op_other"], ["AdviserOperator"], "ASSIGNED_ONLY", True),
                ("m_mgr_all", users["mgr_all"], ["CaseManager"], "ALL", True),
                ("m_compliance", users["compliance"], ["ComplianceOfficer"], "ASSIGNED_ONLY", True),
                ("m_auditor", users["auditor"], ["Auditor"], "ASSIGNED_ONLY", True),
                ("m_inactive", users["inactive_staff"], ["CaseManager"], "ALL", False),
                ("m_multi_alpha", users["multi_tenant_user"], ["AdviserOperator"], "ALL", True),
            ]
            for mid, uid, roles, scope, active in alpha_staff:
                cur.execute(
                    """
                    INSERT INTO public.staff_memberships
                        (tenant_id, membership_id, user_id, staff_email, full_name, roles, team_scope, is_active)
                    VALUES ('t_alpha', %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (mid, uid, f"{mid}@alpha.test", mid, roles, scope, active),
                )

            # Workflow in t_alpha
            policy = {
                "kyc_participant_roles": ["PRIMARY_HOLDER"],
                "signature_document_categories": ["AGREEMENT"],
                "approver_roles": ["ComplianceOfficer"],
                "override_approver_roles": ["ComplianceOfficer"],
            }
            cur.execute(
                """
                INSERT INTO public.workflow_definitions
                    (tenant_id, workflow_id, name, industry_module, target_party_type, jurisdiction_code)
                VALUES ('t_alpha', 'wf_wealth', 'Wealth Onboarding', 'WEALTH', 'INDIVIDUAL', 'GBR');
                """
            )
            cur.execute(
                """
                INSERT INTO public.workflow_versions
                    (tenant_id, workflow_id, version_number, form_schema, required_checks, required_documents, approval_policy)
                VALUES ('t_alpha', 'wf_wealth', 1, %s, %s, %s, %s);
                """,
                (
                    Json({"required_fields": ["profile.full_name"]}),
                    Json(["BIOMETRIC_IDENTITY"]),
                    Json(["AGREEMENT"]),
                    Json(policy),
                ),
            )

            # Two client parties & engagements & cases in t_alpha
            # Case A: assigned to m_op_assigned, client_a has SUBMIT_ONBOARDING, client_view_only has VIEW, client_revoked has revoked grant
            # Case B: assigned to m_op_other, client_b has SUBMIT_ONBOARDING
            for suffix, op_mid, client_uid in [
                ("a", "m_op_assigned", users["client_a"]),
                ("b", "m_op_other", users["client_b"]),
            ]:
                party_id = f"party_{suffix}"
                person_id = f"person_{suffix}"
                part_id = f"part_{suffix}"
                eng_id = f"eng_{suffix}"
                case_id = f"case_{suffix}"

                cur.execute(
                    "INSERT INTO public.client_parties (tenant_id, party_id, party_type, display_name) VALUES ('t_alpha', %s, 'INDIVIDUAL', %s);",
                    (party_id, f"Client {suffix.upper()} Household"),
                )
                cur.execute(
                    "INSERT INTO public.tenant_person_profiles (tenant_id, person_id, first_name, last_name) VALUES ('t_alpha', %s, %s, 'Holder');",
                    (person_id, suffix.upper()),
                )
                cur.execute(
                    "INSERT INTO public.party_participants (tenant_id, participant_id, party_id, person_id, role_type, has_signing_authority) VALUES ('t_alpha', %s, %s, %s, 'PRIMARY_HOLDER', TRUE);",
                    (part_id, party_id, person_id),
                )
                cur.execute(
                    """
                    INSERT INTO public.service_engagements
                        (tenant_id, engagement_id, party_id, industry_module, engagement_name, assigned_adviser_id)
                    VALUES ('t_alpha', %s, %s, 'WEALTH', %s, %s);
                    """,
                    (eng_id, party_id, f"Wealth Mandate {suffix.upper()}", op_mid),
                )
                cur.execute(
                    """
                    INSERT INTO public.onboarding_cases
                        (tenant_id, case_id, party_id, engagement_id, workflow_id, workflow_version, case_state, assigned_operator_id)
                    VALUES ('t_alpha', %s, %s, %s, 'wf_wealth', 1, 'InProgress', %s);
                    """,
                    (case_id, party_id, eng_id, op_mid),
                )
                cur.execute(
                    """
                    INSERT INTO public.case_participants
                        (tenant_id, case_id, party_id, participant_id, is_required_kyc, is_required_signer)
                    VALUES ('t_alpha', %s, %s, %s, TRUE, TRUE);
                    """,
                    (case_id, party_id, part_id),
                )
                cur.execute(
                    """
                    INSERT INTO public.verification_checks
                        (tenant_id, check_id, case_id, participant_id, check_type, status)
                    VALUES ('t_alpha', %s, %s, %s, 'BIOMETRIC_IDENTITY', 'Passed');
                    """,
                    (f"chk_{suffix}", case_id, part_id),
                )
                cur.execute(
                    """
                    INSERT INTO public.onboarding_responses
                        (tenant_id, response_id, case_id, step_key, field_key, field_value, updated_by_user_id)
                    VALUES ('t_alpha', %s, %s, 'profile', 'full_name', '"Verified Client"', %s);
                    """,
                    (f"resp_{suffix}", case_id, client_uid),
                )
                doc_hash = suffix * 64
                cur.execute(
                    """
                    INSERT INTO public.case_documents
                        (tenant_id, document_id, case_id, document_family_id, doc_category, blob_storage_key,
                         file_name, file_bytes, mime_type, sha256_hash, uploaded_by_user_id)
                    VALUES ('t_alpha', %s, %s, %s, 'AGREEMENT', 'key/doc.pdf', 'agreement.pdf', 512, 'application/pdf', %s, %s);
                    """,
                    (f"doc_{suffix}", case_id, f"fam_{suffix}", doc_hash, client_uid),
                )
                cur.execute(
                    """
                    INSERT INTO public.case_signatures
                        (tenant_id, signature_id, case_id, participant_id, document_id, document_sha256,
                         signer_user_id, signer_capacity, signature_type, signature_evidence)
                    VALUES ('t_alpha', %s, %s, %s, %s, %s, %s, 'PRIMARY_HOLDER', 'ELECTRONIC', '{}');
                    """,
                    (f"sig_{suffix}", case_id, part_id, f"doc_{suffix}", doc_hash, client_uid),
                )
                cur.execute(
                    """
                    INSERT INTO public.portal_access_grants
                        (tenant_id, grant_id, user_id, party_id, engagement_id, granted_capacity, scope_permissions, is_revoked)
                    VALUES ('t_alpha', %s, %s, %s, %s, 'PRIMARY_HOLDER', ARRAY['VIEW', 'SUBMIT_ONBOARDING'], FALSE);
                    """,
                    (f"grant_{suffix}", client_uid, party_id, eng_id),
                )

            # View-only grant and revoked grant on engagement A
            cur.execute(
                """
                INSERT INTO public.portal_access_grants
                    (tenant_id, grant_id, user_id, party_id, engagement_id, granted_capacity, scope_permissions, is_revoked)
                VALUES
                    ('t_alpha', 'grant_view_only', %s, 'party_a', 'eng_a', 'ADVISER_VIEWER', ARRAY['VIEW'], FALSE),
                    ('t_alpha', 'grant_revoked', %s, 'party_a', 'eng_a', 'PRIMARY_HOLDER', ARRAY['VIEW', 'SUBMIT_ONBOARDING'], TRUE);
                """,
                (users["client_view_only"], users["client_revoked"]),
            )

            # 4. Seed Beta tenant data for multi_tenant_user (as a client in t_beta)
            cur.execute("SELECT set_config('app.current_tenant_id', 't_beta', false);")
            cur.execute(
                "INSERT INTO public.client_parties (tenant_id, party_id, party_type, display_name) VALUES ('t_beta', 'party_beta', 'INDIVIDUAL', 'Beta Client');"
            )
            cur.execute(
                "INSERT INTO public.service_engagements (tenant_id, engagement_id, party_id, industry_module, engagement_name) VALUES ('t_beta', 'eng_beta', 'party_beta', 'WEALTH', 'Beta Portfolio');"
            )
            cur.execute(
                """
                INSERT INTO public.portal_access_grants
                    (tenant_id, grant_id, user_id, party_id, engagement_id, granted_capacity, scope_permissions, is_revoked)
                VALUES ('t_beta', 'grant_multi_beta', %s, 'party_beta', 'eng_beta', 'PRIMARY_HOLDER', ARRAY['VIEW', 'SUBMIT_ONBOARDING'], FALSE);
                """,
                (users["multi_tenant_user"],),
            )
    finally:
        conn.close()

    # Point application settings & pool_manager at the verification database
    settings = get_settings()
    orig_app_dsn = settings.DATABASE_URL
    orig_auth_dsn = settings.AUTH_DATABASE_URL
    settings.DATABASE_URL = app_dsn
    settings.AUTH_DATABASE_URL = auth_dsn
    pool_manager.close_pools()
    pool_manager.init_pools(app_dsn=app_dsn, auth_dsn=auth_dsn)

    try:
        yield {
            "dbname": dbname,
            "admin_dsn": admin_dsn,
            "app_dsn": app_dsn,
            "auth_dsn": auth_dsn,
            "tenants": tenants,
            "users": users,
            "password": "CorrectHorseBatteryStaple!2026",
        }
    finally:
        pool_manager.close_pools()
        settings.DATABASE_URL = orig_app_dsn
        settings.AUTH_DATABASE_URL = orig_auth_dsn
        drop_database(dbname)


def test_step1_restricted_auth_permissions_and_migration_downgrade(phase2_db) -> None:
    """Verify Step 1: restricted role permissions on auth.sessions / auth.user_accounts and reversible 0002 migration."""
    # 1. brades_app_user must be denied access to auth.sessions and auth.login_attempts
    with pool_manager.get_app_connection() as app_conn:
        for forbidden_sql in [
            "SELECT * FROM auth.sessions",
            "SELECT * FROM auth.login_attempts",
            "SELECT * FROM auth.user_accounts",
            "DELETE FROM auth.sessions",
        ]:
            with pytest.raises( Exception) as exc_info:
                with app_conn.cursor() as cur:
                    cur.execute(forbidden_sql)
            app_conn.rollback()
            assert "permission denied" in str(exc_info.value).lower()

    # 2. brades_auth_user can read/insert sessions and update allowed columns,
    #    but CANNOT read public tenant tables or delete user_accounts/sessions or alter is_suspended
    with pool_manager.get_auth_connection() as auth_conn:
        for forbidden_sql in [
            "SELECT * FROM public.tenants",
            "SELECT * FROM public.staff_memberships",
            "SELECT * FROM public.portal_access_grants",
            "SELECT * FROM public.onboarding_cases",
            "DELETE FROM auth.user_accounts",
            "DELETE FROM auth.sessions",
            "UPDATE auth.user_accounts SET is_suspended = FALSE",
            "UPDATE auth.sessions SET token_hash = 'forged'",
        ]:
            with pytest.raises(Exception) as exc_info:
                with auth_conn.cursor() as cur:
                    cur.execute(forbidden_sql)
            auth_conn.rollback()
            assert "permission denied" in str(exc_info.value).lower()

    # 3. Verify downgrade from 0002 to 0001 removes 0002 tables, functions, and grants, and re-upgrades cleanly
    temp_db = f"brades_verify_dg_{uuid.uuid4().hex[:10]}"
    create_database(temp_db)
    try:
        run_migrations(temp_db, "0001")
        verify_baseline_schema(temp_db)
        run_migrations(temp_db, "head")

        cfg = get_alembic_config(temp_db)
        command.downgrade(cfg, "0001")

        with psycopg2.connect(get_bootstrap_dsn(temp_db)) as dg_conn:
            with dg_conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic.alembic_version;")
                assert cur.fetchone()[0] == "0001"
                cur.execute("SELECT to_regclass('auth.sessions'), to_regclass('auth.login_attempts');")
                assert cur.fetchone() == (None, None)
                cur.execute("SELECT to_regprocedure('public.resolve_user_tenants()');")
                assert cur.fetchone()[0] is None
                cur.execute("SELECT has_table_privilege('brades_auth_user', 'auth.user_accounts', 'SELECT');")
                assert cur.fetchone()[0] is False

        run_migrations(temp_db, "head")
        with psycopg2.connect(get_bootstrap_dsn(temp_db)) as ug_conn:
            with ug_conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic.alembic_version;")
                assert cur.fetchone()[0] == "0018"
                cur.execute("SELECT to_regclass('auth.sessions') IS NOT NULL;")
                assert cur.fetchone()[0] is True
    finally:
        drop_database(temp_db)



def test_step2_argon2id_hashing_signin_signout_expiry_and_revocation(phase2_db) -> None:
    """Verify Step 2: Argon2id password hashing, sign-in, sign-out, session expiry, and revocation."""
    pw = phase2_db["password"]
    hashed = hash_password(pw)
    assert hashed.startswith("$argon2id$")
    valid, needs_rehash = verify_password(hashed, pw)
    assert valid is True
    assert needs_rehash is False
    assert verify_password(hashed, "WrongPassword123!") == (False, False)
    assert verify_password(None, pw) == (False, False)

    with TestClient(app) as client:
        # Invalid password rejected
        r_bad = client.post(
            "/api/auth/login",
            json={"email": "op_assigned@brades.test", "password": "WrongPassword!"},
        )
        assert r_bad.status_code == 401

        # Suspended user rejected
        r_susp = client.post(
            "/api/auth/login",
            json={"email": "suspended_user@brades.test", "password": pw},
        )
        assert r_susp.status_code == 403
        assert r_susp.json()["detail"]["code"] == "ACCOUNT_SUSPENDED"

        # Valid login succeeds
        r_ok = client.post(
            "/api/auth/login",
            json={"email": "op_assigned@brades.test", "password": pw},
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        csrf_token = body["session"]["csrf_token"]
        session_id = body["session"]["session_id"]
        raw_cookie = client.cookies.get("brades_session")
        assert raw_cookie is not None

        # Verify raw session token is NOT stored in auth.sessions (only its SHA-256 hash)
        with pool_manager.get_auth_connection() as auth_conn:
            with auth_conn.cursor() as cur:
                cur.execute(
                    "SELECT token_hash FROM auth.sessions WHERE session_id = %s;",
                    (session_id,),
                )
                stored_token_hash = cur.fetchone()[0]
                assert stored_token_hash != raw_cookie
                assert len(stored_token_hash) == 64

        # Sign-out revokes session and prevents further requests
        r_logout = client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_token},
        )
        assert r_logout.status_code == 200

        # Replay of old session cookie after logout must fail with 401
        client.cookies.set("brades_session", raw_cookie)
        r_after = client.get("/api/auth/me")
        assert r_after.status_code == 401
        assert r_after.json()["detail"]["code"] == "SESSION_REVOKED"

        # Expired session test: sign in again, expire session in DB, verify 401
        client.cookies.clear()
        r_ok2 = client.post(
            "/api/auth/login",
            json={"email": "op_assigned@brades.test", "password": pw},
        )
        assert r_ok2.status_code == 200
        sid2 = r_ok2.json()["session"]["session_id"]

        with psycopg2.connect(phase2_db["admin_dsn"]) as admin_conn:
            with admin_conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE auth.sessions
                       SET created_at = NOW() - INTERVAL '10 hours',
                           expires_at = NOW() - INTERVAL '1 hour'
                     WHERE session_id = %s;
                    """,
                    (sid2,),
                )
            admin_conn.commit()

        r_expired = client.get("/api/auth/me")
        assert r_expired.status_code == 401
        assert r_expired.json()["detail"]["code"] == "SESSION_EXPIRED"


def test_step3_httponly_cookies_csrf_and_login_throttling(phase2_db) -> None:
    """Verify Step 3: HttpOnly session cookies, CSRF protection, and login throttling."""
    pw = phase2_db["password"]

    with TestClient(app) as client:
        r_login = client.post(
            "/api/auth/login",
            json={"email": "op_assigned@brades.test", "password": pw},
        )
        assert r_login.status_code == 200
        csrf_token = r_login.json()["session"]["csrf_token"]

        # Verify Set-Cookie header flags on brades_session
        set_cookie_headers = r_login.headers.get_list("set-cookie")
        session_cookie_header = next(h for h in set_cookie_headers if "brades_session=" in h)
        assert "httponly" in session_cookie_header.lower()
        assert "samesite=lax" in session_cookie_header.lower()
        assert "path=/" in session_cookie_header.lower()

        # State-changing request WITHOUT CSRF token must be rejected with 403
        r_no_csrf = client.post("/api/auth/select-tenant", json={"tenant_id": "t_alpha"})
        assert r_no_csrf.status_code == 403
        assert r_no_csrf.json()["detail"]["code"] == "CSRF_VALIDATION_FAILED"

        # State-changing request WITH wrong CSRF token must be rejected with 403
        r_bad_csrf = client.post(
            "/api/auth/select-tenant",
            json={"tenant_id": "t_alpha"},
            headers={"X-CSRF-Token": "forged-csrf-token"},
        )
        assert r_bad_csrf.status_code == 403
        assert r_bad_csrf.json()["detail"]["code"] == "CSRF_VALIDATION_FAILED"

        # State-changing request WITH valid CSRF token succeeds
        r_good_csrf = client.post(
            "/api/auth/select-tenant",
            json={"tenant_id": "t_alpha"},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert r_good_csrf.status_code == 200

    # Login throttling test: 5 consecutive failed logins trigger 429 Too Many Requests
    throttle_email = "throttled.target@brades.test"
    with TestClient(app) as throttle_client:
        for _ in range(5):
            r = throttle_client.post(
                "/api/auth/login",
                json={"email": throttle_email, "password": "WrongPassword!"},
            )
            assert r.status_code == 401

        r_throttled = throttle_client.post(
            "/api/auth/login",
            json={"email": throttle_email, "password": "WrongPassword!"},
        )
        assert r_throttled.status_code == 429
        assert r_throttled.json()["detail"]["code"] == "LOGIN_THROTTLED"
        assert "Retry-After" in r_throttled.headers


def test_step4_narrow_resolvers_and_missing_context_fails_closed(phase2_db) -> None:
    """Verify Step 4: narrow resolver functions require app.current_user_id and scope strictly to user."""
    users = phase2_db["users"]
    pool_manager.init_pools(app_dsn=phase2_db["app_dsn"], auth_dsn=phase2_db["auth_dsn"])

    # 1. Calling resolvers without app.current_user_id must fail closed with 42501
    with pool_manager.get_app_connection() as conn:

        for sql in [
            "SELECT * FROM public.resolve_user_staff_memberships()",
            "SELECT * FROM public.resolve_user_portal_grants()",
            "SELECT * FROM public.resolve_user_tenants()",
        ]:
            with pytest.raises(Exception) as exc_info:
                with conn.cursor() as cur:
                    cur.execute(sql)
            conn.rollback()
            assert "NO_REQUEST_CONTEXT" in str(exc_info.value)

    # 2. multi_tenant_user has staff membership in t_alpha and portal grant in t_beta, nothing in t_gamma
    with pool_manager.user_transaction(users["multi_tenant_user"]) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT tenant_id, membership_id, roles FROM public.resolve_user_staff_memberships();")
            staff_rows = cur.fetchall()
            assert len(staff_rows) == 1
            assert staff_rows[0][0] == "t_alpha"
            assert staff_rows[0][1] == "m_multi_alpha"

            cur.execute("SELECT tenant_id, grant_id, engagement_id FROM public.resolve_user_portal_grants();")
            grant_rows = cur.fetchall()
            assert len(grant_rows) == 1
            assert grant_rows[0][0] == "t_beta"
            assert grant_rows[0][2] == "eng_beta"

            cur.execute("SELECT tenant_id, has_staff_membership, portal_grant_count FROM public.resolve_user_tenants();")
            tenant_rows = cur.fetchall()
            assert [(r[0], r[1], r[2]) for r in tenant_rows] == [
                ("t_alpha", True, 0),
                ("t_beta", False, 1),
            ]

    # 3. Inactive staff and revoked portal grant users resolve to 0 rows
    for denied_key in ("inactive_staff", "client_revoked", "suspended_user"):
        with pool_manager.user_transaction(users[denied_key]) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM public.resolve_user_tenants();")
                assert cur.fetchone()[0] == 0


def test_step5_tenant_selection_and_pooled_connection_isolation(phase2_db) -> None:
    """Verify Step 5: tenant selection, transaction-local context, and zero pool leakage."""
    pw = phase2_db["password"]

    with TestClient(app) as client:
        r_login = client.post(
            "/api/auth/login",
            json={"email": "multi_tenant_user@brades.test", "password": pw},
        )
        assert r_login.status_code == 200
        csrf = r_login.json()["session"]["csrf_token"]
        tenants = [t["tenant_id"] for t in r_login.json()["tenants"]]
        assert tenants == ["t_alpha", "t_beta"]

        # Calling tenant-scoped endpoint before selecting a tenant fails with 403
        r_no_tenant = client.get("/api/tenant/context")
        assert r_no_tenant.status_code == 403
        assert r_no_tenant.json()["detail"]["code"] == "TENANT_NOT_SELECTED"

        # Attempting to select unauthorized tenant t_gamma fails with 403
        r_unauth = client.post(
            "/api/auth/select-tenant",
            json={"tenant_id": "t_gamma"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_unauth.status_code == 403
        assert r_unauth.json()["detail"]["code"] == "NOT_AUTHORIZED_FOR_TENANT"

        # Selecting authorized tenant t_alpha succeeds and binds transaction-local context
        r_alpha = client.post(
            "/api/auth/select-tenant",
            json={"tenant_id": "t_alpha"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_alpha.status_code == 200
        ctx_alpha = client.get("/api/tenant/context").json()
        assert ctx_alpha["db_context"]["current_tenant_id"] == "t_alpha"
        assert ctx_alpha["db_context"]["current_user_id"] == phase2_db["users"]["multi_tenant_user"]
        assert ctx_alpha["tenant"]["tenant_id"] == "t_alpha"

        # Switching to t_beta updates transaction-local context to t_beta
        r_beta = client.post(
            "/api/auth/select-tenant",
            json={"tenant_id": "t_beta"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_beta.status_code == 200
        ctx_beta = client.get("/api/tenant/context").json()
        assert ctx_beta["db_context"]["current_tenant_id"] == "t_beta"
        assert ctx_beta["tenant"]["tenant_id"] == "t_beta"

    # Verify pooled connection retains NO identity or tenant context between transactions
    single_pool_mgr = DatabasePoolManager()
    single_pool_mgr.init_pools(
        app_dsn=phase2_db["app_dsn"],
        auth_dsn=phase2_db["auth_dsn"],
        min_size=1,
        max_size=1,
    )
    try:
        # 1. Normal commit path on single pooled connection
        with single_pool_mgr.tenant_transaction(
            user_id=phase2_db["users"]["op_assigned"],
            tenant_id="t_alpha",
        ) as conn:
            backend_pid_1 = conn.info.backend_pid
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM public.tenants;")
                assert cur.fetchone()[0] == 1

        # 2. Failed/rolled-back transaction path on the same pooled connection
        with pytest.raises(RuntimeError, match="simulated failure"):
            with single_pool_mgr.tenant_transaction(
                user_id=phase2_db["users"]["op_assigned"],
                tenant_id="t_alpha",
            ) as conn:
                assert conn.info.backend_pid == backend_pid_1
                raise RuntimeError("simulated failure")

        # 3. Borrow the same connection raw: context settings must be None and RLS must hide all rows
        with single_pool_mgr.get_app_connection() as conn:
            assert conn.info.backend_pid == backend_pid_1
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT NULLIF(current_setting('app.current_tenant_id', true), ''), "
                    "NULLIF(current_setting('app.current_user_id', true), '');"
                )
                assert cur.fetchone() == (None, None)
                cur.execute("SELECT count(*) FROM public.tenants;")
                assert cur.fetchone()[0] == 0
                cur.execute("SELECT count(*) FROM public.onboarding_cases;")
                assert cur.fetchone()[0] == 0
    finally:
        single_pool_mgr.close_pools()


def test_step5_mid_session_deactivation_and_grant_revocation_deny_access(phase2_db) -> None:
    """Verify that deactivating a membership or revoking a portal grant immediately blocks an active session."""
    pw = phase2_db["password"]

    # 1. Staff membership deactivated mid-session
    with TestClient(app) as staff_client:
        r_login = staff_client.post(
            "/api/auth/login",
            json={"email": "op_other@brades.test", "password": pw},
        )
        csrf = r_login.json()["session"]["csrf_token"]
        assert (
            staff_client.post(
                "/api/auth/select-tenant",
                json={"tenant_id": "t_alpha"},
                headers={"X-CSRF-Token": csrf},
            ).status_code
            == 200
        )
        assert staff_client.get("/api/cases").status_code == 200

        # Deactivate m_op_other in DB
        with psycopg2.connect(phase2_db["admin_dsn"]) as admin_conn:
            with admin_conn.cursor() as cur:
                cur.execute("SELECT set_config('app.current_tenant_id', 't_alpha', false);")
                cur.execute(
                    "UPDATE public.staff_memberships SET is_active = FALSE WHERE tenant_id = 't_alpha' AND membership_id = 'm_op_other';"
                )
            admin_conn.commit()

        try:
            r_denied = staff_client.get("/api/cases")
            assert r_denied.status_code == 403
            assert r_denied.json()["detail"]["code"] == "TENANT_ACCESS_DENIED"
        finally:
            with psycopg2.connect(phase2_db["admin_dsn"]) as admin_conn:
                with admin_conn.cursor() as cur:
                    cur.execute("SELECT set_config('app.current_tenant_id', 't_alpha', false);")
                    cur.execute(
                        "UPDATE public.staff_memberships SET is_active = TRUE WHERE tenant_id = 't_alpha' AND membership_id = 'm_op_other';"
                    )
                admin_conn.commit()

    # 2. Client portal grant revoked mid-session
    with TestClient(app) as portal_client:
        r_login = portal_client.post(
            "/api/auth/login",
            json={"email": "client_b@brades.test", "password": pw},
        )
        csrf = r_login.json()["session"]["csrf_token"]
        assert (
            portal_client.post(
                "/api/auth/select-tenant",
                json={"tenant_id": "t_alpha"},
                headers={"X-CSRF-Token": csrf},
            ).status_code
            == 200
        )
        assert portal_client.get("/api/cases").status_code == 200

        with psycopg2.connect(phase2_db["admin_dsn"]) as admin_conn:
            with admin_conn.cursor() as cur:
                cur.execute("SELECT set_config('app.current_tenant_id', 't_alpha', false);")
                cur.execute(
                    "UPDATE public.portal_access_grants SET is_revoked = TRUE WHERE tenant_id = 't_alpha' AND grant_id = 'grant_b';"
                )
            admin_conn.commit()

        try:
            r_denied = portal_client.get("/api/cases")
            assert r_denied.status_code == 403
            assert r_denied.json()["detail"]["code"] == "TENANT_ACCESS_DENIED"
        finally:
            with psycopg2.connect(phase2_db["admin_dsn"]) as admin_conn:
                with admin_conn.cursor() as cur:
                    cur.execute("SELECT set_config('app.current_tenant_id', 't_alpha', false);")
                    cur.execute(
                        "UPDATE public.portal_access_grants SET is_revoked = FALSE WHERE tenant_id = 't_alpha' AND grant_id = 'grant_b';"
                    )
                admin_conn.commit()


def test_step6_case_level_authorization_roles_assignments_and_grants(phase2_db) -> None:
    """Verify Step 6: case-level and engagement-level authorization across clients and staff roles."""
    pw = phase2_db["password"]

    def login_and_select_alpha(client: TestClient, email: str) -> str:
        r = client.post("/api/auth/login", json={"email": email, "password": pw})
        assert r.status_code == 200
        csrf = r.json()["session"]["csrf_token"]
        r_sel = client.post(
            "/api/auth/select-tenant",
            json={"tenant_id": "t_alpha"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_sel.status_code == 200
        return csrf

    # 1. Client A sees ONLY eng_a and case_a, and is denied case_b and eng_b
    with TestClient(app) as client_a:
        csrf_a = login_and_select_alpha(client_a, "client_a@brades.test")
        engs = client_a.get("/api/engagements").json()["engagements"]
        assert [e["engagement_id"] for e in engs] == ["eng_a"]

        cases = client_a.get("/api/cases").json()["cases"]
        assert [c["case_id"] for c in cases] == ["case_a"]

        detail_a = client_a.get("/api/cases/case_a")
        assert detail_a.status_code == 200
        assert "SUBMIT" in detail_a.json()["allowed_actions"]
        assert "BEGIN_REVIEW" not in detail_a.json()["allowed_actions"]

        assert client_a.get("/api/cases/case_b").status_code == 403
        assert client_a.get("/api/engagements/eng_b").status_code == 403
        assert (
            client_a.post(
                "/api/cases/case_a/begin-review",
                json={"expected_revision": 1},
                headers={"X-CSRF-Token": csrf_a},
            ).status_code
            == 403
        )

    # 2. View-only client can view case_a, but CANNOT submit case_a
    with TestClient(app) as client_vo:
        csrf_vo = login_and_select_alpha(client_vo, "client_view_only@brades.test")
        detail_vo = client_vo.get("/api/cases/case_a")
        assert detail_vo.status_code == 200
        assert "VIEW" in detail_vo.json()["allowed_actions"]
        assert "SUBMIT" not in detail_vo.json()["allowed_actions"]

        r_sub_vo = client_vo.post(
            "/api/cases/case_a/submit",
            json={"expected_revision": 1},
            headers={"X-CSRF-Token": csrf_vo},
        )
        assert r_sub_vo.status_code == 403

    # 3. Assigned-only operator (op_assigned) sees ONLY case_a / eng_a, denied case_b / eng_b
    with TestClient(app) as op_assigned:
        csrf_op = login_and_select_alpha(op_assigned, "op_assigned@brades.test")
        cases_op = op_assigned.get("/api/cases").json()["cases"]
        assert [c["case_id"] for c in cases_op] == ["case_a"]
        assert op_assigned.get("/api/cases/case_a").status_code == 200
        assert op_assigned.get("/api/cases/case_b").status_code == 403
        assert (
            op_assigned.post(
                "/api/cases/case_b/submit",
                json={"expected_revision": 1},
                headers={"X-CSRF-Token": csrf_op},
            ).status_code
            == 403
        )

    # 4. Tenant-wide CaseManager (mgr_all, team_scope='ALL') and Auditor see both cases,
    #    but Auditor is strictly read-only
    with TestClient(app) as mgr_all:
        login_and_select_alpha(mgr_all, "mgr_all@brades.test")
        cases_mgr = mgr_all.get("/api/cases").json()["cases"]
        assert {c["case_id"] for c in cases_mgr} == {"case_a", "case_b"}

    with TestClient(app) as auditor:
        csrf_aud = login_and_select_alpha(auditor, "auditor@brades.test")
        cases_aud = auditor.get("/api/cases").json()["cases"]
        assert {c["case_id"] for c in cases_aud} == {"case_a", "case_b"}
        detail_aud = auditor.get("/api/cases/case_a").json()
        assert set(detail_aud["allowed_actions"]) == {"VIEW", "VIEW_AUDIT"}
        assert (
            auditor.post(
                "/api/cases/case_a/submit",
                json={"expected_revision": 1},
                headers={"X-CSRF-Token": csrf_aud},
            ).status_code
            == 403
        )

    # 5. End-to-end authorized workflow on case_a: Client A submits -> op_assigned begins review -> compliance approves
    with TestClient(app) as client_a:
        csrf_a = login_and_select_alpha(client_a, "client_a@brades.test")
        r_submit = client_a.post(
            "/api/cases/case_a/submit",
            json={"expected_revision": 1},
            headers={"X-CSRF-Token": csrf_a},
        )
        assert r_submit.status_code == 200
        assert r_submit.json()["state"] == "Submitted"

    with TestClient(app) as manager:
        manager_csrf = login_and_select_alpha(manager, "mgr_all@brades.test")
        assigned = manager.post("/api/cases/case_a/review-assignment", headers={"X-CSRF-Token": manager_csrf},
            json={"expected_revision": 2, "reviewer_id": "m_op_assigned", "compliance_id": "m_compliance"})
        assert assigned.status_code == 200, assigned.text

    with TestClient(app) as op_assigned:
        csrf_op = login_and_select_alpha(op_assigned, "op_assigned@brades.test")
        r_rev = op_assigned.post(
            "/api/cases/case_a/begin-review",
            json={"expected_revision": 3},
            headers={"X-CSRF-Token": csrf_op},
        )
        assert r_rev.status_code == 200
        review_data = r_rev.json()
        assert review_data["state"] == "UnderReview"

        # Operator cannot approve own case
        r_op_approve = op_assigned.post(
            "/api/cases/case_a/approve",
            json={
                "expected_revision": review_data["revision"],
                "expected_snapshot_hash": review_data["snapshot_hash"],
                "notes": "Self approval attempt",
            },
            headers={"X-CSRF-Token": csrf_op},
        )
        assert r_op_approve.status_code == 403

    with TestClient(app) as compliance:
        csrf_comp = login_and_select_alpha(compliance, "compliance@brades.test")
        r_app = compliance.post(
            "/api/cases/case_a/approve",
            json={
                "expected_revision": review_data["revision"],
                "expected_snapshot_hash": review_data["snapshot_hash"],
                "notes": "Compliance final sign-off",
            },
            headers={"X-CSRF-Token": csrf_comp},
        )
        assert r_app.status_code == 200
        assert r_app.json()["status"] == "APPROVED"


def test_step7_signin_and_tenant_selection_ui_screens(phase2_db) -> None:
    """Verify Step 7: Sign-in screen, Tenant-selection screen, and Workspace UI flow."""
    pw = phase2_db["password"]

    with TestClient(app) as client:
        # 1. Unauthenticated / redirects to /login
        r_root = client.get("/", follow_redirects=False)
        assert r_root.status_code == 303
        assert r_root.headers["location"] == "/login"

        # 2. GET /login renders sign-in screen
        r_login_page = client.get("/login")
        assert r_login_page.status_code == 200
        assert 'data-screen="sign-in"' in r_login_page.text
        assert 'id="sign-in-form"' in r_login_page.text

        # 3. POST /login with invalid credentials renders error on sign-in screen
        r_bad = client.post(
            "/login",
            data={"email": "multi_tenant_user@brades.test", "password": "wrong", "csrf_token": client.cookies["brades_login_csrf"]},
            follow_redirects=False,
        )
        assert r_bad.status_code == 401
        assert "Invalid email or password" in r_bad.text

        # 4. POST /login with valid credentials sets HttpOnly cookie and redirects to /select-tenant
        r_good = client.post(
            "/login",
            data={"email": "multi_tenant_user@brades.test", "password": pw, "csrf_token": client.cookies["brades_login_csrf"]},
            follow_redirects=False,
        )
        assert r_good.status_code == 303
        assert r_good.headers["location"] == "/select-tenant"

        # 5. GET /select-tenant displays authorized tenants (t_alpha and t_beta) and hides t_gamma
        r_tenants_page = client.get("/select-tenant")
        assert r_tenants_page.status_code == 200
        assert 'data-screen="tenant-selection"' in r_tenants_page.text
        assert "Alpha Wealth" in r_tenants_page.text
        assert "Beta Advisory" in r_tenants_page.text
        assert "Gamma Private" not in r_tenants_page.text

        csrf_cookie = client.cookies.get("brades_csrf")
        assert csrf_cookie is not None

        # 6. POST /select-tenant for unauthorized tenant t_gamma is denied with 403
        r_sel_bad = client.post(
            "/select-tenant",
            data={"tenant_id": "t_gamma", "csrf_token": csrf_cookie},
            follow_redirects=False,
        )
        assert r_sel_bad.status_code == 403

        # 7. POST /select-tenant for authorized tenant t_alpha redirects to /workspace
        r_sel_ok = client.post(
            "/select-tenant",
            data={"tenant_id": "t_alpha", "csrf_token": csrf_cookie},
            follow_redirects=False,
        )
        assert r_sel_ok.status_code == 303
        assert r_sel_ok.headers["location"] == "/workspace"

        # 8. GET /workspace renders active tenant workspace
        r_ws = client.get("/workspace")
        assert r_ws.status_code == 200
        assert 'data-screen="workspace"' in r_ws.text
        assert 'data-tenant-id="t_alpha"' in r_ws.text
        assert "Alpha Wealth Partners LLP" in r_ws.text

        # 9. POST /logout revokes session and redirects to /login; /workspace then redirects to /login
        r_out = client.post(
            "/logout",
            data={"csrf_token": csrf_cookie},
            follow_redirects=False,
        )
        assert r_out.status_code == 303
        assert r_out.headers["location"].startswith("/login")

        r_ws_after = client.get("/workspace", follow_redirects=False)
        assert r_ws_after.status_code == 303
        assert r_ws_after.headers["location"] == "/login"


def test_guarded_commands_enforce_scope_without_http_checks(phase2_db):
    """Call the restricted SQL interface directly, bypassing route authorization."""
    pool_manager.init_pools(app_dsn=phase2_db["app_dsn"], auth_dsn=phase2_db["auth_dsn"])
    with psycopg2.connect(phase2_db["admin_dsn"]) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.current_tenant_id', 't_alpha', true)")
            cur.execute("UPDATE public.verification_checks SET status = 'NeedsReview' WHERE tenant_id = 't_alpha' AND check_id = 'chk_b'")
            cur.execute("""
                INSERT INTO public.compliance_overrides
                    (tenant_id, override_id, check_id, case_id, override_category,
                     alternative_evidence_document_id, justification_rationale, requester_membership_id)
                VALUES ('t_alpha', 'ovr_scope_test', 'chk_b', 'case_b', 'MANUAL',
                        'doc_b', 'scope regression', 'm_op_other');
            """)
    commands = [
        ("u_op_assigned", "SELECT public.cmd_submit_case('case_b', 1)"),
        ("u_op_assigned", "SELECT public.cmd_begin_review('case_b', 1)"),
        ("u_op_assigned", "SELECT public.cmd_request_override('chk_b', 'MANUAL', 'reason', 'doc_b')"),
        ("u_op_assigned", "SELECT public.cmd_decide_override('ovr_scope_test', 'Rejected', 'notes')"),
        ("u_client_view_only", "SELECT public.cmd_submit_case('case_a', 1)"),
        ("u_client_revoked", "SELECT public.cmd_submit_case('case_a', 1)"),
        ("u_client_a", "SELECT public.cmd_submit_case('case_b', 1)"),
    ]
    for user_id, sql in commands:
        with pytest.raises(Exception) as exc:
            with pool_manager.tenant_transaction(user_id, "t_alpha") as conn:
                conn.execute(sql)
        assert exc.value.sqlstate == "42501", (sql, str(exc.value))
        assert "NOT_AUTHORIZED" in str(exc.value)

    # The command must also deny a suspended compliance user, even though
    # the old command's role and workflow checks alone would permit them.
    with psycopg2.connect(phase2_db["admin_dsn"]) as conn:
        conn.cursor().execute("UPDATE auth.user_accounts SET is_suspended = TRUE WHERE user_id = 'u_compliance'")
    try:
        for sql in [
            "SELECT public.cmd_approve_case('case_b', 1, 'hash', 'notes')",
            "SELECT public.cmd_decide_override('ovr_scope_test', 'Rejected', 'notes')",
        ]:
            with pytest.raises(Exception) as exc:
                with pool_manager.tenant_transaction("u_compliance", "t_alpha") as conn:
                    conn.execute(sql)
            assert exc.value.sqlstate == "42501"
            assert "suspended" in str(exc.value)
    finally:
        with psycopg2.connect(phase2_db["admin_dsn"]) as conn:
            conn.cursor().execute("UPDATE auth.user_accounts SET is_suspended = FALSE WHERE user_id = 'u_compliance'")


@pytest.mark.parametrize("shared_email", [True, False])
def test_concurrent_login_throttle(phase2_db, monkeypatch, shared_email):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    from backend.app.auth import service

    # Force enough overlap to expose check-then-record races, without spending
    # Argon2 resources on dozens of deliberately invalid credentials.
    def slow_verify(*args):
        time.sleep(0.03)
        return False, False

    monkeypatch.setattr(service, "verify_password", slow_verify)
    attempts = 20
    start = threading.Barrier(attempts)
    run_id = uuid.uuid4().hex
    settings = get_settings()
    limit = settings.LOGIN_THROTTLE_MAX_FAILURES if shared_email else max(settings.LOGIN_THROTTLE_MAX_FAILURES * 3, 15)

    def attempt(index):
        start.wait(timeout=5)
        email = f"race_{run_id}_{0 if shared_email else index}@brades.test"
        ip = f"race-{run_id}-{index}" if shared_email else f"race-{run_id}"
        try:
            service.sign_in(email, "wrong-password", ip_address=ip)
        except service.LoginThrottledError:
            return "throttled"
        except service.AuthenticationError:
            return "invalid"
        raise AssertionError("Invalid credentials authenticated")

    # Previous tests use TestClient lifespan and may have closed the shared pools.
    pool_manager.init_pools(app_dsn=phase2_db["app_dsn"], auth_dsn=phase2_db["auth_dsn"])
    with ThreadPoolExecutor(max_workers=attempts) as executor:
        outcomes = list(executor.map(attempt, range(attempts)))
    assert outcomes.count("invalid") == limit
    assert outcomes.count("throttled") == attempts - limit
    with pool_manager.auth_transaction() as conn:
        count = conn.execute(
            "SELECT count(*) FROM auth.login_attempts WHERE email_normalized LIKE %s AND NOT succeeded",
            (f"race_{run_id}_%",),
        ).fetchone()[0]
    assert count == limit
