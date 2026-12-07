"""Formal review, correction cycles, permissions and atomic activation."""
from concurrent.futures import ThreadPoolExecutor
import psycopg
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case, upload
from backend.tests.test_phase4_document_reviews import decide
from backend.tests.test_submission_requirements import fill_intake, seed_checks, acknowledge, requirements
from backend.app.db.pools import pool_manager

setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def full_case(documents_case):
    d, client, ch, staff, sh = documents_case
    case = ok(staff.post('/api/cases', headers=sh, json={'party_name': 'Synthetic Full Review', 'first_name': 'Alice', 'last_name': 'A', 'email': d['email'], 'onboarding_mode': 'full'}))
    assert not case['is_intake_only']
    cid = case['case_id']
    inv = ok(staff.post(f'/api/cases/{cid}/invitations', headers=sh, json={'recipient_email': d['email']}))
    ok(client.post('/api/invitations/accept', headers=ch, json={'token': inv['raw_token']}))
    fill_intake(client, ch, cid, d['email'])
    for category in ['PROOF_OF_IDENTITY','PROOF_OF_ADDRESS']:
        doc = ok(upload(client,ch,cid,requirements(client,cid)['revision'], category=category))
        accepted = ok(decide(staff,sh,cid,doc['document_id'],doc['revision'],'Accepted','Synthetic evidence reviewed.'))
        ok(acknowledge(client,ch,cid,case['participant_id'],doc['document_id'],accepted['revision']))
    seed_checks({'tenant': d['tenant'], 'case': case})
    ok(client.post(f'/api/cases/{cid}/submit', headers=ch, json={'expected_revision': requirements(client,cid)['revision']}))
    actors = {}
    for label, roles in [('reviewer',['CaseManager']),('compliance',['ComplianceOfficer']),('other',['ComplianceOfficer']),('auditor',['Auditor'])]:
        email=f'{label}.{cid}@example.test'; uid=h._create_user(email); mid=h._create_staff_member(d['tenant'],uid,email,roles)
        actor, headers=h._authenticated_client(uid,d['tenant']); actors[label]=(uid,mid,actor,headers)
    return {'d':d,'case':case,'client':client,'ch':ch,'staff':staff,'sh':sh,'actors':actors}


def view(f):
    return ok(f['client'].get('/api/cases/'+f['case']['case_id']+'/review'))


def assign(f):
    cid=f['case']['case_id']; a=f['actors']
    return ok(f['staff'].post(f'/api/cases/{cid}/review-assignment',headers=f['sh'],json={'expected_revision':view(f)['revision'],'reviewer_id':a['reviewer'][1],'compliance_id':a['compliance'][1]}))


def begin(f):
    _,_,actor,headers=f['actors']['reviewer']
    return ok(actor.post('/api/cases/'+f['case']['case_id']+'/begin-review',headers=headers,json={'expected_revision':view(f)['revision']}))


def approve(f, label='compliance', **overrides):
    current=view(f); _,_,actor,headers=f['actors'][label]
    body={'expected_revision':current['revision'],'expected_snapshot_hash':current['snapshot_hash'],'notes':'Independent synthetic compliance sign-off.'};body.update(overrides)
    return actor.post('/api/cases/'+f['case']['case_id']+'/approve',headers=headers,json=body)


def test_full_correction_resubmission_and_atomic_activation(full_case):
    f=full_case; cid=f['case']['case_id'];assign(f);begin(f)
    _,_,reviewer,rh=f['actors']['reviewer']
    corrected=ok(reviewer.post(f'/api/cases/{cid}/corrections',headers=rh,json={'expected_revision':view(f)['revision'],'reason':'Please confirm your investment horizon.'}))
    assert corrected['state']=='ChangesRequested'
    current=view(f);assert current['history'][-1]['reason']=='Please confirm your investment horizon.'
    assert current['snapshot_hash'] is None and current['engagement_status']=='PENDING_ONBOARDING'
    assert f['client'].post(f'/api/cases/{cid}/submit',headers=f['ch'],json={'expected_revision':current['revision']}).status_code==422
    ok(f['client'].put(f'/api/cases/{cid}/intake',headers=f['ch'],json={'expected_revision':current['revision'],'responses':[{'step_key':'investment_objectives','field_key':'investment_horizon_years','field_value':8}]}))
    resub=ok(f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json={'expected_revision':view(f)['revision'],'response':'I confirmed the horizon as eight years.'}))
    assert resub['state']=='Submitted'
    begin(f)
    result=ok(approve(f));assert result['state']=='Approved' and result['engagement_status']=='ACTIVE'
    final=view(f);assert final['engagement_status']=='ACTIVE'
    assert [e['event_type'] for e in final['history']]==['Submitted','Assigned','ReviewStarted','ChangesRequested','Resubmitted','ReviewStarted','Approved']
    assert approve(f).status_code==422
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        assert conn.execute('SELECT count(*) FROM case_approvals WHERE tenant_id=%s AND case_id=%s',(f['d']['tenant'],cid)).fetchone()[0]==1
    with pool_manager.tenant_transaction(f['actors']['compliance'][0],f['d']['tenant']) as conn:
        assert conn.execute('SELECT verify_case_audit_chain(%s)',(cid,)).fetchone()[0]


def test_permissions_assignment_and_stale_snapshot(full_case):
    f=full_case;cid=f['case']['case_id'];a=f['actors'];current=view(f)
    payload={'expected_revision':current['revision'],'reviewer_id':a['reviewer'][1],'compliance_id':a['compliance'][1]}
    assert f['client'].post(f'/api/cases/{cid}/review-assignment',headers=f['ch'],json=payload).status_code==403
    _,_,auditor,ah=a['auditor'];assert auditor.post(f'/api/cases/{cid}/review-assignment',headers=ah,json=payload).status_code==403
    assert f['staff'].post(f'/api/cases/{cid}/review-assignment',json=payload).status_code==403
    assign(f)
    assert f['staff'].post(f'/api/cases/{cid}/begin-review',headers=f['sh'],json={'expected_revision':view(f)['revision']}).status_code==403
    begin(f)
    assert approve(f,'other').status_code==403
    assert approve(f,expected_snapshot_hash='0'*64).status_code==409
    assert approve(f,expected_revision=view(f)['revision']-1).status_code==409
    assert approve(f,notes=' ').status_code==422
    assert view(f)['engagement_status']=='PENDING_ONBOARDING'
    assert f['client'].post(f'/api/cases/{cid}/approve',headers=f['ch'],json={'expected_revision':view(f)['revision'],'expected_snapshot_hash':view(f)['snapshot_hash'],'notes':'Cannot approve'}).status_code==403


def test_direct_sql_cannot_bypass_permissions_or_private_commands(full_case):
    f=full_case;cid=f['case']['case_id'];assign(f);begin(f)
    with pool_manager.tenant_transaction(f['d']['user'],f['d']['tenant']) as conn:
        with pytest.raises(psycopg.Error):
            with conn.transaction():conn.execute('SELECT cmd_request_case_changes(%s,%s,%s)',(cid,view(f)['revision'],'Bypass'))
        with pytest.raises(psycopg.Error):
            with conn.transaction():conn.execute('SELECT cmd_approve_case_v9(%s,%s,%s,%s)',(cid,view(f)['revision'],view(f)['snapshot_hash'],'Bypass'))
        with pytest.raises(psycopg.Error):
            with conn.transaction():conn.execute('SELECT * FROM auth.case_review_events')
    with pool_manager.tenant_transaction(f['actors']['other'][0],f['d']['tenant']) as conn:
        with pytest.raises(psycopg.Error):
            with conn.transaction():conn.execute('SELECT cmd_approve_case(%s,%s,%s,%s)',(cid,view(f)['revision'],view(f)['snapshot_hash'],'Bypass'))


def test_reassignment_invalidates_review_and_old_reviewer(full_case):
    f=full_case;assign(f);begin(f);cid=f['case']['case_id'];old=view(f)
    uid=h._create_user(f'new.reviewer.{cid}@example.test');mid=h._create_staff_member(f['d']['tenant'],uid,f'new.reviewer.{cid}@example.test',['CaseManager'])
    ok(f['staff'].post(f'/api/cases/{cid}/review-assignment',headers=f['sh'],json={'expected_revision':old['revision'],'reviewer_id':mid,'compliance_id':f['actors']['compliance'][1]}))
    assert view(f)['state']=='Submitted' and view(f)['snapshot_hash'] is None
    assert approve(f,expected_revision=old['revision'],expected_snapshot_hash=old['snapshot_hash']).status_code==422
    _,_,actor,headers=f['actors']['reviewer']
    assert actor.post(f'/api/cases/{cid}/begin-review',headers=headers,json={'expected_revision':view(f)['revision']}).status_code==403


def test_concurrent_approval_has_one_decision_and_one_activation(full_case):
    f=full_case;assign(f);begin(f);snapshot=view(f)
    def run(_):
        uid,_,_,_=f['actors']['compliance'];actor,headers=h._authenticated_client(uid,f['d']['tenant'])
        return actor.post('/api/cases/'+f['case']['case_id']+'/approve',headers=headers,json={'expected_revision':snapshot['revision'],'expected_snapshot_hash':snapshot['snapshot_hash'],'notes':'Concurrent sign-off.'}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool: statuses=list(pool.map(run,range(2)))
    assert sorted(statuses)==[200,422]
    assert view(f)['engagement_status']=='ACTIVE'


def test_history_and_commands_are_isolated_from_other_clients_and_tenants(full_case):
    f=full_case;cid=f['case']['case_id']
    outsider=h._create_user(f'outsider.{cid}@example.test');h._create_staff_member(f['d']['tenant'],outsider,f'outsider.{cid}@example.test',['AdviserOperator'])
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET team_scope='ASSIGNED_ONLY' WHERE tenant_id=%s AND user_id=%s",(f['d']['tenant'],outsider))
    client,headers=h._authenticated_client(outsider,f['d']['tenant'])
    assert client.get(f'/api/cases/{cid}/review').status_code==403
    assert client.post(f'/api/cases/{cid}/corrections',headers=headers,json={'expected_revision':view(f)['revision'],'reason':'Forbidden'}).status_code==403
    other=h._create_unique_tenant('t_formal_other');u=h._create_user(f'other.{cid}@example.test');h._create_staff_member(other,u,f'other.{cid}@example.test',['TenantAdmin'])
    client,headers=h._authenticated_client(u,other)
    assert client.get(f'/api/cases/{cid}/review').status_code==404
    assert client.post(f'/api/cases/{cid}/corrections',headers=headers,json={'expected_revision':view(f)['revision'],'reason':'Forbidden'}).status_code==404


def test_invalid_assignments_and_previous_reviewer_cannot_approve(full_case):
    f=full_case;cid=f['case']['case_id'];a=f['actors'];path=f'/api/cases/{cid}/review-assignment'
    payload={'expected_revision':view(f)['revision'],'reviewer_id':a['reviewer'][1],'compliance_id':a['auditor'][1]}
    assert f['staff'].post(path,headers=f['sh'],json=payload).status_code==422
    payload['compliance_id']=a['compliance'][1];payload['reviewer_id']='missing'
    assert f['staff'].post(path,headers=f['sh'],json=payload).status_code==422
    assign(f);begin(f)
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['CaseManager','ComplianceOfficer'] WHERE tenant_id=%s AND membership_id=%s",(f['d']['tenant'],a['reviewer'][1]))
    payload={'expected_revision':view(f)['revision'],'reviewer_id':f['d']['membership'],'compliance_id':a['reviewer'][1]}
    assert f['staff'].post(path,headers=f['sh'],json=payload).status_code==403


def test_replaced_document_blocks_resubmission_until_review_and_new_ack(full_case):
    f=full_case;cid=f['case']['case_id'];assign(f);begin(f);_,_,reviewer,rh=f['actors']['reviewer']
    ok(reviewer.post(f'/api/cases/{cid}/corrections',headers=rh,json={'expected_revision':view(f)['revision'],'reason':'Please replace your proof of identity.'}))
    old=next(d for d in f['client'].get(f'/api/cases/{cid}/documents').json()['documents'] if d['category']=='PROOF_OF_IDENTITY')
    new=ok(upload(f['client'],f['ch'],cid,view(f)['revision'],predecessor=old['document_id']))
    response={'expected_revision':view(f)['revision'],'response':'Replacement uploaded.'}
    assert f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json=response).status_code==422
    accepted=ok(decide(f['staff'],f['sh'],cid,new['document_id'],view(f)['revision'],'Accepted','Replacement checked.'))
    ok(acknowledge(f['client'],f['ch'],cid,f['case']['participant_id'],new['document_id'],accepted['revision']))
    response['expected_revision']=view(f)['revision']
    assert ok(f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json=response))['state']=='Submitted'


def test_approval_revalidates_stricter_verification_and_keeps_engagement_inactive(full_case):
    f=full_case;cid=f['case']['case_id'];assign(f);begin(f);_,_,reviewer,rh=f['actors']['reviewer']
    ok(reviewer.post(f'/api/cases/{cid}/corrections',headers=rh,json={'expected_revision':view(f)['revision'],'reason':'Further verification review required.'}))
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(f['d']['tenant'],))
        conn.execute("UPDATE verification_checks SET status='NeedsReview' WHERE tenant_id=%s AND case_id=%s",(f['d']['tenant'],cid))
    ok(f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json={'expected_revision':view(f)['revision'],'response':'Ready for independent verification review.'}))
    begin(f)
    assert view(f)['approval_missing']
    assert approve(f).status_code==422
    assert view(f)['state']=='UnderReview' and view(f)['engagement_status']=='PENDING_ONBOARDING'


def test_review_commands_fail_closed_without_tenant_context(full_case):
    f=full_case;cid=f['case']['case_id']
    with psycopg.connect(h.get_app_dsn(h._phase3_dbname)) as conn:
        for sql,params in [('SELECT app_case_review_detail(%s)',(cid,)),('SELECT cmd_assign_case_review(%s,%s,%s,%s)',(cid,view(f)['revision'],f['actors']['reviewer'][1],f['actors']['compliance'][1]))]:
            with pytest.raises(psycopg.Error):
                with conn.transaction():conn.execute(sql,params)


def test_original_preparer_cannot_self_approve_after_operator_reassignment(full_case):
    f=full_case;cid=f['case']['case_id'];a=f['actors'];assign(f)
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['AdviserOperator','TenantAdmin','ComplianceOfficer'] WHERE tenant_id=%s AND user_id=%s",(f['d']['tenant'],f['d']['staff']))
        conn.execute('UPDATE onboarding_cases SET assigned_operator_id=%s WHERE tenant_id=%s AND case_id=%s',(a['reviewer'][1],f['d']['tenant'],cid))
        preparer=conn.execute('SELECT prepared_by_membership_id FROM onboarding_cases WHERE tenant_id=%s AND case_id=%s',(f['d']['tenant'],cid)).fetchone()[0]
        assert preparer==f['d']['membership']
    payload={'expected_revision':view(f)['revision'],'reviewer_id':a['reviewer'][1],'compliance_id':preparer}
    assert f['staff'].post(f'/api/cases/{cid}/review-assignment',headers=f['sh'],json=payload).status_code==403


def test_resubmission_requires_a_meaningful_response_and_current_revision(full_case):
    f=full_case;cid=f['case']['case_id'];assign(f);begin(f);_,_,actor,headers=f['actors']['reviewer']
    ok(actor.post(f'/api/cases/{cid}/corrections',headers=headers,json={'expected_revision':view(f)['revision'],'reason':'Please confirm details.'}))
    revision=view(f)['revision']
    for response in ['', ' ', '\n\t']:
        result=f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json={'expected_revision':revision,'response':response})
        assert result.status_code==422,result.text
    assert f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json={'expected_revision':revision-1,'response':'Confirmed.'}).status_code==409
    assert f['client'].post(f'/api/cases/{cid}/resubmit',headers=f['ch'],json={'expected_revision':True,'response':'Confirmed.'}).status_code==422
