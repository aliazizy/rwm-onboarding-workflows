"""Client-controlled, stateless prefill. Existing intake commands remain the save boundary."""
import json
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.auth.authorization import authorize_case_access
from backend.app.api.cases import _raise_http_for_auth_error
from backend.app.config import get_settings
from backend.app.intake.service import get_case_intake
from backend.app.intake.extraction import extract_suggestions

router = APIRouter(prefix="/api/cases/{case_id}/intake-assistant", tags=["intake-assistant"])
MAX_REQUEST = 36 * 1024 * 1024


def editable_intake(ctx, case_id):
    authorize_case_access(ctx.conn, case_id, "EDIT_INTAKE")
    intake = get_case_intake(ctx.conn, case_id)
    if intake["state"] not in ("Draft", "InProgress", "ChangesRequested"):
        raise HTTPException(409, detail={"code": "CASE_NOT_EDITABLE", "message": "This intake is read-only"})
    return intake


def enabled(settings):
    return bool(settings.INTAKE_AI_ENABLED and settings.AI_API_KEY and settings.AI_MODEL and urlsplit(settings.AI_BASE_URL).scheme == "https")


@router.get("")
def availability(case_id: str, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers["Cache-Control"] = "no-store"
    try:
        editable_intake(ctx, case_id)
        settings = get_settings()
        return {"enabled": enabled(settings), "provider": urlsplit(settings.AI_BASE_URL).hostname, "max_files": 5, "max_file_mb": 5}
    except HTTPException:
        raise
    except Exception as exc:
        _raise_http_for_auth_error(exc)


def require_upload_csrf_header(request: Request):
    # Do not allow the shared CSRF fallback to buffer a large upload body.
    if not request.headers.get(get_settings().CSRF_HEADER_NAME):
        raise HTTPException(403, detail={"code": "CSRF_VALIDATION_FAILED", "message": "A CSRF header is required"})


@router.post("", dependencies=[Depends(require_upload_csrf_header)])
async def suggest(case_id: str, request: Request, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers["Cache-Control"] = "no-store"
    try:
        intake = editable_intake(ctx, case_id)
        settings = get_settings()
        if not enabled(settings):
            raise HTTPException(503, detail={"code": "AI_UNAVAILABLE", "message": "Document assistance is not configured. You can continue manually."})
        size = 0; chunks = []
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_REQUEST:
                raise HTTPException(413, detail="Upload request is too large")
            chunks.append(chunk)
        try:
            body = json.loads(b"".join(chunks))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("Invalid upload request") from None
        if not isinstance(body, dict) or body.get("consent") is not True:
            raise ValueError("Confirm that these documents may be processed by the configured AI provider")
        if type(body.get("expected_revision")) is not int or body["expected_revision"] != intake["revision"]:
            raise HTTPException(409, detail={"code": "CONFLICT", "message": "Reload the latest intake before extracting suggestions"})
        try:
            suggestions = await run_in_threadpool(extract_suggestions, body.get("files"), intake["schema"], settings)
        except (httpx.HTTPError, KeyError, IndexError, TypeError):
            raise HTTPException(502, detail={"code": "EXTRACTION_FAILED", "message": "The AI provider could not complete extraction. Retry or continue manually."}) from None
        # No database writes: accepted answers use the normal guarded draft save.
        return {"revision": intake["revision"], "suggestions": suggestions, "model": settings.AI_MODEL, "persisted": False}
    except HTTPException:
        raise
    except Exception as exc:
        _raise_http_for_auth_error(exc)
