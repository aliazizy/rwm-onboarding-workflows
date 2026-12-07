"""Authenticated, bounded document uploads and private downloads."""
import html
import psycopg
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.api.cases import _raise_http_for_auth_error
from backend.app.documents.service import MAX_FILE_BYTES, read_case_document, list_case_documents, upload_case_document, review_case_document, list_document_review_queue
from backend.app.ui_assets import SafeHTML, render_template

router = APIRouter(tags=["documents"])


def document_error(exc):
    from backend.app.documents.blob_storage import DocumentStorageError
    if isinstance(exc, DocumentStorageError) or (isinstance(exc, psycopg.Error) and exc.sqlstate == "58030"):
        raise HTTPException(503, "Document storage is temporarily unavailable. Please retry.") from exc
    if isinstance(exc, psycopg.Error) and (exc.sqlstate == "P0002" or "CASE_NOT_FOUND" in str(exc)):
        raise HTTPException(404, "Case not found") from exc
    _raise_http_for_auth_error(exc)


async def read_upload(request: Request, ctx: TenantContext = Depends(require_tenant_context)) -> bytes:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_FILE_BYTES:
            raise HTTPException(413, "Files must be at most 5 MiB")
        content.extend(chunk)
    if not content:
        raise HTTPException(422, "Choose a nonempty file")
    return bytes(content)


@router.get("/api/cases/{case_id}/documents")
def get_documents(case_id: str, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        return list_case_documents(ctx.conn, case_id)
    except Exception as exc:
        document_error(exc)


@router.post("/api/cases/{case_id}/documents")
def upload_document(case_id: str, expected_revision: int, category: str, file_name: str,
                    request: Request, predecessor_id: str | None = None,
                    ctx: TenantContext = Depends(require_tenant_context), content: bytes = Depends(read_upload)):
    try:
        mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return upload_case_document(ctx.conn, case_id, expected_revision, category, file_name, mime, content, predecessor_id)
    except Exception as exc:
        document_error(exc)


@router.get("/api/cases/{case_id}/documents/{document_id}/download")
def download_document(case_id: str, document_id: str, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        row = read_case_document(ctx.conn, case_id, document_id)
        if row is None:
            raise HTTPException(404, "Document not found")
        name, mime, content = row
        return Response(bytes(content), media_type=mime, headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        })
    except HTTPException:
        raise
    except Exception as exc:
        document_error(exc)


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictInt = Field(ge=0)
    decision: Literal["Accepted", "ChangesRequested"]
    reason: StrictStr = Field(default="", max_length=2000)


@router.post("/api/cases/{case_id}/documents/{document_id}/review")
def review_document(case_id: str, document_id: str, payload: ReviewDecision,
                    ctx: TenantContext = Depends(require_tenant_context)):
    try:
        return review_case_document(ctx.conn, case_id, document_id, payload.expected_revision,
                                    payload.decision, payload.reason)
    except Exception as exc:
        document_error(exc)


def require_review_staff(ctx):
    if not ctx.staff_membership or not set(ctx.staff_membership.roles).intersection({"AdviserOperator", "CaseManager"}):
        raise HTTPException(403, "An adviser or case manager role is required")


@router.get("/api/document-reviews")
def review_queue(ctx: TenantContext = Depends(require_tenant_context)):
    require_review_staff(ctx)
    return {"documents": list_document_review_queue(ctx.conn)}


@router.get("/document-reviews", response_class=HTMLResponse)
def review_queue_screen(ctx: TenantContext = Depends(require_tenant_context)):
    require_review_staff(ctx)
    documents = list_document_review_queue(ctx.conn)
    rows = ''.join('<tr><td>' + html.escape(d["client_name"]) + '</td><td>' + html.escape(d["category"].replace('_',' ').title())
        + '</td><td>' + html.escape(d["file_name"]) + '</td><td><a class="btn btn-secondary" href="/documents/'
        + quote(d["case_id"],safe='') + '#doc-' + quote(d["document_id"],safe='') + '">Review document</a></td></tr>' for d in documents)
    if not rows:
        rows = '<tr><td colspan="4">No documents awaiting your review.</td></tr>'
    return HTMLResponse(
        render_template("document_reviews.html", {"ROWS": SafeHTML(rows)}),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/documents/{case_id}", response_class=HTMLResponse)
def document_screen(case_id: str, ctx: TenantContext = Depends(require_tenant_context)):
    try:
        data = list_case_documents(ctx.conn, case_id)
        # Obtain edit permission separately; view-only clients and auditors retain downloads.
        from backend.app.auth.authorization import authorize_case_access, CaseAuthorizationError
        try:
            # Use a savepoint so a denied SQL command does not abort the view transaction.
            with ctx.conn.transaction():
                authorize_case_access(ctx.conn, case_id, "EDIT_INTAKE")
            can_edit = data["editable"]
        except CaseAuthorizationError:
            can_edit = False
        rows = []
        for d in data["documents"]:
            link = "/api/cases/" + quote(case_id, safe="") + "/documents/" + quote(d["document_id"], safe="") + "/download"
            labels = {"AwaitingReview": "Uploaded · awaiting review", "Accepted": "Accepted", "ChangesRequested": "Replacement requested"}
            label = "Replaced" if d["is_superseded"] else labels[d["review_status"]]
            review = d["review"]
            if review:
                label += '<p>' + html.escape(labels[review["decision"]]) + ' · ' + html.escape(review["reviewer_name"]) + '</p>'
                label += '<p>' + html.escape(review["reviewed_at"]) + '</p>'
                if review["reason"]:
                    label += '<p class="review-reason">' + html.escape(review["reason"]) + '</p>'
                if review["decision"] == "ChangesRequested":
                    label += '<p>' + ('Replacement received' if review["replacement_document_id"] else 'Please replace this document using the reason above.') + '</p>'
            if d["correction_request_id"]:
                label += '<p>Replacement for a correction request · previous decision retained in history.</p>'
            replace = ('<button class="btn btn-secondary replace" data-id="' + html.escape(d["document_id"]) + '" data-category="' + html.escape(d["category"]) + '">Replace</button>') if can_edit and not d["is_superseded"] else ""
            review_form = ''
            if data["can_review"] and not d["is_superseded"] and review is None:
                review_form = '<form class="document-review" data-document="' + html.escape(d["document_id"]) + '"><label>Decision<select name="decision"><option value="Accepted">Accept evidence</option><option value="ChangesRequested">Request replacement</option></select></label><label>Reason (required for a replacement request)<textarea name="reason" maxlength="2000" rows="3"></textarea></label><button class="btn btn-primary" type="submit">Save decision</button></form>'
            rows.append('<tr id="doc-' + html.escape(d["document_id"]) + '"><td>'  + html.escape(d["category"].replace("_", " ").title()) + '</td><td><a href="' + link + '">' + html.escape(d["file_name"]) + '</a></td><td>' + label + '</td><td>' + replace + review_form + '</td></tr>')
        checklist = ''.join('<li>' + html.escape(r["category"].replace("_", " ").title()) + ': ' + ({'Accepted':'Accepted','ChangesRequested':'Replacement requested','AwaitingReview':'Awaiting review','Missing':'Missing'}.get(r['review_status'], r['review_status'])) + '</li>' for r in data["requirements"])
        options = ''.join('<option value="' + html.escape(r["category"]) + '">' + html.escape(r["category"].replace("_", " ").title()) + '</option>' for r in data["requirements"])
        corrections = ''.join('<li><strong>' + html.escape(d["file_name"]) + '</strong>: '
            + html.escape(d["review"]["reason"]) + ' <a href="#doc-' + html.escape(d["document_id"]) + '">View document and replace</a></li>'
            for d in data["documents"] if not d["is_superseded"] and d["review_status"] == "ChangesRequested")
        correction_section = '<section class="card"><h2>Changes requested</h2><ul>' + corrections + '</ul></section>' if corrections else ''
        disabled = '' if can_edit else ' disabled'
        review_queue_link = '<a class="btn btn-secondary" href="/document-reviews">Review queue</a>' if ctx.is_staff else ''
        return HTMLResponse(
            render_template(
                "documents.html",
                {
                    "CASE": case_id,
                    "CSRF": ctx.session.csrf_token,
                    "REV": str(data["revision"]),
                    "REVIEW_QUEUE_LINK": SafeHTML(review_queue_link),
                    "CHECKLIST": SafeHTML(checklist),
                    "ROWS": SafeHTML("".join(rows)),
                    "CORRECTIONS": SafeHTML(correction_section),
                    "OPTIONS": SafeHTML(options),
                    "DISABLED": SafeHTML(disabled),
                },
            ),
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:
        document_error(exc)
