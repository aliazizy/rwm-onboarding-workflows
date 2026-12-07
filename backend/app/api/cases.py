"""Tenant-scoped engagement and onboarding case endpoints with case-level authorization."""
from dataclasses import asdict
from typing import Any, Dict, Optional
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, status

from backend.app.auth.authorization import (
    CaseAuthorizationError,
    ResourceNotFoundError,
    authorize_case_access,
    authorize_engagement_access,
    get_authorized_case_detail,
    list_authorized_cases,
    list_authorized_engagements,
)
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.cases.service import create_onboarding_case
from backend.app.config import get_settings
from backend.app.intake.service import get_case_intake, save_intake_draft
from backend.app.invitations.service import (
    issue_client_invitation,
    list_case_invitations,
    revoke_invitation,
)
from backend.app.outbox.service import local_outbox

router = APIRouter(prefix="/api", tags=["cases"])


async def _parse_command_body(request: Request) -> Dict[str, Any]:
    if "application/json" in request.headers.get("content-type", ""):
        return await request.json()
    return {}


def _raise_http_for_auth_error(exc: Exception) -> None:
    if isinstance(exc, ResourceNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    if isinstance(exc, CaseAuthorizationError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "VALIDATION_ERROR", "message": str(exc)},
        ) from exc
    if isinstance(exc, psycopg.Error):
        msg = str(exc)
        if "CASE_NOT_FOUND" in msg or exc.sqlstate == "P0002":
            raise HTTPException(404, detail={"code": "NOT_FOUND", "message": "Requested case was not found"}) from exc
        if "INTAKE_ONLY_CASE" in msg:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "INTAKE_ONLY_CASE", "message": "Intake-only cases cannot activate service engagements"},
            ) from exc
        if "STALE_REVISION" in msg or "SNAPSHOT_MISMATCH" in msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "CONFLICT", "message": "Case revision or snapshot is stale"},
            ) from exc
        if "MISSING_REQUIREMENTS" in msg:
            primary=exc.diag.message_primary or msg.splitlines()[0]
            missing=primary.partition('MISSING_REQUIREMENTS: ')[2].split(', ')
            raise HTTPException(422,detail={"code":"MISSING_REQUIREMENTS","message":"Complete the submission checklist before submitting.","missing":missing}) from exc
        if "INVALID_CASE_STATE" in msg or "CASE_NOT_EDITABLE" in msg or "INVALID_INPUT" in msg:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "VALIDATION_ERROR", "message": msg.splitlines()[0]},
            ) from exc
        if "SEPARATION_OF_DUTIES" in msg or "NOT_AUTHORIZED" in msg or exc.sqlstate == "42501":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "NOT_AUTHORIZED", "message": "Operation not permitted"},
            ) from exc
    raise exc


@router.get("/tenant/context")
def get_tenant_context_endpoint(
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """Return active transaction-local database context and resolved tenant permissions."""
    with ctx.conn.cursor() as cur:
        cur.execute(
            """
            SELECT NULLIF(current_setting('app.current_tenant_id', true), ''),
                   NULLIF(current_setting('app.current_user_id', true), ''),
                   t.tenant_id, t.legal_name, t.trade_name, t.jurisdiction_code,
                   t.status, t.branding_config
              FROM public.tenants t;
            """
        )
        row = cur.fetchone()

    if not row:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "TENANT_NOT_VISIBLE", "message": "Active tenant is not visible under RLS"},
        )

    return {
        "db_context": {
            "current_tenant_id": row[0],
            "current_user_id": row[1],
        },
        "tenant": {
            "tenant_id": row[2],
            "legal_name": row[3],
            "trade_name": row[4],
            "jurisdiction_code": row[5],
            "status": row[6],
            "branding_config": row[7] or {},
        },
        "staff_membership": asdict(ctx.staff_membership) if ctx.staff_membership else None,
        "portal_grants": [asdict(g) for g in ctx.portal_grants],
    }


@router.get("/engagements")
def list_engagements_endpoint(
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    try:
        engagements = list_authorized_engagements(ctx.conn)
        return {
            "tenant_id": ctx.tenant_id,
            "engagements": engagements,
        }
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.get("/engagements/{engagement_id}")
def get_engagement_endpoint(
    engagement_id: str,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    try:
        auth_meta = authorize_engagement_access(ctx.conn, engagement_id=engagement_id, action="VIEW")
        with ctx.conn.cursor() as cur:
            cur.execute(
                """
                SELECT se.engagement_id, se.party_id, cp.display_name, cp.party_type,
                       se.industry_module, se.engagement_name, se.status,
                       se.assigned_adviser_id, se.assigned_paraplanner_id,
                       se.activated_at, se.created_at
                  FROM public.service_engagements se
                  JOIN public.client_parties cp
                    ON cp.tenant_id = se.tenant_id AND cp.party_id = se.party_id
                 WHERE se.engagement_id = %s;
                """,
                (engagement_id,),
            )
            row = cur.fetchone()
        if not row:
            raise ResourceNotFoundError(message="Engagement not found", code="NOT_FOUND")
        return {
            "engagement_id": row[0],
            "party_id": row[1],
            "party_display_name": row[2],
            "party_type": row[3],
            "industry_module": row[4],
            "engagement_name": row[5],
            "status": row[6],
            "assigned_adviser_id": row[7],
            "assigned_paraplanner_id": row[8],
            "activated_at": row[9].isoformat() if row[9] else None,
            "created_at": row[10].isoformat() if row[10] else None,
            "authorization": auth_meta,
        }
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.get("/cases")
def list_cases_endpoint(
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    try:
        cases = list_authorized_cases(ctx.conn)
        return {
            "tenant_id": ctx.tenant_id,
            "cases": cases,
        }
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.get("/cases/{case_id}")
def get_case_detail_endpoint(
    case_id: str,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    try:
        return get_authorized_case_detail(ctx.conn, case_id=case_id)
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post("/cases/{case_id}/submit")
def submit_case_endpoint(
    case_id: str,
    request: Request,
    body: Dict[str, Any] = Depends(_parse_command_body),
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    expected_revision = body.get("expected_revision")
    if type(expected_revision) is not int:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "expected_revision (int) is required"},
        )
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="SUBMIT")
        with ctx.conn.cursor() as cur:
            cur.execute(
                "SELECT public.cmd_submit_case(%s, %s);",
                (case_id, expected_revision),
            )
            result = cur.fetchone()[0]
        return dict(result)
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post("/cases/{case_id}/begin-review")
def begin_review_endpoint(
    case_id: str,
    request: Request,
    body: Dict[str, Any] = Depends(_parse_command_body),
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    expected_revision = body.get("expected_revision")
    if type(expected_revision) is not int:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "expected_revision (int) is required"},
        )
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="BEGIN_REVIEW")
        with ctx.conn.cursor() as cur:
            cur.execute(
                "SELECT public.cmd_begin_review(%s, %s);",
                (case_id, expected_revision),
            )
            result = cur.fetchone()[0]
        return dict(result)
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post("/cases/{case_id}/approve")
def approve_case_endpoint(
    case_id: str,
    request: Request,
    body: Dict[str, Any] = Depends(_parse_command_body),
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    expected_revision = body.get("expected_revision")
    expected_snapshot_hash = body.get("expected_snapshot_hash")
    notes = body.get("notes") or ""
    if type(expected_revision) is not int or not expected_snapshot_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_INPUT",
                "message": "expected_revision (int) and expected_snapshot_hash are required",
            },
        )
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="APPROVE")
        with ctx.conn.cursor() as cur:
            cur.execute(
                "SELECT public.cmd_approve_case(%s, %s, %s, %s);",
                (case_id, expected_revision, str(expected_snapshot_hash), str(notes)),
            )
            result = cur.fetchone()[0]
        return dict(result)
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post("/cases")
def create_case_endpoint(
    body: Dict[str, Any],
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """Create a new client party, engagement, and onboarding case (staff only)."""
    if not ctx.staff_membership:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "NOT_AUTHORIZED", "message": "Only staff members can create onboarding cases"},
        )
    party_name = body.get("party_name") or body.get("display_name")
    first_name = body.get("first_name")
    last_name = body.get("last_name")
    email = body.get("email")
    onboarding_mode = body.get("onboarding_mode", "intake")
    if onboarding_mode not in ("intake", "full"):
        raise HTTPException(422, detail={"code": "VALIDATION_ERROR", "message": "Choose intake or full onboarding"})
    if onboarding_mode == "full" and not set(ctx.staff_membership.roles).intersection({"CaseManager", "TenantAdmin"}):
        raise HTTPException(403, detail={"code": "NOT_AUTHORIZED", "message": "Only a case manager or administrator may create activation-eligible cases"})
    raw_intake_only = body.get("is_intake_only")
    is_intake_only = None if raw_intake_only is None else bool(raw_intake_only)

    if not party_name or not first_name or not last_name or not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "party_name, first_name, last_name, and email are required"},
        )

    try:
        case = create_onboarding_case(
            conn=ctx.conn,
            party_name=party_name,
            first_name=first_name,
            last_name=last_name,
            email=email,
            is_intake_only=is_intake_only,
            onboarding_mode=onboarding_mode,
            assigned_operator_id=body.get("assigned_operator_id") or ctx.staff_membership.membership_id,
            adviser_id=body.get("adviser_id") or ctx.staff_membership.membership_id,
        )
        return case
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post("/cases/{case_id}/invitations")
def issue_invitation_endpoint(
    case_id: str,
    body: Dict[str, Any],
    request: Request,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """Issue a duplicate-safe, expiring invitation to a client case and dispatch to local outbox."""
    recipient_email = body.get("recipient_email")
    if not recipient_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "recipient_email is required"},
        )
    try:
        authorization = authorize_case_access(ctx.conn, case_id=case_id, action="EDIT_INTAKE")
        if authorization.get("actor_type") != "STAFF":
            raise CaseAuthorizationError("Only authorized staff can issue invitations")
        base_url = get_settings().PUBLIC_APP_URL or str(request.base_url).rstrip("/")
        inv = issue_client_invitation(
            conn=ctx.conn,
            case_id=case_id,
            recipient_email=recipient_email,
            expires_in_days=int(body.get("expires_in_days", 7)),
            base_url=base_url,
            reissue=bool(body.get("reissue", False)),
        )
        return inv
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.get("/cases/{case_id}/invitations")
def list_case_invitations_endpoint(
    case_id: str,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """List all invitations issued for a case."""
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="VIEW")
        invitations = list_case_invitations(ctx.conn, case_id=case_id)
        return {"case_id": case_id, "invitations": invitations}
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post("/cases/{case_id}/invitations/{invitation_id}/revoke")
def revoke_invitation_endpoint(
    case_id: str,
    invitation_id: str,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """Revoke an active invitation (staff only)."""
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="EDIT_INTAKE")
        result = revoke_invitation(ctx.conn, invitation_id=invitation_id)
        return result
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.get("/cases/{case_id}/intake")
def get_case_intake_endpoint(
    case_id: str,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """Retrieve the wealth intake schema, saved responses, and progress."""
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="VIEW")
        return get_case_intake(ctx.conn, case_id=case_id)
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.put("/cases/{case_id}/intake")
def save_case_intake_endpoint(
    case_id: str,
    body: Dict[str, Any],
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """Save an incomplete or complete intake form draft with validation and revision protection."""
    expected_revision = body.get("expected_revision")
    responses = body.get("responses")
    if not isinstance(expected_revision, int) or responses is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INPUT", "message": "expected_revision (int) and responses (list) are required"},
        )
    try:
        authorize_case_access(ctx.conn, case_id=case_id, action="EDIT_INTAKE")
        result = save_intake_draft(
            conn=ctx.conn,
            case_id=case_id,
            expected_revision=expected_revision,
            responses=responses,
        )
        return result
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.get("/outbox")
def list_outbox_endpoint(
    recipient_email: Optional[str] = None,
    case_id: Optional[str] = None,
    ctx: TenantContext = Depends(require_tenant_context),
) -> Dict[str, Any]:
    """List dispatched messages in the private local outbox for the active tenant."""
    if not ctx.is_staff:
        raise HTTPException(status_code=403, detail={"code": "NOT_AUTHORIZED", "message": "Only authorized staff can read the outbox"})
    try:
        if case_id:
            authorization = authorize_case_access(ctx.conn, case_id, action="VIEW")
            if authorization.get("actor_type") != "STAFF":
                raise CaseAuthorizationError()
            allowed_case_ids = {case_id}
        else:
            allowed_case_ids = {
                case["case_id"] for case in list_authorized_cases(ctx.conn)
                if case["access_actor_type"] == "STAFF"
            }
        messages = [
            message for message in local_outbox.list_messages(
                tenant_id=ctx.tenant_id,
                recipient_email=recipient_email,
                case_id=case_id,
                conn=ctx.conn,
            ) if message["case_id"] in allowed_case_ids
        ]
        return {"tenant_id": ctx.tenant_id, "messages": messages}
    except Exception as exc:
        _raise_http_for_auth_error(exc)
