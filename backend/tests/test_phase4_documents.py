"""Integration coverage for the first Phase 4 document collection slice."""
import hashlib
from concurrent.futures import ThreadPoolExecutor
import psycopg
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.app.db.pools import pool_manager
from backend.app.invitations.service import accept_invitation
from backend.app.documents.service import upload_case_document

setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case
PDF = b"%PDF-1.4\nSynthetic evidence for automated tests\n%%EOF"


@pytest.fixture
def documents_case(invitation_security_case):
    d = invitation_security_case
    with pool_manager.tenant_transaction(d["user"], d["tenant"]) as conn:
        accept_invitation(conn, d["invitation"]["invitation_id"])
    client, headers = h._authenticated_client(d["user"], d["tenant"])
    staff, staff_headers = h._authenticated_client(d["staff"], d["tenant"])
    return d, client, headers, staff, staff_headers


def upload(client, headers, cid, revision, content=PDF, mime="application/pdf", name="identity.pdf", category="PROOF_OF_IDENTITY", predecessor=None):
    params = dict(expected_revision=revision, file_name=name, category=category)
    if predecessor:
        params["predecessor_id"] = predecessor
    return client.post(f"/api/cases/{cid}/documents", params=params, content=content,
                       headers={**headers, "Content-Type": mime})


def test_client_upload_staff_download_and_replacement_history(documents_case):
    d, client, headers, staff, _ = documents_case
    cid = d["case"]["case_id"]
    before = client.get(f"/api/cases/{cid}/documents").json()
    assert before["missing_categories"] == ["PROOF_OF_IDENTITY", "PROOF_OF_ADDRESS"]
    first = upload(client, headers, cid, before["revision"])
    assert first.status_code == 200, first.text
    first = first.json()
    assert first["sha256"] == hashlib.sha256(PDF).hexdigest()
    download = staff.get(f"/api/cases/{cid}/documents/{first['document_id']}/download")
    assert download.status_code == 200 and download.content == PDF
    assert download.headers["cache-control"] == "no-store"
    assert download.headers["content-disposition"].startswith("attachment;")
    second_content = PDF + b"\nUpdated evidence"
    second = upload(client, headers, cid, first["revision"], content=second_content, predecessor=first["document_id"])
    assert second.status_code == 200, second.text
    result = staff.get(f"/api/cases/{cid}/documents").json()
    assert len(result["documents"]) == 2
    old, new = result["documents"]
    assert old["is_superseded"] and not new["is_superseded"]
    assert new["predecessor_document_id"] == first["document_id"]
    assert new["document_family_id"] == old["document_family_id"]
    assert result["missing_categories"] == ["PROOF_OF_ADDRESS"]
    assert client.get(f"/api/cases/{cid}/documents/{first['document_id']}/download").content == PDF
    assert client.get(f"/api/cases/{cid}/documents/{new['document_id']}/download").content == second_content
    page = client.get(f"/documents/{cid}")
    assert page.status_code == 200 and "Replaced" in page.text
    assert "identity.pdf" in page.text
    with pool_manager.tenant_transaction(d["staff"], d["tenant"]) as conn:
        assert conn.execute("SELECT count(*) FROM case_transition_audits WHERE case_id=%s AND trigger_action='UPLOAD_DOCUMENT'", (cid,)).fetchone()[0] == 2
        assert conn.execute("SELECT verify_case_audit_chain(%s)", (cid,)).fetchone()[0]


@pytest.mark.parametrize("content,mime,name,category,status", [
    (b"", "application/pdf", "x.pdf", "PROOF_OF_IDENTITY", 422),
    (b"fake", "application/pdf", "x.pdf", "PROOF_OF_IDENTITY", 422),
    (PDF, "text/html", "x.html", "PROOF_OF_IDENTITY", 422),
    (PDF, "application/pdf", "../secret.pdf", "PROOF_OF_IDENTITY", 422),
    (PDF, "application/pdf", "x.pdf", "UNKNOWN", 422),
    (b"x" * (5 * 1024 * 1024 + 1), "application/pdf", "x.pdf", "PROOF_OF_IDENTITY", 413),
])
def test_invalid_uploads_do_not_change_revision_or_create_blobs(documents_case, content, mime, name, category, status):
    d, client, headers, _, _ = documents_case
    cid = d["case"]["case_id"]
    before = client.get(f"/api/cases/{cid}/documents").json()
    response = upload(client, headers, cid, before["revision"], content, mime, name, category)
    assert response.status_code == status, response.text
    after = client.get(f"/api/cases/{cid}/documents").json()
    assert before == after
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        assert conn.execute("SELECT count(*) FROM auth.case_document_content WHERE tenant_id=%s", (d["tenant"],)).fetchone()[0] == 0


def test_document_access_enforces_case_tenant_csrf_and_revocation(documents_case):
    d, client, headers, staff, _ = documents_case
    cid = d["case"]["case_id"]
    revision = client.get(f"/api/cases/{cid}/documents").json()["revision"]
    assert upload(client, {}, cid, revision).status_code == 403
    uploaded = upload(client, headers, cid, revision).json()
    other_cid = d["other_case"]["case_id"]
    assert client.get(f"/api/cases/{other_cid}/documents").status_code == 403
    assert client.get(f"/api/cases/{other_cid}/documents/{uploaded['document_id']}/download").status_code == 403
    assert upload(client, headers, other_cid, 0).status_code == 403
    # Another tenant and a view-only staff role cannot read or mutate this case.
    tid = h._create_unique_tenant("t_doc_other")
    uid = h._create_user(f"other.{tid}@example.test")
    h._create_staff_member(tid, uid, f"other.{tid}@example.test", ["CaseManager"])
    other, other_headers = h._authenticated_client(uid, tid)
    assert other.get(f"/api/cases/{cid}/documents").status_code in (403, 404)
    assert other.get(f"/api/cases/{cid}/documents/{uploaded['document_id']}/download").status_code in (403, 404)
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE portal_access_grants SET is_revoked=TRUE, revoked_at=now() WHERE tenant_id=%s AND user_id=%s", (d["tenant"], d["user"]))
    assert client.get(f"/api/cases/{cid}/documents/{uploaded['document_id']}/download").status_code == 403
    assert staff.get(f"/api/cases/{cid}/documents/{uploaded['document_id']}/download").status_code == 200


def test_document_upload_is_atomic_and_concurrent_edits_conflict(documents_case):
    d, client, headers, _, _ = documents_case
    cid = d["case"]["case_id"]
    revision = client.get(f"/api/cases/{cid}/documents").json()["revision"]
    with pytest.raises(RuntimeError, match="rollback"):
        with pool_manager.tenant_transaction(d["user"], d["tenant"]) as conn:
            upload_case_document(conn, cid, revision, "PROOF_OF_IDENTITY", "id.pdf", "application/pdf", PDF)
            raise RuntimeError("rollback")
    assert client.get(f"/api/cases/{cid}/documents").json()["documents"] == []
    def attempt(category):
        c, hd = h._authenticated_client(d["user"], d["tenant"])
        return upload(c, hd, cid, revision, category=category).status_code
    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(attempt, ["PROOF_OF_IDENTITY", "PROOF_OF_ADDRESS"])) == [200,409]
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        assert conn.execute("SELECT count(*) FROM auth.case_document_content WHERE tenant_id=%s", (d["tenant"],)).fetchone()[0] == 1


def test_documents_locked_after_submission_and_content_not_directly_accessible(documents_case):
    d, client, headers, _, _ = documents_case
    cid = d["case"]["case_id"]
    revision = client.get(f"/api/cases/{cid}/documents").json()["revision"]
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE onboarding_cases SET case_state='Submitted' WHERE case_id=%s", (cid,))
    assert upload(client, headers, cid, revision).status_code == 422
    page = client.get(f"/documents/{cid}")
    assert page.status_code == 200 and "<fieldset disabled>" in page.text
    with psycopg.connect(h.get_app_dsn(h._phase3_dbname)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM auth.case_document_content")
