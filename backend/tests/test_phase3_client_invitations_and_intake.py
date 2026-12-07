"""Comprehensive test suite for Phase 3:
1. Client party, engagement, and intake-only cases
2. Expiring invitations and private local outbox
3. Client registration, authentication, and acceptance
4. Configurable wealth intake form
5. Incomplete draft save with validation and revision protection
6. Sign-out/resume and authorized operator assistance
7. Concurrent acceptance, duplicate-safe issuance, revoked access, cross-client isolation, and stale saves.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
import threading
from typing import Any, Dict
import uuid

import psycopg
import pytest
from starlette.testclient import TestClient

from backend.app.auth.authorization import CaseAuthorizationError
from backend.app.auth.passwords import hash_password
from backend.app.auth.service import create_session
from backend.app.cases.service import create_onboarding_case
from backend.app.config import get_settings
from backend.app.db.pools import get_app_connection, get_auth_connection, pool_manager
from backend.app.intake.service import (
    ensure_wealth_workflow_published,
    get_case_intake,
    save_intake_draft,
    validate_intake_responses,
)
from backend.app.invitations.service import (
    accept_invitation,
    issue_client_invitation,
    list_case_invitations,
    resolve_invitation_token,
    revoke_invitation,
)
from backend.app.main import app
from backend.app.outbox.service import local_outbox


from backend.scripts.db import (
    bootstrap_roles, create_database, drop_database, get_bootstrap_dsn,
    get_app_dsn, get_auth_dsn, run_migrations,
)

_phase3_dbname = f"brades_verify_p3_{uuid.uuid4().hex[:12]}"


@pytest.fixture(scope="module", autouse=True)
def setup_test_pools():
    settings = get_settings()
    original_dsns = settings.DATABASE_URL, settings.AUTH_DATABASE_URL
    bootstrap_roles()
    create_database(_phase3_dbname)
    try:
        run_migrations(_phase3_dbname, "head")
        settings.DATABASE_URL = get_app_dsn(_phase3_dbname)
        settings.AUTH_DATABASE_URL = get_auth_dsn(_phase3_dbname)
        pool_manager.init_pools(app_dsn=settings.DATABASE_URL, auth_dsn=settings.AUTH_DATABASE_URL)
        yield
    finally:
        pool_manager.close_pools()
        settings.DATABASE_URL, settings.AUTH_DATABASE_URL = original_dsns
        drop_database(_phase3_dbname)


def _create_unique_tenant(prefix: str = "t_p3") -> str:
    tid = f"{prefix}_{secrets.token_hex(6)}"
    admin_dsn = get_bootstrap_dsn(_phase3_dbname)
    with psycopg.connect(admin_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.tenants (tenant_id, legal_name, trade_name, jurisdiction_code, status, branding_config)
                VALUES (%s, %s, %s, 'GBR', 'ACTIVE', '{"logo_url": "https://example.com/logo.png"}'::jsonb);
                """,
                (tid, f"Legal {tid}", f"Trade {tid}"),
            )
        conn.commit()
    return tid


def _create_user(email: str, password: str = "Password123!") -> str:
    clean_email = email.strip().lower()
    with get_auth_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id FROM auth.user_accounts WHERE lower(auth_email) = lower(%s);",
                (clean_email,),
            )
            row = cur.fetchone()
            if row:
                return row[0]
            uid = f"usr_{secrets.token_hex(6)}"
            cur.execute(
                "INSERT INTO auth.user_accounts (user_id, auth_email, password_hash) VALUES (%s, %s, %s);",
                (uid, clean_email, hash_password(password)),
            )
        conn.commit()
    return uid


def _create_staff_member(tenant_id: str, user_id: str, email: str, roles: list[str]) -> str:
    mid = f"mem_{secrets.token_hex(6)}"
    admin_dsn = get_bootstrap_dsn(_phase3_dbname)
    with psycopg.connect(admin_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.staff_memberships (tenant_id, membership_id, user_id, staff_email, full_name, roles, team_scope, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, 'ALL', TRUE);
                """,
                (tenant_id, mid, user_id, email, f"Staff {email}", roles),
            )
        conn.commit()
    return mid


def _create_session_for_user(user_id: str, active_tenant_id: str):
    with get_auth_connection() as conn:
        session_info = create_session(conn, user_id=user_id, active_tenant_id=active_tenant_id)
        conn.commit()
    return session_info


# ============================================================================
# 1. INTAKE-ONLY CASES & APPROVAL REJECTION
# ============================================================================

def test_intake_only_case_creation_and_approval_rejection():
    """Verify that intake-only cases can be created, but cmd_approve_case strictly rejects engagement activation."""
    tid = _create_unique_tenant("t_intake_only")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["CaseWorker", "TenantAdmin"])

    approver_user = _create_user(f"approver_{tid}@example.com")
    _create_staff_member(tid, approver_user, f"approver_{tid}@example.com", ["ComplianceOfficer"])

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        # Create normal intake-only case
        case_data = create_onboarding_case(
            conn=conn,
            party_name="Intake Only Client",
            first_name="Jane",
            last_name="Doe",
            email="jane.doe@example.com",
            is_intake_only=True,
            assigned_operator_id=mid,
        )
        case_id = case_data["case_id"]
        assert case_data["is_intake_only"] is True

    # Advance case to UnderReview for approval test using admin connection
    admin_dsn = get_bootstrap_dsn(_phase3_dbname)
    with psycopg.connect(admin_dsn) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute("SELECT public.compute_case_snapshot(%s, %s);", (tid, case_id))
            real_hash = cur.fetchone()[0]
            cur.execute(
                "UPDATE public.onboarding_cases SET case_state = 'UnderReview', snapshot_hash = %s, compliance_assignee_id = (SELECT membership_id FROM staff_memberships WHERE tenant_id=%s AND user_id=%s) WHERE case_id = %s;",
                (real_hash, tid, approver_user, case_id),
            )
        admin_conn.commit()

    # Attempt to approve intake-only case with ComplianceOfficer -> MUST raise INTAKE_ONLY_CASE
    with pool_manager.tenant_transaction(user_id=approver_user, tenant_id=tid) as app_conn:
        with pytest.raises(psycopg.Error) as exc_info:
            with app_conn.cursor() as cur:
                cur.execute(
                    "SELECT public.cmd_approve_case(%s, 1, %s, 'Approved notes');",
                    (case_id, real_hash),
                )
        assert "INTAKE_ONLY_CASE" in str(exc_info.value)

    # Verify engagement status remains PENDING_ONBOARDING
    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM public.service_engagements WHERE engagement_id = %s;", (case_data["engagement_id"],))
            assert cur.fetchone()[0] == "PENDING_ONBOARDING"


# ============================================================================
# 2. EXPIRING INVITATIONS & PRIVATE LOCAL OUTBOX
# ============================================================================

def test_invitation_issuance_duplicate_safe_and_outbox():
    """Verify expiring invitation issuance to local outbox, idempotent retry, and explicit re-issuance."""
    local_outbox.clear()
    tid = _create_unique_tenant("t_inv_issuance")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])

    recipient_email = "client.wealth@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case_data = create_onboarding_case(
            conn=conn,
            party_name="Wealth Client One",
            first_name="Alice",
            last_name="Smith",
            email=recipient_email,
            assigned_operator_id=mid,
        )
        case_id = case_data["case_id"]

        # Issue first invitation
        inv1 = issue_client_invitation(conn, case_id=case_id, recipient_email=recipient_email, expires_in_days=3)
        assert inv1["recipient_email"] == recipient_email
        assert inv1["raw_token"] is not None
        assert inv1["reissued"] is False

        # Check outbox has 1 message
        messages = local_outbox.list_messages(tenant_id=tid, recipient_email=recipient_email, conn=conn)
        assert len(messages) == 1
        assert inv1["raw_token"] in messages[0]["body_text"]
        assert "invited" in messages[0]["subject"].lower()

        # Idempotent retry (default reissue=False): returns original invitation without revoking or adding message
        inv_retry = issue_client_invitation(conn, case_id=case_id, recipient_email=f"  {recipient_email.upper()} ", expires_in_days=7)
        assert inv_retry["invitation_id"] == inv1["invitation_id"]
        assert inv_retry["raw_token"] == inv1["raw_token"]
        assert inv_retry["outbox_id"] == inv1["outbox_id"]
        assert inv_retry["reissued"] is False
        assert len(local_outbox.list_messages(tenant_id=tid, recipient_email=recipient_email, conn=conn)) == 1
        assert len(list_case_invitations(conn, case_id=case_id)) == 1

        # Explicit reissue (reissue=True): revokes first invitation and issues a new link + outbox message
        inv2 = issue_client_invitation(
            conn,
            case_id=case_id,
            recipient_email=recipient_email,
            expires_in_days=7,
            reissue=True,
        )
        assert inv2["invitation_id"] != inv1["invitation_id"]
        assert inv2["raw_token"] != inv1["raw_token"]
        assert inv2["reissued"] is True

        # Verify first invitation status was changed to 'Revoked' in database
        inv_list = list_case_invitations(conn, case_id=case_id)
        assert len(inv_list) == 2
        statuses = {item["invitation_id"]: item["status"] for item in inv_list}
        assert statuses[inv1["invitation_id"]] == "Revoked"
        assert statuses[inv2["invitation_id"]] == "Issued"

        # Outbox now has 2 messages
        messages = local_outbox.list_messages(tenant_id=tid, recipient_email=recipient_email, conn=conn)
        assert len(messages) == 2


# ============================================================================
# 3. PRE-AUTH RESOLUTION & CONCURRENT INVITATION ACCEPTANCE
# ============================================================================

def test_pre_auth_token_resolution_and_concurrent_acceptance():
    """Verify pre-auth token resolution and that concurrent acceptance allows only one committer."""
    local_outbox.clear()
    tid = _create_unique_tenant("t_concurrent_inv")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])
    client_email = "concurrent.client@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case_data = create_onboarding_case(
            conn=conn,
            party_name="Concurrent Acceptance Party",
            first_name="Bob",
            last_name="Concurrent",
            email=client_email,
            assigned_operator_id=mid,
        )
        case_id = case_data["case_id"]
        inv = issue_client_invitation(conn, case_id=case_id, recipient_email=client_email)
        token = inv["raw_token"]
        inv_id = inv["invitation_id"]

    # 1. Pre-auth resolution without session
    with get_app_connection() as app_conn:
        resolved = resolve_invitation_token(app_conn, token)
        assert resolved is not None
        assert resolved["invitation_id"] == inv_id
        assert resolved["tenant_id"] == tid
        assert resolved["recipient_email"] == client_email
        assert resolved["status"] == "Issued"
        assert resolved["is_expired"] is False

    # Create client user account
    client_user = _create_user(client_email)

    # 2. Concurrency test: 8 parallel threads attempting to accept the invitation
    results = []
    errors = []
    barrier = threading.Barrier(8)

    def _attempt_accept():
        barrier.wait()
        try:
            with pool_manager.tenant_transaction(user_id=client_user, tenant_id=tid) as conn:
                res = accept_invitation(conn, inv_id)
                results.append(res)
        except Exception as exc:
            errors.append(str(exc))

    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(_attempt_accept) for _ in range(8)]
        for f in futures:
            f.result()

    # Exactly 1 thread must succeed
    assert len(results) == 1
    assert results[0]["status"] == "ACCEPTED"
    assert len(errors) == 7
    for err in errors:
        assert "INVITATION_ALREADY_ACCEPTED" in err

    # Case state must be InProgress
    with pool_manager.tenant_transaction(user_id=client_user, tenant_id=tid) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT case_state FROM public.onboarding_cases WHERE case_id = %s;", (case_id,))
            assert cur.fetchone()[0] == "InProgress"


# ============================================================================
# 4. REGISTRATION AND ACCEPTANCE API FLOW
# ============================================================================

def test_register_and_accept_api_flow():
    """Verify new client registration with password, session creation, and invite acceptance via HTTP."""
    local_outbox.clear()
    tid = _create_unique_tenant("t_reg_accept")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])
    client_email = f"new.client.{secrets.token_hex(4)}@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="New Client Household",
            first_name="Charles",
            last_name="Green",
            email=client_email,
            assigned_operator_id=mid,
        )
        inv = issue_client_invitation(conn, case_id=case["case_id"], recipient_email=client_email)
        token = inv["raw_token"]

    client = TestClient(app)

    # Call register-and-accept endpoint
    res = client.post(
        "/api/invitations/register-and-accept",
        json={"token": token, "password": "SecureClientPassword123!"},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["status"] == "ACCEPTED"
    assert data["email"] == client_email
    assert get_settings().SESSION_COOKIE_NAME in res.cookies

    # User can immediately access their intake form
    res_intake = client.get(f"/api/cases/{case['case_id']}/intake")
    assert res_intake.status_code == 200
    intake_json = res_intake.json()
    assert intake_json["state"] == "InProgress"
    assert intake_json["progress"]["completion_percentage"] == 0


# ============================================================================
# 5. MISMATCHED RECIPIENT EMAIL REJECTION
# ============================================================================

def test_mismatched_recipient_email_rejection():
    """Verify that a signed-in client cannot accept an invitation addressed to someone else."""
    tid = _create_unique_tenant("t_mismatch_email")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])

    intended_email = f"intended.recipient.{secrets.token_hex(4)}@example.com"
    attacker_email = f"wrong.user.{secrets.token_hex(4)}@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Private Client",
            first_name="Diana",
            last_name="Prince",
            email=intended_email,
            assigned_operator_id=mid,
        )
        inv = issue_client_invitation(conn, case_id=case["case_id"], recipient_email=intended_email)
        inv_id = inv["invitation_id"]

    attacker_user = _create_user(attacker_email)
    sess = _create_session_for_user(attacker_user, active_tenant_id=tid)

    client = TestClient(app)
    client.cookies.set(get_settings().SESSION_COOKIE_NAME, sess.raw_token)

    res = client.post(
        "/api/invitations/accept",
        headers={"X-CSRF-Token": sess.csrf_token},
        json={"invitation_id": inv_id},
    )
    assert res.status_code == 403
    assert "Authenticated user does not match" in res.json()["detail"]["message"]


# ============================================================================
# 6. INTAKE VALIDATION & INCOMPLETE DRAFT SAVING
# ============================================================================

def test_intake_validation_and_incomplete_draft_saving():
    """Verify validation: incomplete drafts allowed, invalid values rejected, valid saves increment revision."""
    tid = _create_unique_tenant("t_draft_save")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])
    client_email = "draft.client@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Draft Client Party",
            first_name="Edward",
            last_name="Norton",
            email=client_email,
            assigned_operator_id=mid,
        )
        case_id = case["case_id"]
        inv = issue_client_invitation(conn, case_id=case_id, recipient_email=client_email)
        token = inv["raw_token"]

    # Register & accept to get client session
    client = TestClient(app)
    res_reg = client.post(
        "/api/invitations/register-and-accept",
        json={"token": token, "password": "Password123!"},
    )
    csrf_token = res_reg.json()["csrf_token"]

    # 1. Validation failure: invalid date format & negative income
    invalid_payload = {
        "expected_revision": 1,
        "responses": [
            {"step_key": "personal_details", "field_key": "first_name", "field_value": "Edward"},
            {"step_key": "personal_details", "field_key": "date_of_birth", "field_value": "not-a-date"},
            {"step_key": "financial_profile", "field_key": "annual_income", "field_value": -5000},
        ],
    }
    res_bad = client.put(
        f"/api/cases/{case_id}/intake",
        headers={"X-CSRF-Token": csrf_token},
        json=invalid_payload,
    )
    assert res_bad.status_code == 422
    assert "date string" in res_bad.json()["detail"]["message"] or "cannot be less than 0" in res_bad.json()["detail"]["message"]

    # 2. Valid incomplete draft save
    valid_incomplete = {
        "expected_revision": 1,
        "responses": [
            {"step_key": "personal_details", "field_key": "first_name", "field_value": "Edward"},
            {"step_key": "personal_details", "field_key": "last_name", "field_value": "Norton"},
            {"step_key": "personal_details", "field_key": "date_of_birth", "field_value": "1985-06-15"},
            {"step_key": "personal_details", "field_key": "nationality", "field_value": "GB"},
        ],
    }
    res_good = client.put(
        f"/api/cases/{case_id}/intake",
        headers={"X-CSRF-Token": csrf_token},
        json=valid_incomplete,
    )
    assert res_good.status_code == 200, res_good.text
    save_data = res_good.json()
    assert save_data["revision"] == 2
    assert save_data["saved_count"] == 4

    # 3. Verify saved responses persisted
    res_check = client.get(f"/api/cases/{case_id}/intake")
    data_check = res_check.json()
    assert data_check["revision"] == 2
    answers = {r["field_key"]: r["field_value"] for r in data_check["responses"]}
    assert answers["first_name"] == "Edward"
    assert answers["nationality"] == "GB"


# ============================================================================
# 7. REVISION CONFLICT & 409 REJECTION
# ============================================================================

def test_stale_revision_conflict_rejection():
    """Verify that a save request specifying a stale revision is rejected with HTTP 409 Conflict."""
    tid = _create_unique_tenant("t_stale_save")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])
    client_email = "conflict.client@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Conflict Case",
            first_name="Fiona",
            last_name="Gallagher",
            email=client_email,
            assigned_operator_id=mid,
        )
        case_id = case["case_id"]
        inv = issue_client_invitation(conn, case_id=case_id, recipient_email=client_email)
        token = inv["raw_token"]

    client = TestClient(app)
    res_reg = client.post(
        "/api/invitations/register-and-accept",
        json={"token": token, "password": "Password123!"},
    )
    csrf_token = res_reg.json()["csrf_token"]

    # First save: revision 1 -> 2
    payload1 = {
        "expected_revision": 1,
        "responses": [{"step_key": "personal_details", "field_key": "first_name", "field_value": "Fiona"}],
    }
    res1 = client.put(f"/api/cases/{case_id}/intake", headers={"X-CSRF-Token": csrf_token}, json=payload1)
    assert res1.status_code == 200
    assert res1.json()["revision"] == 2

    # Stale save: attempting to save with revision 1 again (when current is 2)
    payload_stale = {
        "expected_revision": 1,
        "responses": [{"step_key": "personal_details", "field_key": "first_name", "field_value": "Fiona Modified"}],
    }
    res_stale = client.put(f"/api/cases/{case_id}/intake", headers={"X-CSRF-Token": csrf_token}, json=payload_stale)
    assert res_stale.status_code == 409
    assert "stale" in res_stale.json()["detail"]["message"].lower() or "STALE_REVISION" in res_stale.json()["detail"]["message"]


# ============================================================================
# 8. SIGN-OUT, SIGN-IN RESUME & OPERATOR ASSISTANCE
# ============================================================================

def test_sign_out_resume_and_operator_assistance():
    """Verify that a client can sign out and resume, and operator editing marks is_assisted=TRUE."""
    tid = _create_unique_tenant("t_resume_assisted")
    staff_user = _create_user(f"operator_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"operator_{tid}@example.com", ["AdviserOperator", "TenantAdmin"])
    client_email = f"resume.client.{secrets.token_hex(4)}@example.com"
    client_password = "ResumePassword123!"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Resume Client Party",
            first_name="George",
            last_name="Bailey",
            email=client_email,
            assigned_operator_id=mid,
        )
        case_id = case["case_id"]
        inv = issue_client_invitation(conn, case_id=case_id, recipient_email=client_email)
        token = inv["raw_token"]

    client = TestClient(app)

    # 1. Client registers and saves initial answers
    res_reg = client.post(
        "/api/invitations/register-and-accept",
        json={"token": token, "password": client_password},
    )
    csrf_token = res_reg.json()["csrf_token"]

    client.put(
        f"/api/cases/{case_id}/intake",
        headers={"X-CSRF-Token": csrf_token},
        json={
            "expected_revision": 1,
            "responses": [
                {"step_key": "personal_details", "field_key": "first_name", "field_value": "George"},
                {"step_key": "personal_details", "field_key": "last_name", "field_value": "Bailey"},
            ],
        },
    )

    # 2. Client signs out
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_token})
    client.cookies.clear()

    # 3. Client signs back in
    res_login = client.post(
        "/api/auth/login",
        json={"email": client_email, "password": client_password},
    )
    assert res_login.status_code == 200, res_login.text
    new_csrf = res_login.json()["session"]["csrf_token"]

    # Select tenant
    res_sel = client.post(
        "/api/auth/select-tenant",
        headers={"X-CSRF-Token": new_csrf},
        json={"tenant_id": tid},
    )
    assert res_sel.status_code == 200

    # Resume intake: verify previous answers are intact
    res_resume = client.get(f"/api/cases/{case_id}/intake")
    data_resume = res_resume.json()
    assert data_resume["revision"] == 2
    assert data_resume["is_assisted"] is False
    answers = {r["field_key"]: r["field_value"] for r in data_resume["responses"]}
    assert answers["first_name"] == "George"
    assert answers["last_name"] == "Bailey"

    # 4. Operator assistance: operator logs in and updates client intake
    op_sess = _create_session_for_user(staff_user, active_tenant_id=tid)
    op_client = TestClient(app)
    op_client.cookies.set(get_settings().SESSION_COOKIE_NAME, op_sess.raw_token)

    res_assist = op_client.put(
        f"/api/cases/{case_id}/intake",
        headers={"X-CSRF-Token": op_sess.csrf_token},
        json={
            "expected_revision": 2,
            "responses": [
                {"step_key": "contact_info", "field_key": "phone_number", "field_value": "+441234567890"},
            ],
        },
    )
    assert res_assist.status_code == 200
    assert res_assist.json()["is_assisted"] is True
    assert res_assist.json()["revision"] == 3

    # Verify that case now has is_assisted = True when inspected by client
    res_client_check = client.get(f"/api/cases/{case_id}/intake")
    assert res_client_check.json()["is_assisted"] is True
    assert res_client_check.json()["revision"] == 3


# ============================================================================
# 9. REVOKED ACCESS & CROSS-CLIENT ISOLATION
# ============================================================================

def test_revoked_access_and_cross_client_isolation():
    """Verify that revoked invitations/grants deny access, and clients cannot view other clients' cases."""
    tid = _create_unique_tenant("t_iso_revoked")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])

    client_a_email = "client.a@example.com"
    client_b_email = "client.b@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case_a = create_onboarding_case(
            conn=conn,
            party_name="Client A Household",
            first_name="Alice",
            last_name="A",
            email=client_a_email,
            assigned_operator_id=mid,
        )
        case_b = create_onboarding_case(
            conn=conn,
            party_name="Client B Household",
            first_name="Bob",
            last_name="B",
            email=client_b_email,
            assigned_operator_id=mid,
        )
        inv_a = issue_client_invitation(conn, case_id=case_a["case_id"], recipient_email=client_a_email)
        inv_b = issue_client_invitation(conn, case_id=case_b["case_id"], recipient_email=client_b_email)

    client_a = TestClient(app)
    res_a = client_a.post(
        "/api/invitations/register-and-accept",
        json={"token": inv_a["raw_token"], "password": "PasswordA123!"},
    )
    grant_id_a = res_a.json()["grant_id"]

    client_b = TestClient(app)
    client_b.post(
        "/api/invitations/register-and-accept",
        json={"token": inv_b["raw_token"], "password": "PasswordB123!"},
    )

    # Cross-client isolation: Client A attempts to access Case B -> 403 Forbidden
    res_cross = client_a.get(f"/api/cases/{case_b['case_id']}/intake")
    assert res_cross.status_code == 403

    # Revoke Client A's portal access grant
    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE public.portal_access_grants SET is_revoked = TRUE, revoked_at = NOW() WHERE grant_id = %s;",
                (grant_id_a,),
            )

    # Client A can no longer access Case A
    res_denied = client_a.get(f"/api/cases/{case_a['case_id']}/intake")
    assert res_denied.status_code == 403


@pytest.fixture
def invitation_security_case():
    tid = _create_unique_tenant("t_security")
    staff_email = f"staff.{tid}@example.com"
    staff = _create_user(staff_email)
    membership = _create_staff_member(tid, staff, staff_email, ["CaseManager"])
    other_staff_email = f"other.{tid}@example.com"
    other_staff = _create_user(other_staff_email)
    other_membership = _create_staff_member(tid, other_staff, other_staff_email, ["CaseManager"])
    email = f"client.{tid}@example.com"
    password = " CorrectPassword123! "
    user = _create_user(email, password)
    other_email = f"client.other.{tid}@example.com"
    with pool_manager.tenant_transaction(staff, tid) as conn:
        case = create_onboarding_case(conn, "Client A", "Alice", "A", email,
                                      assigned_operator_id=membership, adviser_id=membership)
        invitation = issue_client_invitation(conn, case["case_id"], email)
        other_case = create_onboarding_case(conn, "Client B", "Bob", "B", other_email,
                                            assigned_operator_id=other_membership, adviser_id=other_membership)
        other_invitation = issue_client_invitation(conn, other_case["case_id"], other_email)
    with psycopg.connect(get_bootstrap_dsn(_phase3_dbname)) as conn:
        conn.execute("UPDATE public.staff_memberships SET team_scope = 'ASSIGNED_ONLY' WHERE tenant_id = %s AND membership_id = %s",
                     (tid, membership))
    return dict(tenant=tid, staff=staff, other_staff=other_staff, membership=membership, user=user, email=email,
                password=password, case=case, invitation=invitation,
                other_case=other_case, other_invitation=other_invitation)


def _authenticated_client(user_id, tenant_id):
    session = _create_session_for_user(user_id, tenant_id)
    client = TestClient(app)
    client.cookies.set(get_settings().SESSION_COOKIE_NAME, session.raw_token)
    return client, {"X-CSRF-Token": session.csrf_token}


@pytest.mark.parametrize("html_flow", [False, True])
def test_existing_invitee_must_verify_password(invitation_security_case, html_flow):
    data = invitation_security_case
    client = TestClient(app)
    token = data["invitation"]["raw_token"]

    if html_flow:
        page = client.get(f"/invite/{token}")
        assert page.status_code == 200
        csrf_token = client.cookies["brades_invite_csrf"]
        assert f'name="csrf_token" value="{csrf_token}"' in page.text

    def register(password):
        if html_flow:
            return client.post(f"/invite/{token}/register-and-accept", data={"password": password, "csrf_token": csrf_token}, follow_redirects=False)
        return client.post("/api/invitations/register-and-accept", json={"token": token, "password": password})

    bad = register("DefinitelyWrongPassword123!")
    assert bad.status_code == 401
    assert get_settings().SESSION_COOKIE_NAME not in bad.cookies
    with get_auth_connection() as conn:
        assert conn.execute("SELECT count(*) FROM auth.sessions WHERE user_id = %s", (data["user"],)).fetchone()[0] == 0
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        status = conn.execute("SELECT status FROM public.case_invitations WHERE invitation_id = %s", (data["invitation"]["invitation_id"],)).fetchone()[0]
        assert status == "Issued"
        assert conn.execute("SELECT count(*) FROM public.portal_access_grants WHERE user_id = %s", (data["user"],)).fetchone()[0] == 0

    good = register(data["password"])
    assert good.status_code == (303 if html_flow else 200), good.text
    assert get_settings().SESSION_COOKIE_NAME in good.cookies
    assert client.get(f"/intake/{data['case']['case_id']}").status_code == 200


def test_outbox_and_invitation_issuance_require_staff_case_access(invitation_security_case):
    data = invitation_security_case
    client, headers = _authenticated_client(data["user"], data["tenant"])
    accepted = client.post("/api/invitations/accept", json={"invitation_id": data["invitation"]["invitation_id"]}, headers=headers)
    assert accepted.status_code == 200
    for query in ("", f"?case_id={data['other_case']['case_id']}", f"?recipient_email={data['other_invitation']['recipient_email']}"):
        denied = client.get("/api/outbox" + query)
        assert denied.status_code == 403
        assert data["other_invitation"]["raw_token"] not in denied.text
    denied = client.post(f"/api/cases/{data['case']['case_id']}/invitations",
                         json={"recipient_email": "unauthorized@example.com"}, headers=headers)
    assert denied.status_code == 403

    staff, staff_headers = _authenticated_client(data["staff"], data["tenant"])
    messages = staff.get("/api/outbox").json()["messages"]
    assert {message["case_id"] for message in messages} == {data["case"]["case_id"]}
    assert staff.get("/api/outbox", params={"case_id": data["other_case"]["case_id"]}).status_code == 403
    assert staff.post(f"/api/cases/{data['other_case']['case_id']}/invitations",
                      json={"recipient_email": "unauthorized@example.com"}, headers=staff_headers).status_code == 403
    allowed = staff.post(f"/api/cases/{data['case']['case_id']}/invitations",
                         json={"recipient_email": "authorized@example.com"}, headers=staff_headers)
    assert allowed.status_code == 200, allowed.text


def test_html_intake_rejects_unrelated_and_revoked_case_access(invitation_security_case):
    data = invitation_security_case
    with pool_manager.tenant_transaction(data["other_staff"], data["tenant"]) as conn:
        save_intake_draft(conn, data["other_case"]["case_id"], 1, [
            {"step_key": "personal_details", "field_key": "first_name", "field_value": "PrivateOtherClientValue"},
        ])
    client, headers = _authenticated_client(data["user"], data["tenant"])
    assert client.post("/api/invitations/accept", json={"invitation_id": data["invitation"]["invitation_id"]}, headers=headers).status_code == 200
    assert client.get(f"/intake/{data['case']['case_id']}").status_code == 200
    denied = client.get(f"/intake/{data['other_case']['case_id']}")
    assert denied.status_code == 403
    assert "PrivateOtherClientValue" not in denied.text
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        conn.execute("UPDATE public.portal_access_grants SET is_revoked = TRUE WHERE user_id = %s", (data["user"],))
    assert client.get(f"/intake/{data['case']['case_id']}").status_code == 403


def test_cleared_html_fields_are_saved_as_null(invitation_security_case):
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node, "Node is required to exercise the rendered intake JavaScript"
    data = invitation_security_case
    client, headers = _authenticated_client(data["user"], data["tenant"])
    client.post("/api/invitations/accept", json={"invitation_id": data["invitation"]["invitation_id"]}, headers=headers)
    url = f"/api/cases/{data['case']['case_id']}/intake"
    initial = client.put(url, headers=headers, json={"expected_revision": 1, "responses": [
        {"step_key": "personal_details", "field_key": "first_name", "field_value": "OldName"},
        {"step_key": "personal_details", "field_key": "last_name", "field_value": "RetainedName"},
        {"step_key": "financial_profile", "field_key": "annual_income", "field_value": 50000},
    ]})
    assert initial.status_code == 200, initial.text
    page = client.get(f"/intake/{data['case']['case_id']}")
    script = re.search(r"<script>(.*?)</script>", page.text, re.S).group(1)
    harness = '''
const vm = require('node:vm');
let captured;
const fields = [['text', 'personal_details', 'first_name'], ['number', 'financial_profile', 'annual_income']].map(([type, step, field]) => ({type, value: '', getAttribute: key => key === 'data-step' ? step : field}));
const context = {
 document: {querySelectorAll: () => fields, getElementById: () => ({})},
 fetch: async (url, options) => { captured = JSON.parse(options.body); return {ok: true, status: 200, json: async () => ({revision: 3})}; },
 setTimeout: () => {}, alert: message => {throw Error(message);}
};
vm.createContext(context);
vm.runInContext(SCRIPT, context);
vm.runInContext('saveDraft()', context).then(() => console.log(JSON.stringify(captured)));
'''.replace("SCRIPT", json.dumps(script))
    result = subprocess.run([node], input=harness, text=True, capture_output=True, check=True)
    payload = json.loads(result.stdout)
    assert len(payload["responses"]) == 2
    assert all(item["field_value"] is None for item in payload["responses"])
    assert client.put(url, headers=headers, json=payload).status_code == 200
    saved = client.get(url).json()
    values = {(r["step_key"], r["field_key"]): r["field_value"] for r in saved["responses"]}
    assert values[("personal_details", "first_name")] is None
    assert values[("financial_profile", "annual_income")] is None
    assert values[("personal_details", "last_name")] == "RetainedName"
    assert saved["progress"]["filled_required"] == 1
    reloaded = client.get(f"/intake/{data['case']['case_id']}")
    assert 'value="OldName"' not in reloaded.text
    assert 'value="50000"' not in reloaded.text


def test_concurrent_first_invitation_issuance_has_one_live_link(invitation_security_case):
    data = invitation_security_case
    email = f"first.{data['tenant']}@example.com"
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        case = create_onboarding_case(conn, "Concurrent", "A", "B", email,
                                      assigned_operator_id=data["membership"])
    start = threading.Barrier(6)

    def issue_retry(index):
        start.wait(timeout=5)
        with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
            return issue_client_invitation(conn, case["case_id"], f" {email.upper()} " if index % 2 else email)

    with ThreadPoolExecutor(max_workers=6) as executor:
        invitations = list(executor.map(issue_retry, range(6)))

    # All 6 concurrent retries return the exact same single invitation and 1 outbox message
    assert len({item["invitation_id"] for item in invitations}) == 1
    assert len({item["raw_token"] for item in invitations}) == 1
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        statuses = list_case_invitations(conn, case["case_id"])
        assert len(statuses) == 1
        assert statuses[0]["status"] == "Issued"
        assert len(local_outbox.list_messages(tenant_id=data["tenant"], case_id=case["case_id"], conn=conn)) == 1

    # Concurrent explicit reissues (reissue=True) leave 1 Issued and 6 Revoked
    reissue_barrier = threading.Barrier(6)

    def issue_reissue(index):
        reissue_barrier.wait(timeout=5)
        with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
            return issue_client_invitation(
                conn,
                case["case_id"],
                f" {email.upper()} " if index % 2 else email,
                reissue=True,
            )

    with ThreadPoolExecutor(max_workers=6) as executor:
        reissued = list(executor.map(issue_reissue, range(6)))

    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        statuses = list_case_invitations(conn, case["case_id"])
        assert sum(item["status"] == "Issued" for item in statuses) == 1
        assert sum(item["status"] == "Revoked" for item in statuses) == 6
    with get_app_connection() as conn:
        assert sum(resolve_invitation_token(conn, item["raw_token"]) is not None for item in reissued) == 1
    # The database invariant also blocks an insertion that bypasses the service lock.
    with pytest.raises(psycopg.errors.UniqueViolation):
        with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
            conn.execute("""
                INSERT INTO public.case_invitations
                    (tenant_id, invitation_id, case_id, recipient_email, token_hash, status, expires_at)
                VALUES (%s, %s, %s, %s, %s, 'Issued', clock_timestamp() + INTERVAL '1 day')
            """, (data["tenant"], 'inv_' + secrets.token_hex(16), case["case_id"], email.upper(), hashlib.sha256(b"duplicate").hexdigest()))


def test_expired_invitation_status_commits_before_http_error(invitation_security_case):
    data = invitation_security_case
    inv_id = data["invitation"]["invitation_id"]
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        conn.execute("UPDATE public.case_invitations SET expires_at = clock_timestamp() - INTERVAL '1 second' WHERE invitation_id = %s", (inv_id,))
    client, headers = _authenticated_client(data["user"], data["tenant"])
    for _ in range(2):
        response = client.post("/api/invitations/accept", json={"invitation_id": inv_id}, headers=headers)
        assert response.status_code == 410, response.text
        with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
            assert conn.execute("SELECT status FROM public.case_invitations WHERE invitation_id = %s", (inv_id,)).fetchone()[0] == "Expired"
            assert conn.execute("SELECT count(*) FROM public.portal_access_grants WHERE user_id = %s", (data["user"],)).fetchone()[0] == 0


def test_invitation_security_migration_replaces_existing_duplicates(invitation_security_case):
    """Upgrade an old database containing duplicate links; retain only the newest."""
    from alembic import command
    from backend.scripts.db import get_alembic_config

    data = invitation_security_case
    replacement_token = secrets.token_urlsafe(32)
    replacement_id = "inv_" + secrets.token_hex(16)
    command.downgrade(get_alembic_config(_phase3_dbname), "0004")
    try:
        with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
            conn.execute("""
                INSERT INTO public.case_invitations
                    (tenant_id, invitation_id, case_id, recipient_email, token_hash, status, expires_at, created_at)
                VALUES (%s, %s, %s, %s, %s, 'Issued', clock_timestamp() + INTERVAL '1 day',
                        clock_timestamp() + INTERVAL '1 second')
            """, (data["tenant"], replacement_id, data["case"]["case_id"],
                  f" {data['email'].upper()} ", hashlib.sha256(replacement_token.encode()).hexdigest()))
    finally:
        run_migrations(_phase3_dbname, "head")
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        statuses = {item["invitation_id"]: item["status"] for item in list_case_invitations(conn, data["case"]["case_id"])}
        assert statuses == {data["invitation"]["invitation_id"]: "Revoked", replacement_id: "Issued"}
    with get_app_connection() as conn:
        assert resolve_invitation_token(conn, data["invitation"]["raw_token"]) is None
        assert resolve_invitation_token(conn, replacement_token)["invitation_id"] == replacement_id


# ============================================================================
# 10. REGRESSION TESTS FOR PHASE 3 REVIEW FINDINGS
# ============================================================================

def test_outbox_is_transactional_on_rollback_and_durable_across_restarts():
    """Gap 1: Outbox rows must roll back with failed transactions and survive service restarts."""
    from backend.app.outbox.service import LocalOutboxService

    tid = _create_unique_tenant("t_outbox_tx")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin"])
    recipient = f"rollback.{tid}@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Transactional Outbox Client",
            first_name="Tx",
            last_name="Client",
            email=recipient,
            assigned_operator_id=mid,
        )
        case_id = case["case_id"]

    # 1. Rollback after issuing an invitation must leave ZERO invitations and ZERO outbox messages
    with pytest.raises(RuntimeError, match="SIMULATED_TX_FAILURE"):
        with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
            issue_client_invitation(conn, case_id=case_id, recipient_email=recipient)
            assert len(local_outbox.list_messages(tenant_id=tid, case_id=case_id, conn=conn)) == 1
            raise RuntimeError("SIMULATED_TX_FAILURE")

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        assert len(list_case_invitations(conn, case_id=case_id)) == 0
        assert len(local_outbox.list_messages(tenant_id=tid, case_id=case_id, conn=conn)) == 0
    assert len(local_outbox.list_messages(tenant_id=tid, case_id=case_id)) == 0

    # 2. Committed invitation outbox row survives creating a brand-new LocalOutboxService instance
    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        committed = issue_client_invitation(conn, case_id=case_id, recipient_email=recipient)

    fresh_outbox_after_restart = LocalOutboxService()
    persisted = fresh_outbox_after_restart.list_messages(tenant_id=tid, case_id=case_id)
    assert len(persisted) == 1
    assert persisted[0]["outbox_id"] == committed["outbox_id"]
    assert persisted[0]["raw_token"] == committed["raw_token"]


def test_invitation_retry_idempotent_vs_explicit_reissue_via_api():
    """Gap 2: Retrying POST /api/cases/{id}/invitations is idempotent unless reissue=True is passed."""
    tid = _create_unique_tenant("t_inv_idempotent")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["CaseManager", "TenantAdmin"])
    recipient = f"idempotent.{tid}@example.com"

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Idempotent Client",
            first_name="Idem",
            last_name="Potent",
            email=recipient,
            assigned_operator_id=mid,
        )
        case_id = case["case_id"]

    client, headers = _authenticated_client(staff_user, tid)

    # First issue
    r1 = client.post(
        f"/api/cases/{case_id}/invitations",
        headers=headers,
        json={"recipient_email": recipient},
    )
    assert r1.status_code == 200, r1.text
    inv1 = r1.json()

    # Retry without reissue -> returns original invitation & token, does not add message or revoke link
    r2 = client.post(
        f"/api/cases/{case_id}/invitations",
        headers=headers,
        json={"recipient_email": f"  {recipient.upper()}  "},
    )
    assert r2.status_code == 200, r2.text
    inv2 = r2.json()
    assert inv2["invitation_id"] == inv1["invitation_id"]
    assert inv2["raw_token"] == inv1["raw_token"]
    assert inv2["outbox_id"] == inv1["outbox_id"]
    assert inv2["reissued"] is False
    assert len(client.get("/api/outbox", params={"case_id": case_id}).json()["messages"]) == 1
    assert client.get(f"/api/invitations/resolve/{inv1['raw_token']}").status_code == 200

    # Explicit reissue (reissue=True) -> revokes old link, generates new token and outbox row
    r3 = client.post(
        f"/api/cases/{case_id}/invitations",
        headers=headers,
        json={"recipient_email": recipient, "reissue": True},
    )
    assert r3.status_code == 200, r3.text
    inv3 = r3.json()
    assert inv3["invitation_id"] != inv1["invitation_id"]
    assert inv3["raw_token"] != inv1["raw_token"]
    assert inv3["reissued"] is True
    assert len(client.get("/api/outbox", params={"case_id": case_id}).json()["messages"]) == 2
    assert client.get(f"/api/invitations/resolve/{inv1['raw_token']}").status_code == 404
    assert client.get(f"/api/invitations/resolve/{inv3['raw_token']}").status_code == 200


def test_draft_save_validates_against_case_pinned_workflow_schema():
    """Gap 3: Draft validation must validate against the case's pinned workflow version schema."""
    tid = _create_unique_tenant("t_pinned_schema")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["CaseManager", "TenantAdmin"])
    recipient = f"pinned.{tid}@example.com"

    custom_v2_schema = {
        "workflow_id": "wf_wealth",
        "version": 2,
        "is_intake_only": True,
        "title": "Bespoke Family Office Intake v2",
        "steps": [
            {
                "step_key": "bespoke_step",
                "title": "Bespoke Details",
                "fields": [
                    {
                        "field_key": "family_office_tier",
                        "label": "Family Office Tier",
                        "type": "string",
                        "required": True,
                        "options": ["SingleFamily", "MultiFamily"],
                    },
                    {
                        "field_key": "aum_millions",
                        "label": "AUM (Millions)",
                        "type": "integer",
                        "required": True,
                        "min": 10,
                        "max": 10000,
                    },
                ],
            }
        ],
    }

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Pinned Schema Household",
            first_name="Pinned",
            last_name="Schema",
            email=recipient,
            assigned_operator_id=mid,
        )
        case_id = case["case_id"]
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.workflow_versions (
                    tenant_id, workflow_id, version_number,
                    form_schema, required_checks, required_documents, approval_policy
                ) VALUES (
                    %s, 'wf_wealth', 99,
                    %s::jsonb, '[]'::jsonb, '[]'::jsonb, '{"approver_roles": ["ComplianceOfficer"], "is_intake_only": true}'::jsonb
                );
                """,
                (tid, json.dumps(custom_v2_schema)),
            )

    # Pin the case to workflow_version = 99
    with psycopg.connect(get_bootstrap_dsn(_phase3_dbname)) as admin_conn:
        admin_conn.execute(
            "UPDATE public.onboarding_cases SET workflow_version = 99 WHERE tenant_id = %s AND case_id = %s",
            (tid, case_id),
        )
        admin_conn.commit()

    client, headers = _authenticated_client(staff_user, tid)

    # 1. Saving a field defined in pinned v2 schema succeeds
    r_ok = client.put(
        f"/api/cases/{case_id}/intake",
        headers=headers,
        json={
            "expected_revision": 1,
            "responses": [
                {"step_key": "bespoke_step", "field_key": "family_office_tier", "field_value": "SingleFamily"},
                {"step_key": "bespoke_step", "field_key": "aum_millions", "field_value": 50},
            ],
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["revision"] == 2

    # 2. Invalid constraint on pinned v2 field is rejected
    r_bad_constraint = client.put(
        f"/api/cases/{case_id}/intake",
        headers=headers,
        json={
            "expected_revision": 2,
            "responses": [
                {"step_key": "bespoke_step", "field_key": "aum_millions", "field_value": 3},
            ],
        },
    )
    assert r_bad_constraint.status_code == 422
    assert "cannot be less than 10" in r_bad_constraint.json()["detail"]["message"]

    # 3. Field from global v1 schema that does not exist in pinned v2 schema is rejected
    r_v1_field = client.put(
        f"/api/cases/{case_id}/intake",
        headers=headers,
        json={
            "expected_revision": 2,
            "responses": [
                {"step_key": "personal_details", "field_key": "first_name", "field_value": "ShouldFail"},
            ],
        },
    )
    assert r_v1_field.status_code == 422
    assert "Unknown field 'personal_details.first_name'" in r_v1_field.json()["detail"]["message"]


def test_cases_default_to_intake_only_and_enforce_workflow_policy():
    """Gap 4: Ordinary case creation defaults to intake-only and enforces published workflow policy server-side."""
    tid = _create_unique_tenant("t_default_intake_only")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["TenantAdmin", "CaseManager"])
    approver_user = _create_user(f"approver_{tid}@example.com")
    _create_staff_member(tid, approver_user, f"approver_{tid}@example.com", ["ComplianceOfficer"])

    # 1. Service call without is_intake_only defaults to True
    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        service_case = create_onboarding_case(
            conn=conn,
            party_name="Default Intake Only Service Case",
            first_name="Default",
            last_name="Service",
            email=f"default.service.{tid}@example.com",
            assigned_operator_id=mid,
        )
        assert service_case["is_intake_only"] is True

        # Passing is_intake_only=False when workflow policy requires intake-only is rejected
        with pytest.raises(ValueError, match="INTAKE_ONLY_POLICY"):
            create_onboarding_case(
                conn=conn,
                party_name="Forbidden Non-Intake Case",
                first_name="Forbidden",
                last_name="Case",
                email=f"forbidden.{tid}@example.com",
                is_intake_only=False,
                assigned_operator_id=mid,
            )

    # 2. HTTP POST /api/cases without is_intake_only defaults to True, and is_intake_only=False is rejected (422)
    client, headers = _authenticated_client(staff_user, tid)
    r_create = client.post(
        "/api/cases",
        headers=headers,
        json={
            "party_name": "Default Intake Only API Case",
            "first_name": "Default",
            "last_name": "Api",
            "email": f"default.api.{tid}@example.com",
        },
    )
    assert r_create.status_code == 200, r_create.text
    api_case = r_create.json()
    assert api_case["is_intake_only"] is True

    r_override = client.post(
        "/api/cases",
        headers=headers,
        json={
            "party_name": "Override Attempt",
            "first_name": "Override",
            "last_name": "Attempt",
            "email": f"override.{tid}@example.com",
            "is_intake_only": False,
        },
    )
    assert r_override.status_code == 422
    assert "INTAKE_ONLY_POLICY" in r_override.json()["detail"]["message"]

    # 3. Ordinary created case is protected against engagement activation on approval
    api_case_id = api_case["case_id"]
    with psycopg.connect(get_bootstrap_dsn(_phase3_dbname)) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute("SELECT public.compute_case_snapshot(%s, %s);", (tid, api_case_id))
            snap_hash = cur.fetchone()[0]
            cur.execute(
                "UPDATE public.onboarding_cases SET case_state = 'UnderReview', snapshot_hash = %s, compliance_assignee_id = (SELECT membership_id FROM staff_memberships WHERE tenant_id=%s AND user_id=%s) WHERE case_id = %s;",
                (snap_hash, tid, approver_user, api_case_id),
            )
        admin_conn.commit()

    approver_client, approver_headers = _authenticated_client(approver_user, tid)
    r_approve = approver_client.post(
        f"/api/cases/{api_case_id}/approve",
        headers=approver_headers,
        json={"expected_revision": 1, "expected_snapshot_hash": snap_hash, "notes": "Try approve"},
    )
    assert r_approve.status_code == 422
    assert r_approve.json()["detail"]["code"] == "INTAKE_ONLY_CASE"


@pytest.mark.parametrize("html_flow", [False, True])
def test_existing_invitee_password_verification_enforces_shared_login_throttling(html_flow: bool):
    """Gap 5: Existing-account invitation registration must enforce shared login rate limiting."""
    tid = _create_unique_tenant("t_inv_throttle")
    staff_user = _create_user(f"staff_{tid}@example.com")
    mid = _create_staff_member(tid, staff_user, f"staff_{tid}@example.com", ["CaseManager"])

    email = f"throttled.{html_flow}.{tid}@example.com"
    correct_password = "CorrectPassword123!"
    _create_user(email, correct_password)

    with pool_manager.tenant_transaction(user_id=staff_user, tenant_id=tid) as conn:
        case = create_onboarding_case(
            conn=conn,
            party_name="Throttled Invitee",
            first_name="Throttle",
            last_name="Target",
            email=email,
            assigned_operator_id=mid,
        )
        inv = issue_client_invitation(conn, case["case_id"], email)
        token = inv["raw_token"]

    client = TestClient(app)
    csrf_token = ""
    if html_flow:
        page = client.get(f"/invite/{token}")
        assert page.status_code == 200
        csrf_token = client.cookies["brades_invite_csrf"]

    def submit_password(pw: str):
        if html_flow:
            return client.post(
                f"/invite/{token}/register-and-accept",
                data={"password": pw, "csrf_token": csrf_token},
                follow_redirects=False,
            )
        return client.post(
            "/api/invitations/register-and-accept",
            json={"token": token, "password": pw},
        )

    max_failures = get_settings().LOGIN_THROTTLE_MAX_FAILURES
    for _ in range(max_failures):
        resp = submit_password("WrongPasswordAttempt!")
        assert resp.status_code == 401

    # Next attempt must be throttled (429) even with the CORRECT password!
    throttled = submit_password(correct_password)
    assert throttled.status_code == 429
    assert "Retry-After" in throttled.headers
    assert get_settings().SESSION_COOKIE_NAME not in throttled.cookies

    # Standard /api/auth/login for the same email is also throttled because they share auth.login_attempts
    login_resp = client.post(
        "/api/auth/login",
        json={"email": email, "password": correct_password},
    )
    assert login_resp.status_code == 429



@pytest.mark.parametrize("tenant_context", [None, ""])
def test_outbox_missing_tenant_context_denies_reads_deletes_and_inserts(invitation_security_case, tenant_context):
    data = invitation_security_case
    with psycopg.connect(get_app_dsn(_phase3_dbname)) as conn:
        if tenant_context is not None:
            conn.execute("SELECT set_config('app.current_tenant_id', %s, true)", (tenant_context,))
        assert conn.execute("SELECT count(*) FROM auth.invitation_outbox").fetchone()[0] == 0
        assert conn.execute("DELETE FROM auth.invitation_outbox RETURNING outbox_id").fetchall() == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("""
                    INSERT INTO auth.invitation_outbox
                        (outbox_id, tenant_id, invitation_id, case_id, recipient_email, subject, body_text, raw_token)
                    VALUES ('denied', %s, 'denied', 'denied', 'test@example.com', 'test', 'test', 'test')
                """, (data["tenant"],))
    with pool_manager.tenant_transaction(data["staff"], data["tenant"]) as conn:
        assert local_outbox.get_message_for_invitation(data["tenant"], data["invitation"]["invitation_id"], conn=conn) is not None
    other = _create_unique_tenant("t_outbox_other")
    with psycopg.connect(get_app_dsn(_phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id', %s, true)", (other,))
        assert conn.execute("SELECT count(*) FROM auth.invitation_outbox").fetchone()[0] == 0
        assert conn.execute("DELETE FROM auth.invitation_outbox RETURNING outbox_id").fetchall() == []


@pytest.mark.parametrize("previous_revision", ["0004", "0005"])
@pytest.mark.parametrize("legacy_outbox", [False, True])
def test_forward_migration_repairs_existing_phase3_database(previous_revision, legacy_outbox):
    """Exercise old deployed schemas, including missing objects and a permissive outbox."""
    dbname = "brades_verify_p3_upgrade_" + secrets.token_hex(6)
    create_database(dbname)
    try:
        run_migrations(dbname, previous_revision)
        with psycopg.connect(get_bootstrap_dsn(dbname)) as conn:
            # Reconstruct the pre-fix deployed Phase 3 shape without replaying 0004.
            conn.execute("DROP TRIGGER trg_enforce_workflow_intake_only ON public.onboarding_cases")
            conn.execute("DROP FUNCTION public.enforce_workflow_intake_only_policy()")
            definition = conn.execute("SELECT pg_get_functiondef('public.cmd_approve_case(character varying,integer,character varying,text)'::regprocedure)").fetchone()[0]
            start = definition.index("    IF v_case.is_intake_only")
            end = definition.index(" THEN", start)
            conn.execute(definition[:start] + "    IF v_case.is_intake_only" + definition[end:])
            if legacy_outbox:
                conn.execute("DROP POLICY tenant_isolation ON auth.invitation_outbox")
                conn.execute("CREATE POLICY tenant_isolation ON auth.invitation_outbox USING (true) WITH CHECK (true)")
                conn.execute("""INSERT INTO auth.invitation_outbox
                    (outbox_id, tenant_id, invitation_id, case_id, recipient_email, subject, body_text, raw_token)
                    VALUES ('preserved', 'old-tenant', 'old-invite', 'old-case', 'test@example.com', 'subject', 'body', 'old-token')""")
            else:
                conn.execute("DROP TABLE auth.invitation_outbox")
        run_migrations(dbname, "0006")
        with psycopg.connect(get_bootstrap_dsn(dbname)) as conn:
            assert conn.execute("SELECT version_num FROM alembic.alembic_version").fetchone()[0] == "0006"
            assert conn.execute("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='auth.invitation_outbox'::regclass").fetchone()[0]
            assert conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname='trg_enforce_workflow_intake_only' AND tgrelid='public.onboarding_cases'::regclass").fetchone()[0] == 1
            definition = conn.execute("SELECT pg_get_functiondef('public.cmd_approve_case(character varying,integer,character varying,text)'::regprocedure)").fetchone()[0]
            assert "v_wv.approval_policy ->> 'is_intake_only'" in definition
            assert "v_wv.form_schema ->> 'is_intake_only'" in definition
            assert conn.execute("SELECT count(*) FROM auth.invitation_outbox").fetchone()[0] == int(legacy_outbox)
        with psycopg.connect(get_app_dsn(dbname)) as conn:
            assert conn.execute("SELECT count(*) FROM auth.invitation_outbox").fetchone()[0] == 0
            assert conn.execute("DELETE FROM auth.invitation_outbox RETURNING outbox_id").fetchall() == []
            if legacy_outbox:
                conn.execute("SELECT set_config('app.current_tenant_id', 'old-tenant', true)")
                assert conn.execute("SELECT raw_token FROM auth.invitation_outbox").fetchone()[0] == 'old-token'
    finally:
        drop_database(dbname)


def test_cross_tenant_invitation_acceptance_switches_to_invitation_tenant(invitation_security_case):
    """When a signed-in user has Tenant A active, accepting a token for Tenant B resolves Tenant B authoritatively."""
    data = invitation_security_case
    other_tenant = _create_unique_tenant("t_other_active")
    # Give the user a session currently active in `other_tenant` while the invitation belongs to `data["tenant"]`
    client, headers = _authenticated_client(data["user"], other_tenant)

    mismatched = client.post(
        "/api/invitations/accept",
        json={"token": data["invitation"]["raw_token"], "tenant_id": other_tenant},
        headers=headers,
    )
    assert mismatched.status_code == 400

    accepted = client.post(
        "/api/invitations/accept",
        json={"token": data["invitation"]["raw_token"]},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["status"] == "ACCEPTED"
    assert body["tenant_id"] == data["tenant"]
    assert body["case_id"] == data["case"]["case_id"]

    # Session active_tenant_id should now be switched to data["tenant"]
    intake_res = client.get(f"/api/cases/{data['case']['case_id']}/intake")
    assert intake_res.status_code == 200


def test_ui_assets_single_pass_substitution_and_static_endpoints():
    from backend.app.ui_assets import SafeHTML, load_css, load_js, load_template, render_template

    # Single-pass substitution: a placeholder string inside a replacement value must NOT be expanded
    rendered = render_template(
        "login.html",
        {
            "INFO_HTML": SafeHTML(""),
            "ERR_HTML": SafeHTML(""),
            "CSRF_TOKEN": "token-with-%%EMAIL_VALUE%%-inside",
            "EMAIL_VALUE": "injected@example.com<script>",
        },
    )
    assert "token-with-%%EMAIL_VALUE%%-inside" in rendered
    assert "injected@example.com&lt;script&gt;" in rendered
    assert "<script>" not in rendered

    for bad_name in ("../ui_assets.py", "/etc/passwd", "nonexistent.js", "sub/intake.js"):
        with pytest.raises((ValueError, FileNotFoundError)):
            load_js(bad_name)
        with pytest.raises((ValueError, FileNotFoundError)):
            load_css(bad_name)
        with pytest.raises((ValueError, FileNotFoundError)):
            load_template(bad_name)

    client = TestClient(app)
    for css_name in ("base.css", "documents.css", "document_reviews.css", "submission.css"):
        res = client.get(f"/static/css/{css_name}")
        assert res.status_code == 200
        assert res.headers["X-Content-Type-Options"] == "nosniff"
    for js_name in ("intake.js", "documents.js", "submission.js"):
        res = client.get(f"/static/js/{js_name}")
        assert res.status_code == 200
        assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get("/static/js/unknown.js").status_code == 404
    assert client.get("/static/css/unknown.css").status_code == 404


def test_extracted_static_js_files_execute_directly_in_node_vm():
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node, "Node is required to exercise extracted static JS modules"
    client = TestClient(app)

    intake_js = client.get("/static/js/intake.js").text
    documents_js = client.get("/static/js/documents.js").text
    submission_js = client.get("/static/js/submission.js").text

    harness = """
const vm = require('node:vm');

async function runTests() {
  // 1. Exercise intake.js directly via body.dataset
  let intakeCaptured = null;
  const intakeFields = [
    { type: 'text', value: '', getAttribute: k => k === 'data-step' ? 'personal_details' : 'first_name' },
    { type: 'number', value: '125000', getAttribute: k => k === 'data-step' ? 'financial_profile' : 'annual_income' },
    { type: 'checkbox', checked: true, value: 'true', getAttribute: k => k === 'data-step' ? 'preferences' : 'esg' }
  ];
  const revEl = { innerText: '1' };
  const btnEl = { disabled: false, innerText: 'Save Draft' };
  const intakeCtx = {
    document: {
      body: { dataset: { revision: '4', caseId: 'case-123', csrfToken: 'csrf-xyz' } },
      querySelectorAll: () => intakeFields,
      getElementById: id => id === 'case-revision' ? revEl : btnEl
    },
    fetch: async (url, opts) => {
      intakeCaptured = { url, opts: { ...opts, body: JSON.parse(opts.body) } };
      return { ok: true, status: 200, json: async () => ({ revision: 5 }) };
    },
    setTimeout: fn => fn(),
    alert: msg => { throw new Error(msg); }
  };
  vm.createContext(intakeCtx);
  vm.runInContext(INTAKE_JS, intakeCtx);
  await vm.runInContext('saveDraft()', intakeCtx);

  // 2. Exercise documents.js directly (size limit check + review reason validation)
  const listeners = {};
  const msgEl = { textContent: '' };
  const replEl = { textContent: '' };
  const catEl = { value: 'identity' };
  let currentFile = { name: 'big.pdf', size: 5242881, type: 'application/pdf' };
  const uploadForm = {
    addEventListener: (ev, fn) => { listeners.upload = fn; },
    querySelector: () => ({ disabled: false }),
    scrollIntoView: () => {}
  };
  const reviewForm = {
    dataset: { document: 'doc-1' },
    addEventListener: (ev, fn) => { listeners.review = fn; },
    querySelector: sel => sel === '[name=decision]' ? { value: 'ChangesRequested' } : sel === '[name=reason]' ? { value: '   ' } : { disabled: false }
  };
  const docsCtx = {
    encodeURIComponent,
    URLSearchParams,
    location: { reload: () => {} },
    document: {
      body: { dataset: { case: 'case-123', revision: '2', csrf: 'csrf-doc' } },
      querySelector: sel => {
        if (sel === '#upload') return uploadForm;
        if (sel === '#message') return msgEl;
        if (sel === '#reset') return { addEventListener: () => {} };
        if (sel === '#file') return { files: [currentFile] };
        if (sel === '#category') return catEl;
        if (sel === '#replacement') return replEl;
        return {};
      },
      querySelectorAll: sel => sel === '.document-review' ? [reviewForm] : []
    },
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) })
  };
  vm.createContext(docsCtx);
  vm.runInContext(DOCUMENTS_JS, docsCtx);
  await listeners.upload({ preventDefault: () => {} });
  const oversizeMsg = msgEl.textContent;
  await listeners.review({ preventDefault: () => {} });
  const missingReasonMsg = msgEl.textContent;

  // 3. Exercise submission.js directly (submit click)
  let submitCaptured = null;
  let submitClick = null;
  const subMsgEl = { textContent: '', scrollIntoView: () => {} };
  const subCtx = {
    encodeURIComponent,
    FormData: class {},
    location: { reload: () => {} },
    document: {
      body: { dataset: { case: 'case-999', revision: '7', csrf: 'csrf-sub' } },
      querySelector: sel => {
        if (sel === '#message') return subMsgEl;
        if (sel === '#submit') return { addEventListener: (ev, fn) => { submitClick = fn; } };
        return null;
      },
      querySelectorAll: () => []
    },
    fetch: async (url, opts) => {
      submitCaptured = { url, body: JSON.parse(opts.body), csrf: opts.headers['X-CSRF-Token'] };
      return { ok: true, status: 200, json: async () => ({ state: 'Submitted' }) };
    }
  };
  vm.createContext(subCtx);
  vm.runInContext(SUBMISSION_JS, subCtx);
  await submitClick({ target: { disabled: false } });

  console.log(JSON.stringify({ intakeCaptured, revText: revEl.innerText, oversizeMsg, missingReasonMsg, submitCaptured }));
}
runTests();
"""
    harness = (
        harness.replace("INTAKE_JS", json.dumps(intake_js))
        .replace("DOCUMENTS_JS", json.dumps(documents_js))
        .replace("SUBMISSION_JS", json.dumps(submission_js))
    )
    res = subprocess.run([node], input=harness, text=True, capture_output=True, check=True)
    out = json.loads(res.stdout)
    assert out["intakeCaptured"]["url"] == "/api/cases/case-123/intake"
    assert out["intakeCaptured"]["opts"]["body"]["expected_revision"] == 4
    assert out["intakeCaptured"]["opts"]["body"]["responses"] == [
        {"step_key": "personal_details", "field_key": "first_name", "field_value": None},
        {"step_key": "financial_profile", "field_key": "annual_income", "field_value": 125000},
        {"step_key": "preferences", "field_key": "esg", "field_value": True},
    ]
    assert out["revText"] == 5 or str(out["revText"]) == "5"
    assert out["oversizeMsg"] == "Choose a file no larger than 5 MiB."
    assert out["missingReasonMsg"] == "Enter a reason so the client knows what to replace."
    assert out["submitCaptured"] == {
        "url": "/api/cases/case-999/submit",
        "body": {"expected_revision": 7},
        "csrf": "csrf-sub",
    }
