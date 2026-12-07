"""Case document checklist and access using the pinned workflow requirements."""
from backend.app.auth.authorization import authorize_case_access, list_authorized_cases

MAX_FILE_BYTES = 5 * 1024 * 1024


def list_case_documents(conn, case_id):
    authorize_case_access(conn, case_id, "VIEW")
    row = conn.execute("""
        SELECT c.case_revision, c.case_state, w.required_documents
        FROM public.onboarding_cases c JOIN public.workflow_versions w
        ON w.tenant_id=c.tenant_id AND w.workflow_id=c.workflow_id AND w.version_number=c.workflow_version
        WHERE c.case_id=%s
    """, (case_id,)).fetchone()
    revision, state, required = row
    rows = conn.execute("""
        SELECT document_id, document_family_id, predecessor_document_id, doc_category,
               file_name, file_bytes, mime_type, sha256_hash, is_superseded, created_at
        FROM public.case_documents WHERE case_id=%s ORDER BY created_at, document_id
    """, (case_id,)).fetchall()
    keys = ["document_id", "document_family_id", "predecessor_document_id", "category",
            "file_name", "file_bytes", "mime_type", "sha256", "is_superseded", "created_at"]
    documents = [dict(zip(keys, values)) for values in rows]
    for document in documents:
        document["created_at"] = document["created_at"].isoformat()
    reviews = conn.execute("SELECT public.app_list_case_document_reviews(%s)", (case_id,)).fetchone()[0]
    by_document = {review["document_id"]: review for review in reviews}
    for document in documents:
        review = by_document.get(document["document_id"])
        document["review"] = review
        document["review_status"] = review["decision"] if review else "AwaitingReview"
        predecessor_review = by_document.get(document["predecessor_document_id"])
        document["correction_request_id"] = (
            predecessor_review["review_id"] if predecessor_review and predecessor_review["decision"] == "ChangesRequested" else None
        )
    can_review = conn.execute("SELECT public.app_can_review_case_documents(%s)", (case_id,)).fetchone()[0]
    requirements = []
    for item in required or []:
        category = item if isinstance(item, str) else item.get("doc_category")
        is_required = True if isinstance(item, str) else item.get("required", True)
        if category:
            present = any(d["category"] == category and not d["is_superseded"] for d in documents)
            current = next((d for d in documents if d["category"] == category and not d["is_superseded"]), None)
            requirements.append({"category": category, "required": is_required, "uploaded": present,
                                 "review_status": current["review_status"] if current else "Missing"})
    return {"case_id": case_id, "revision": revision, "state": state,
            "editable": state in ("Draft", "InProgress", "ChangesRequested"),
            "requirements": requirements, "documents": documents, "reviews": reviews,
            "can_review": bool(can_review and state in ("Draft", "InProgress", "ChangesRequested")),
            "outstanding_categories": [r["category"] for r in requirements if r["required"] and r["review_status"] != "Accepted"],
            "missing_categories": [r["category"] for r in requirements if r["required"] and not r["uploaded"]]}


def upload_case_document(conn, case_id, expected_revision, category, file_name, mime_type, content, predecessor_id=None):
    if not file_name or len(file_name) > 255 or any(c in file_name for c in "/\\") or any(ord(c) < 32 or ord(c) == 127 for c in file_name):
        raise ValueError("Use a file name without paths or control characters")
    from backend.app.config import get_settings
    from backend.app.documents.blob_storage import get_document_store
    azure = get_settings().DOCUMENT_STORAGE_BACKEND == "azure"
    # SQL runs first, acquiring the case lock and validating all permissions,
    # hashes, file signatures, categories, revisions and predecessor references.
    command = "cmd_prepare_azure_case_document" if azure else "cmd_upload_case_document"
    result = dict(conn.execute(
        f"SELECT public.{command}(%s,%s,%s,%s,%s,%s,%s)",
        (case_id, expected_revision, category, file_name, mime_type, content, predecessor_id)).fetchone()[0])
    if azure:
        # Exceptions propagate out of tenant_transaction, rolling back metadata,
        # supersession flags, revision and audit. Never fall back to postgres.
        key = result.pop("storage_key")
        get_document_store().put(key, content, mime_type)
    return result


def read_case_document(conn, case_id, document_id):
    import hashlib
    import hmac
    from backend.app.documents.blob_storage import get_document_store, DocumentStorageError
    # Authorize in PostgreSQL BEFORE any cloud access, including old versions.
    row = conn.execute("SELECT * FROM public.app_get_case_document_storage(%s,%s)",
                       (case_id, document_id)).fetchone()
    if row is None:
        return None
    name, mime, size, expected_hash, key, legacy_content = row
    if key.startswith("azure:"):
        payload = get_document_store().get(key, size)
    elif key.startswith("postgres:") and legacy_content is not None:
        payload = bytes(legacy_content)
    else:
        raise DocumentStorageError("Document payload is unavailable")
    if len(payload) != size or not hmac.compare_digest(hashlib.sha256(payload).hexdigest(), expected_hash):
        raise DocumentStorageError("Document integrity verification failed")
    return name, mime, payload




def review_case_document(conn, case_id, document_id, expected_revision, decision, reason=""):
    return dict(conn.execute("SELECT public.cmd_review_case_document(%s,%s,%s,%s,%s)",
        (case_id, document_id, expected_revision, decision, reason)).fetchone()[0])


def list_document_review_queue(conn):
    pending = []
    for case in list_authorized_cases(conn):
        case_id = case["case_id"]
        if not conn.execute("SELECT public.app_can_review_case_documents(%s)", (case_id,)).fetchone()[0]:
            continue
        detail = list_case_documents(conn, case_id)
        if not detail["can_review"]:
            continue
        for document in detail["documents"]:
            if not document["is_superseded"] and document["review"] is None:
                pending.append({"case_id": case_id, "client_name": case["party_display_name"],
                    "revision": detail["revision"], **document})
    return pending
