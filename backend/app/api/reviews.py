"""Formal case review commands and client-visible review history."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictInt
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.api.cases import _raise_http_for_auth_error

router = APIRouter(prefix="/api/cases", tags=["formal-review"])

class Assignment(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    reviewer_id: str = Field(min_length=1, max_length=36)
    compliance_id: str = Field(min_length=1, max_length=36)

class Correction(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)

class Resubmission(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    response: str = Field(min_length=1, max_length=2000)

@router.get("/{case_id}/review")
def review_detail(case_id: str, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        return ctx.conn.execute("SELECT public.app_case_review_detail(%s)", (case_id,)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.post("/{case_id}/review-assignment")
def assign_review(case_id: str, body: Assignment, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        return ctx.conn.execute("SELECT public.cmd_assign_case_review(%s,%s,%s,%s)",
            (case_id, body.expected_revision, body.reviewer_id, body.compliance_id)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.post("/{case_id}/corrections")
def request_changes(case_id: str, body: Correction, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        return ctx.conn.execute("SELECT public.cmd_request_case_changes(%s,%s,%s)",
            (case_id, body.expected_revision, body.reason)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.post("/{case_id}/resubmit")
def resubmit(case_id: str, body: Resubmission, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        return ctx.conn.execute("SELECT public.cmd_resubmit_case(%s,%s,%s)",
            (case_id, body.expected_revision, body.response)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)
