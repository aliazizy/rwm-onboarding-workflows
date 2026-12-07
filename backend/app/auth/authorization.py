"""Case-level and engagement-level authorization using roles, assignments, and portal grants.

All functions execute inside a tenant-scoped transaction (where app.current_tenant_id
and app.current_user_id are set via SET LOCAL) and invoke the database-level
authorization functions owned by brades_command_owner.
"""
from typing import Any, Dict, List
import psycopg


class CaseAuthorizationError(Exception):
    """Raised when the signed-in actor is not permitted to access or act on a case/engagement."""

    def __init__(self, message: str = "Not authorized for the requested resource", code: str = "NOT_AUTHORIZED") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ResourceNotFoundError(Exception):
    """Raised when a case or engagement does not exist in the active tenant."""

    def __init__(self, message: str = "Resource not found", code: str = "NOT_FOUND") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _translate_db_error(exc: psycopg.Error) -> Exception:
    msg = str(exc)
    if "CASE_NOT_FOUND" in msg or "ENGAGEMENT_NOT_FOUND" in msg or exc.sqlstate == "P0002":
        return ResourceNotFoundError(message="Requested resource was not found", code="NOT_FOUND")
    if "SEPARATION_OF_DUTIES" in msg:
        return CaseAuthorizationError(
            message="Separation of duties prevents the assigned operator or reviewer from approving this case",
            code="SEPARATION_OF_DUTIES",
        )
    if "NO_REQUEST_CONTEXT" in msg:
        return CaseAuthorizationError(
            message="Missing user or tenant request context",
            code="NO_REQUEST_CONTEXT",
        )
    if "NOT_AUTHORIZED" in msg or exc.sqlstate == "42501":
        return CaseAuthorizationError(
            message="You do not have permission to perform this action on the requested resource",
            code="NOT_AUTHORIZED",
        )
    return exc


def authorize_case_access(
    conn: psycopg.Connection,
    case_id: str,
    action: str = "VIEW",
) -> Dict[str, Any]:
    """Verify that the transaction-local user is authorized for `action` on `case_id`."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT public.app_authorize_case_access(%s, %s);",
                (case_id, action),
            )
            row = cur.fetchone()
            if not row or not row[0]:
                raise CaseAuthorizationError()
            return dict(row[0])
    except psycopg.Error as exc:
        raise _translate_db_error(exc) from exc


def authorize_engagement_access(
    conn: psycopg.Connection,
    engagement_id: str,
    action: str = "VIEW",
) -> Dict[str, Any]:
    """Verify that the transaction-local user is authorized for `action` on `engagement_id`."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT public.app_authorize_engagement_access(%s, %s);",
                (engagement_id, action),
            )
            row = cur.fetchone()
            if not row or not row[0]:
                raise CaseAuthorizationError()
            return dict(row[0])
    except psycopg.Error as exc:
        raise _translate_db_error(exc) from exc


def list_authorized_cases(conn: psycopg.Connection) -> List[Dict[str, Any]]:
    """Return all onboarding cases in the active tenant that the signed-in user may view."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM public.app_list_authorized_cases();")
            columns = [desc[0] for desc in cur.description] if cur.description else []
            rows = cur.fetchall()
    except psycopg.Error as exc:
        raise _translate_db_error(exc) from exc

    results: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(zip(columns, r))
        results.append(
            {
                "case_id": item["case_id"],
                "party_id": item["party_id"],
                "party_display_name": item["party_display_name"],
                "party_type": item["party_type"],
                "engagement_id": item["engagement_id"],
                "engagement_name": item["engagement_name"],
                "industry_module": item["industry_module"],
                "engagement_status": item["engagement_status"],
                "workflow_id": item["workflow_id"],
                "workflow_version": item["workflow_version"],
                "case_state": item["case_state"],
                "case_revision": item["case_revision"],
                "is_assisted": bool(item["is_assisted"]),
                "is_intake_only": bool(item.get("is_intake_only", False)),
                "assigned_operator_id": item["assigned_operator_id"],
                "review_started_by": item["review_started_by"],
                "submitted_at": item["submitted_at"].isoformat() if item["submitted_at"] else None,
                "under_review_at": item["under_review_at"].isoformat() if item["under_review_at"] else None,
                "decided_at": item["decided_at"].isoformat() if item["decided_at"] else None,
                "created_at": item["created_at"].isoformat() if item["created_at"] else None,
                "updated_at": item["updated_at"].isoformat() if item["updated_at"] else None,
                "access_actor_type": item["access_actor_type"],
            }
        )
    return results


def list_authorized_engagements(conn: psycopg.Connection) -> List[Dict[str, Any]]:
    """Return all service engagements in the active tenant that the signed-in user may view."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT engagement_id, party_id, party_display_name, party_type,
                       industry_module, engagement_name, status,
                       assigned_adviser_id, assigned_paraplanner_id,
                       activated_at, created_at, access_actor_type
                  FROM public.app_list_authorized_engagements();
                """
            )
            rows = cur.fetchall()
    except psycopg.Error as exc:
        raise _translate_db_error(exc) from exc

    results: List[Dict[str, Any]] = []
    for r in rows:
        results.append(
            {
                "engagement_id": r[0],
                "party_id": r[1],
                "party_display_name": r[2],
                "party_type": r[3],
                "industry_module": r[4],
                "engagement_name": r[5],
                "status": r[6],
                "assigned_adviser_id": r[7],
                "assigned_paraplanner_id": r[8],
                "activated_at": r[9].isoformat() if r[9] else None,
                "created_at": r[10].isoformat() if r[10] else None,
                "access_actor_type": r[11],
            }
        )
    return results


def get_authorized_case_detail(
    conn: psycopg.Connection,
    case_id: str,
) -> Dict[str, Any]:
    """Authorize VIEW access on `case_id` and return its detailed state."""
    auth_meta = authorize_case_access(conn, case_id=case_id, action="VIEW")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.case_id, c.party_id, cp.display_name, cp.party_type,
                   c.engagement_id, se.engagement_name, se.industry_module, se.status,
                   c.workflow_id, c.workflow_version, c.case_state, c.case_revision,
                   c.snapshot_hash, c.is_assisted, c.assigned_operator_id, c.review_started_by,
                   c.submitted_at, c.under_review_at, c.decided_at, c.created_at, c.updated_at
              FROM public.onboarding_cases c
              JOIN public.service_engagements se
                ON se.tenant_id = c.tenant_id AND se.engagement_id = c.engagement_id
              JOIN public.client_parties cp
                ON cp.tenant_id = c.tenant_id AND cp.party_id = c.party_id
             WHERE c.case_id = %s;
            """,
            (case_id,),
        )
        row = cur.fetchone()
        if not row:
            raise ResourceNotFoundError(message="Case not found", code="NOT_FOUND")

        cur.execute(
            """
            SELECT step_key, field_key, field_value, is_invalidated_by_migration,
                   updated_by_user_id, updated_at
              FROM public.onboarding_responses
             WHERE case_id = %s
             ORDER BY step_key, field_key;
            """,
            (case_id,),
        )
        responses = [
            {
                "step_key": r[0],
                "field_key": r[1],
                "field_value": r[2],
                "is_invalidated_by_migration": bool(r[3]),
                "updated_by_user_id": r[4],
                "updated_at": r[5].isoformat() if r[5] else None,
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT cp.participant_id, pp.role_type, cp.is_required_kyc, cp.is_required_signer
              FROM public.case_participants cp
              JOIN public.party_participants pp
                ON pp.tenant_id = cp.tenant_id
               AND pp.party_id = cp.party_id
               AND pp.participant_id = cp.participant_id
             WHERE cp.case_id = %s
             ORDER BY cp.participant_id;
            """,
            (case_id,),
        )
        participants = [
            {
                "participant_id": r[0],
                "role_type": r[1],
                "is_required_kyc": bool(r[2]),
                "is_required_signer": bool(r[3]),
            }
            for r in cur.fetchall()
        ]

    # Compute allowed actions for this actor on this case
    allowed_actions = ["VIEW"]
    for candidate_action in (
        "EDIT_INTAKE",
        "SUBMIT",
        "BEGIN_REVIEW",
        "REQUEST_OVERRIDE",
        "DECIDE_OVERRIDE",
        "APPROVE",
        "VIEW_AUDIT",
    ):
        try:
            # Savepoint inside transaction so failed check does not abort outer transaction
            with conn.transaction():
                authorize_case_access(conn, case_id=case_id, action=candidate_action)
                allowed_actions.append(candidate_action)
        except (CaseAuthorizationError, ResourceNotFoundError):
            pass

    return {
        "case_id": row[0],
        "party_id": row[1],
        "party_display_name": row[2],
        "party_type": row[3],
        "engagement_id": row[4],
        "engagement_name": row[5],
        "industry_module": row[6],
        "engagement_status": row[7],
        "workflow_id": row[8],
        "workflow_version": row[9],
        "case_state": row[10],
        "case_revision": row[11],
        "snapshot_hash": row[12],
        "is_assisted": bool(row[13]),
        "assigned_operator_id": row[14],
        "review_started_by": row[15],
        "submitted_at": row[16].isoformat() if row[16] else None,
        "under_review_at": row[17].isoformat() if row[17] else None,
        "decided_at": row[18].isoformat() if row[18] else None,
        "created_at": row[19].isoformat() if row[19] else None,
        "updated_at": row[20].isoformat() if row[20] else None,
        "authorization": auth_meta,
        "allowed_actions": allowed_actions,
        "participants": participants,
        "responses": responses,
    }
