"""Assigned-adviser decisions and correction requests, exercised through API and SQL."""
from concurrent.futures import ThreadPoolExecutor
import psycopg
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case, upload, PDF
from backend.app.db.pools import pool_manager
from backend.app.documents.service import review_case_document

setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case


def details(client, cid):
    response = client.get(f"/api/cases/{cid}/documents")
    assert response.status_code == 200, response.text
    return response.json()


def decide(client, headers, cid, docid, revision, decision="ChangesRequested", reason="Please provide a legible, current copy."):
    return client.post(f"/api/cases/{cid}/documents/{docid}/review", headers=headers,
        json={"expected_revision":revision,"decision":decision,"reason":reason})


@pytest.fixture
def review_case(documents_case):
    d, client, headers, staff, staff_headers = documents_case
    cid = d["case"]["case_id"]
    response = upload(client, headers, cid, details(client,cid)["revision"])
    assert response.status_code == 200, response.text
    return d, client, headers, staff, staff_headers, response.json()


def test_correction_visible_to_client_replacement_linked_and_new_version_reviewed(review_case):
    d, client, headers, staff, staff_headers, doc = review_case
    cid, docid = d["case"]["case_id"], doc["document_id"]
    assert staff.get('/api/document-reviews').json()['documents'][0]['document_id'] == docid
    assert staff.get('/document-reviews').status_code == 200
    decision = decide(staff, staff_headers, cid, docid, doc["revision"], reason="Please replace this with an unexpired ID.")
    assert decision.status_code == 200, decision.text
    decision = decision.json()
    view = details(client,cid)
    assert not view['can_review']
    assert view['documents'][0]['review']['reason'] == "Please replace this with an unexpired ID."
    assert view['documents'][0]['review_status'] == 'ChangesRequested'
    assert view['documents'][0]['review']['document_sha256'] == doc['sha256']
    assert 'PROOF_OF_IDENTITY' in view['outstanding_categories']
    page = client.get(f'/documents/{cid}')
    assert 'Please replace this with an unexpired ID.' in page.text
    assert 'class="document-review"' not in page.text
    assert decide(client, headers, cid, docid, view['revision'], 'Accepted', '').status_code == 403
    replacement = upload(client,headers,cid,view['revision'],predecessor=docid,content=PDF+b' replacement')
    assert replacement.status_code == 200, replacement.text
    replacement = replacement.json()
    view = details(client,cid)
    old,new = view['documents']
    assert old['is_superseded'] and old['review']['decision'] == 'ChangesRequested'
    assert old['review']['replacement_document_id'] == replacement['document_id']
    assert new['correction_request_id'] == decision['review_id']
    assert new['review'] is None and new['review_status'] == 'AwaitingReview'
    assert 'Replacement received' in client.get(f'/documents/{cid}').text
    pending = staff.get('/api/document-reviews').json()['documents']
    assert [x['document_id'] for x in pending] == [new['document_id']]
    accepted = decide(staff,staff_headers,cid,new['document_id'],view['revision'],'Accepted','Evidence checked.')
    assert accepted.status_code == 200, accepted.text
    view = details(client,cid)
    assert view['requirements'][0]['review_status'] == 'Accepted'
    assert view['outstanding_categories'] == ['PROOF_OF_ADDRESS']
    assert staff.get('/api/document-reviews').json()['documents'] == []
    # Even an accepted predecessor cannot confer acceptance on another file version.
    third = upload(client,headers,cid,view['revision'],predecessor=new['document_id'])
    assert third.status_code == 200, third.text
    assert details(client,cid)['documents'][-1]['review_status'] == 'AwaitingReview'
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        assert conn.execute("SELECT count(*) FROM case_transition_audits WHERE case_id=%s AND trigger_action='REVIEW_DOCUMENT'",(cid,)).fetchone()[0] == 2
        assert conn.execute('SELECT verify_case_audit_chain(%s)',(cid,)).fetchone()[0]


@pytest.mark.parametrize('actor', ['client','unassigned','admin','auditor','other_tenant'])
def test_only_assigned_adviser_with_operator_role_may_review(review_case, actor):
    d, client, headers, staff, staff_headers, doc = review_case
    cid = d['case']['case_id']
    if actor == 'client':
        attacker,hd = client,headers
    elif actor == 'unassigned':
        attacker,hd = h._authenticated_client(d['other_staff'],d['tenant'])
    else:
        tid = h._create_unique_tenant('t_review_other') if actor=='other_tenant' else d['tenant']
        email=f'{actor}.{tid}@example.test';uid=h._create_user(email)
        roles = ['TenantAdmin'] if actor=='admin' else ['Auditor'] if actor=='auditor' else ['CaseManager']
        mid=h._create_staff_member(tid,uid,email,roles)
        if actor in ('admin','auditor'):
            with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
                conn.execute('UPDATE service_engagements SET assigned_adviser_id=%s WHERE tenant_id=%s AND engagement_id=%s',(mid,tid,d['case']['engagement_id']))
        attacker,hd=h._authenticated_client(uid,tid)
    denied = decide(attacker,hd,cid,doc['document_id'],doc['revision'])
    assert denied.status_code in (403,404),denied.text
    if actor in ('client','admin','auditor'):
        assert attacker.get('/api/document-reviews').status_code == 403
    else:
        assert attacker.get('/api/document-reviews').json()['documents'] == []
    assert details(client,cid)['documents'][0]['review'] is None


@pytest.mark.parametrize('payload', [
    {'decision':'ChangesRequested','reason':'   '},
    {'decision':'ChangesRequested','reason':'\n\t'},
    {'decision':'Bogus','reason':'reason'},
    {'decision':'Accepted','reason':'x'*2001},
    {'decision':'Accepted','reason':42},
    {'decision':'Accepted','reason':'','expected_revision':True},
])
def test_review_validation_and_csrf_leave_no_decision(review_case,payload):
    d,client,_,staff,hd,doc=review_case;cid=d['case']['case_id']
    body={'expected_revision':doc['revision'],**payload}
    response=staff.post(f"/api/cases/{cid}/documents/{doc['document_id']}/review",headers=hd,json=body)
    assert response.status_code == 422,response.text
    assert decide(staff,{},cid,doc['document_id'],doc['revision']).status_code == 403
    view=details(client,cid)
    assert view['revision'] == doc['revision'] and view['reviews'] == []


def test_duplicate_and_superseded_decisions_rejected(review_case):
    d,client,ch,staff,sh,doc=review_case;cid=d['case']['case_id']
    first=decide(staff,sh,cid,doc['document_id'],doc['revision'],'Accepted','')
    assert first.status_code==200,first.text
    assert decide(staff,sh,cid,doc['document_id'],first.json()['revision']).status_code==409
    second=upload(client,ch,cid,first.json()['revision'],predecessor=doc['document_id']).json()
    assert decide(staff,sh,cid,doc['document_id'],second['revision']).status_code==409
    assert len(details(client,cid)['reviews'])==1
    assert decide(staff,sh,cid,'doc_missing',second['revision']).status_code==404


def test_concurrent_decisions_commit_once_and_rollback_is_atomic(review_case):
    d,client,_,_,_,doc=review_case;cid=d['case']['case_id']
    with pytest.raises(RuntimeError,match='rollback'):
        with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
            review_case_document(conn,cid,doc['document_id'],doc['revision'],'Accepted','')
            raise RuntimeError('rollback')
    assert details(client,cid)['reviews']==[]
    def attempt(decision):
        reviewer,hd=h._authenticated_client(d['staff'],d['tenant'])
        return decide(reviewer,hd,cid,doc['document_id'],doc['revision'],decision).status_code
    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(attempt,['Accepted','ChangesRequested'])) == [200,409]
    assert len(details(client,cid)['reviews'])==1
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        assert conn.execute("SELECT count(*) FROM case_transition_audits WHERE case_id=%s AND trigger_action='REVIEW_DOCUMENT'",(cid,)).fetchone()[0]==1


def test_reassignment_and_revoked_staff_take_effect_immediately(review_case):
    d,client,_,staff,sh,doc=review_case;cid=d['case']['case_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        other_mid=conn.execute('SELECT membership_id FROM staff_memberships WHERE tenant_id=%s AND user_id=%s',(d['tenant'],d['other_staff'])).fetchone()[0]
        conn.execute('UPDATE service_engagements SET assigned_adviser_id=%s WHERE tenant_id=%s AND engagement_id=%s',(other_mid,d['tenant'],d['case']['engagement_id']))
    assert decide(staff,sh,cid,doc['document_id'],doc['revision']).status_code==403
    assert staff.get('/api/document-reviews').json()['documents']==[]
    other,hd=h._authenticated_client(d['other_staff'],d['tenant'])
    assert other.get('/api/document-reviews').json()['documents'][0]['document_id']==doc['document_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE staff_memberships SET is_active=FALSE WHERE tenant_id=%s AND membership_id=%s',(d['tenant'],other_mid))
    assert decide(other,hd,cid,doc['document_id'],doc['revision']).status_code==403
    assert details(client,cid)['reviews']==[]


@pytest.mark.parametrize('case_state',['Submitted','UnderReview','Approved'])
def test_review_locked_after_case_submission(review_case,case_state):
    d,client,_,staff,hd,doc=review_case;cid=d['case']['case_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE onboarding_cases SET case_state=%s WHERE case_id=%s',(case_state,cid))
    response=decide(staff,hd,cid,doc['document_id'],doc['revision'])
    assert response.status_code==422,response.text
    assert staff.get('/api/document-reviews').json()['documents']==[]
    assert details(client,cid)['reviews']==[]


def test_sql_permissions_context_checks_and_revoked_client_history(review_case):
    d,client,_,staff,hd,doc=review_case;cid=d['case']['case_id']
    assert decide(staff,hd,cid,doc['document_id'],doc['revision']).status_code==200
    with psycopg.connect(h.get_app_dsn(h._phase3_dbname)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute('SELECT * FROM auth.case_document_reviews')
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute('SELECT public.cmd_review_case_document(%s,%s,%s,%s,%s)',(cid,doc['document_id'],doc['revision'],'Accepted',''))
    with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                review_case_document(conn,cid,doc['document_id'],doc['revision'],'Accepted','')
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE portal_access_grants SET is_revoked=TRUE,revoked_at=now() WHERE tenant_id=%s AND user_id=%s',(d['tenant'],d['user']))
    assert client.get(f'/api/cases/{cid}/documents').status_code==403


def test_upgrade_from_0007_preserves_files_and_requires_fresh_review(review_case):
    from alembic import command
    from backend.scripts.db import get_alembic_config,run_migrations
    d,client,_,staff,_,doc=review_case;cid=d['case']['case_id']
    command.downgrade(get_alembic_config(h._phase3_dbname),'0007')
    try:
        with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
            assert conn.execute('SELECT count(*) FROM auth.case_document_content WHERE tenant_id=%s AND document_id=%s',(d['tenant'],doc['document_id'])).fetchone()[0]==1
            assert conn.execute("SELECT to_regclass('auth.case_document_reviews')").fetchone()[0] is None
    finally:
        run_migrations(h._phase3_dbname,'head')
    view=details(client,cid)
    assert view['documents'][0]['review_status']=='AwaitingReview'
    assert staff.get('/api/document-reviews').json()['documents'][0]['document_id']==doc['document_id']



def test_upload_and_review_share_the_same_revision_lock(review_case):
    d,client,_,_,_,doc=review_case;cid=d['case']['case_id']
    def attempt(action):
        if action=='review':
            actor,hd=h._authenticated_client(d['staff'],d['tenant'])
            return decide(actor,hd,cid,doc['document_id'],doc['revision'],'Accepted','').status_code
        actor,hd=h._authenticated_client(d['user'],d['tenant'])
        return upload(actor,hd,cid,doc['revision'],predecessor=doc['document_id']).status_code
    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(attempt,['review','replace']))==[200,409]
    view=details(client,cid)
    assert view['revision']==doc['revision']+1
    assert len(view['documents'])+len(view['reviews'])==2


def test_client_correction_reason_is_rendered_as_text(review_case):
    d,client,_,staff,hd,doc=review_case;cid=d['case']['case_id']
    reason='<img src=x onerror="alert(1)"> Please upload a clearer copy.'
    assert decide(staff,hd,cid,doc['document_id'],doc['revision'],reason=reason).status_code==200
    page=client.get(f'/documents/{cid}')
    assert '&lt;img src=x onerror=' in page.text
    assert '<img src=x' not in page.text
    assert 'Changes requested' in page.text
