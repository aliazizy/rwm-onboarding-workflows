"""End-to-end participant, acknowledgement, and complete submission validation."""
from concurrent.futures import ThreadPoolExecutor
import json
import psycopg
from psycopg.types.json import Jsonb
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case,upload,PDF
from backend.tests.test_phase4_document_reviews import decide
from backend.app.db.pools import pool_manager

setup_test_pools=h.setup_test_pools
invitation_security_case=h.invitation_security_case


def requirements(client,cid):
    r=client.get(f'/api/cases/{cid}/submission-requirements')
    assert r.status_code==200,r.text
    return r.json()

def acknowledge(client,hd,cid,pid,doc,revision,name='Alice A',ack=True):
    return client.post(f'/api/cases/{cid}/participants/{pid}/acknowledgements/{doc}',headers=hd,
        json={'expected_revision':revision,'typed_name':name,'acknowledged':ack})

def add(staff,hd,cid,revision,email='joint.person@example.test',role='JOINT_MEMBER'):
    return staff.post(f'/api/cases/{cid}/participants',headers=hd,json={'expected_revision':revision,
        'first_name':'Joint','last_name':'Person','email':email,'role':role})

def fill_intake(client,hd,cid,email):
    data=client.get(f'/api/cases/{cid}/intake').json();answers=[]
    for step in data['schema']['steps']:
        for field in step['fields']:
            key=field['field_key'];kind=field['type']
            if field.get('options'):value=field['options'][0]
            elif kind=='boolean':value=False
            elif kind=='date':value='1980-01-01'
            elif kind=='email':value=email
            elif kind=='integer':value=5
            elif kind=='number':value=100000
            elif field.get('max_length')==2:value='GB'
            else:value='Synthetic data'
            answers.append({'step_key':step['step_key'],'field_key':key,'field_value':value})
    r=client.put(f'/api/cases/{cid}/intake',headers=hd,json={'expected_revision':data['revision'],'responses':answers})
    assert r.status_code==200,r.text

def seed_checks(d):
    """Admin-only synthetic fixtures; no runtime endpoint can set passed checks."""
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        participants=conn.execute('SELECT participant_id FROM case_participants WHERE tenant_id=%s AND case_id=%s',(d['tenant'],d['case']['case_id'])).fetchall()
        for (pid,) in participants:
            for check in ['BIOMETRIC_IDENTITY','SANCTIONS_SCREENING']:
                conn.execute("""INSERT INTO verification_checks(tenant_id,check_id,case_id,participant_id,check_type,status,provider_name)
                    VALUES(%s,%s,%s,%s,%s,'Passed','SYNTHETIC_TEST')""",
                    (d['tenant'],'chk_'+h.secrets.token_hex(12),d['case']['case_id'],pid,check))

@pytest.fixture
def ready_case(documents_case):
    d,c,ch,s,sh=documents_case;cid=d['case']['case_id']
    fill_intake(c,ch,cid,d['email'])
    for category in ['PROOF_OF_IDENTITY','PROOF_OF_ADDRESS']:
        v=requirements(c,cid)
        doc=upload(c,ch,cid,v['revision'],category=category).json()
        accepted=decide(s,sh,cid,doc['document_id'],doc['revision'],'Accepted','Synthetic evidence checked.')
        assert accepted.status_code==200,accepted.text
        ack=acknowledge(c,ch,cid,d['case']['participant_id'],doc['document_id'],accepted.json()['revision'])
        assert ack.status_code==200,ack.text
    seed_checks(d)
    assert requirements(c,cid)['ready'],requirements(c,cid)
    return d,c,ch,s,sh


def test_complete_case_submits_atomically_and_freezes_evidence(ready_case):
    d,c,ch,s,sh=ready_case;cid=d['case']['case_id'];before=requirements(c,cid)
    result=c.post(f'/api/cases/{cid}/submit',headers=ch,json={'expected_revision':before['revision']})
    assert result.status_code==200,result.text
    assert result.json()['state']=='Submitted'
    assert requirements(c,cid)['state']=='Submitted'
    assert c.get(f'/submission/{cid}').status_code==200
    assert '<fieldset disabled' in c.get(f'/intake/{cid}').text
    assert add(s,sh,cid,result.json()['revision']).status_code==422
    doc=c.get(f'/api/cases/{cid}/documents').json()['documents'][0]
    assert acknowledge(c,ch,cid,d['case']['participant_id'],doc['document_id'],result.json()['revision']).status_code==422
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        row=conn.execute('SELECT snapshot_hash FROM onboarding_cases WHERE case_id=%s',(cid,)).fetchone()
        assert len(row[0])==64
        assert conn.execute('SELECT status FROM service_engagements WHERE tenant_id=%s AND engagement_id=%s',(d['tenant'],d['case']['engagement_id'])).fetchone()[0]=='PENDING_ONBOARDING'
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        assert conn.execute('SELECT verify_case_audit_chain(%s)',(cid,)).fetchone()[0]


def test_incomplete_checklist_blocks_api_and_direct_sql_submission(documents_case):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id'];view=requirements(c,cid)
    assert not view['ready']
    assert any(x.startswith('FIELD_INVALID:') for x in view['missing'])
    assert any(x.startswith('CHECK_MISSING:') for x in view['missing'])
    assert any(x.startswith('DOCUMENT_MISSING:') for x in view['missing'])
    assert any(x.startswith('SIGNATURE_MISSING:') for x in view['missing'])
    assert c.post(f'/api/cases/{cid}/submit',headers=ch,json={'expected_revision':view['revision']}).status_code==422
    with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
        with pytest.raises(psycopg.Error,match='MISSING_REQUIREMENTS'):
            with conn.transaction():conn.execute('SELECT cmd_submit_case(%s,%s)',(cid,view['revision']))
    assert requirements(c,cid)['revision']==view['revision']


@pytest.mark.parametrize('ref,value',[('personal_details.first_name',None),('personal_details.last_name',''),('personal_details.last_name','\n\t'),
 ('financial_profile.annual_income',True),('financial_profile.annual_income',-1),
 ('investment_objectives.risk_tolerance','Invalid'),('personal_details.date_of_birth','2050-01-01'),
 ('contact_info.primary_email','bad-email'),('investment_objectives.investment_horizon_years',2.5)])
def test_submit_revalidates_pinned_field_types_and_constraints(ready_case,ref,value):
    d,c,ch,_,_=ready_case;cid=d['case']['case_id'];step,field=ref.split('.')
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        conn.execute('UPDATE onboarding_responses SET field_value=%s WHERE tenant_id=%s AND case_id=%s AND step_key=%s AND field_key=%s',(Jsonb(value),d['tenant'],cid,step,field))
    view=requirements(c,cid)
    assert not view['ready'] and any(ref in item for item in view['missing'])
    assert c.post(f'/api/cases/{cid}/submit',headers=ch,json={'expected_revision':view['revision']}).status_code==422


def test_verification_and_review_requirements_cannot_be_skipped(ready_case):
    d,c,ch,_,_=ready_case;cid=d['case']['case_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        conn.execute("UPDATE verification_checks SET status='Failed' WHERE tenant_id=%s AND case_id=%s AND check_type='SANCTIONS_SCREENING'",(d['tenant'],cid))
    view=requirements(c,cid)
    assert any('CHECK_NOT_SATISFIED' in item and 'SANCTIONS_SCREENING' in item for item in view['missing'])
    with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():conn.execute("UPDATE verification_checks SET status='Passed' WHERE case_id=%s",(cid,))
    assert c.post(f'/api/cases/{cid}/submit',headers=ch,json={'expected_revision':view['revision']}).status_code==422


def test_replacement_invalidates_acceptance_and_signature_even_with_same_bytes(ready_case):
    d,c,ch,_,_=ready_case;cid=d['case']['case_id'];view=requirements(c,cid)
    old=c.get(f'/api/cases/{cid}/documents').json()['documents'][0]
    r=upload(c,ch,cid,view['revision'],predecessor=old['document_id'],category=old['category'])
    assert r.status_code==200,r.text
    after=requirements(c,cid)
    assert any(x.startswith('DOCUMENT_NOT_ACCEPTED:') for x in after['missing'])
    assert any(x.startswith('SIGNATURE_MISSING:') for x in after['missing'])
    assert len(after['signatures'])==2
    assert not after['ready']
    assert acknowledge(c,ch,cid,d['case']['participant_id'],old['document_id'],after['revision']).status_code==409


def test_joint_participant_invitation_own_identity_and_requirements(documents_case):
    d,c,ch,s,sh=documents_case;cid=d['case']['case_id'];view=requirements(c,cid)
    added=add(s,sh,cid,view['revision'],email='joint.'+d['tenant']+'@example.test')
    assert added.status_code==200,added.text
    participant=added.json()['participant_id']
    view=requirements(c,cid)
    joint=next(p for p in view['participants'] if p['participant_id']==participant)
    assert joint['requires_signature'] and joint['requires_kyc']
    assert any(participant in x and x.startswith('CHECK_MISSING') for x in view['missing'])
    inv=s.post(f'/api/cases/{cid}/invitations',headers=sh,json={'recipient_email':joint['email']}).json()
    other=h.TestClient(h.app)
    registered=other.post('/api/invitations/register-and-accept',json={'token':inv['raw_token'],'password':'SyntheticJoint123!'})
    assert registered.status_code==200,registered.text
    oh={'X-CSRF-Token':registered.json()['csrf_token']}
    revision=requirements(c,cid)['revision']
    doc=upload(c,ch,cid,revision).json()
    assert acknowledge(c,ch,cid,participant,doc['document_id'],doc['revision'],name='Joint Person').status_code==403
    assert acknowledge(s,sh,cid,participant,doc['document_id'],doc['revision'],name='Joint Person').status_code==403
    assert acknowledge(other,oh,cid,d['case']['participant_id'],doc['document_id'],doc['revision']).status_code==403
    good=acknowledge(other,oh,cid,participant,doc['document_id'],doc['revision'],name='Joint Person')
    assert good.status_code==200,good.text
    assert len(requirements(c,cid)['signatures'])==1


@pytest.mark.parametrize('actor',['client','unassigned','other_tenant'])
def test_participant_permissions_and_tenant_isolation(documents_case,actor):
    d,c,ch,s,sh=documents_case;cid=d['case']['case_id'];view=requirements(c,cid)
    if actor=='client':attacker,hd=c,ch
    elif actor=='unassigned':
        # Give the other operator assigned-only scope to ensure case authorization is tested.
        with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
            conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
            conn.execute("UPDATE staff_memberships SET team_scope='ASSIGNED_ONLY' WHERE tenant_id=%s AND user_id=%s",(d['tenant'],d['other_staff']))
        attacker,hd=h._authenticated_client(d['other_staff'],d['tenant'])
    else:
        tid=h._create_unique_tenant('t_part_other');email='staff.'+tid+'@example.test';uid=h._create_user(email)
        h._create_staff_member(tid,uid,email,['CaseManager']);attacker,hd=h._authenticated_client(uid,tid)
    response=add(attacker,hd,cid,view['revision'])
    assert response.status_code in (403,404),response.text
    if actor!='client':assert attacker.get(f'/api/cases/{cid}/submission-requirements').status_code in (403,404)
    assert len(requirements(c,cid)['participants'])==1


def test_acknowledgement_requires_confirmation_name_csrf_and_guarded_command(documents_case):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id'];view=requirements(c,cid)
    doc=upload(c,ch,cid,view['revision']).json();pid=d['case']['participant_id']
    assert acknowledge(c,{},cid,pid,doc['document_id'],doc['revision']).status_code==403
    assert acknowledge(c,ch,cid,pid,doc['document_id'],doc['revision'],ack=False).status_code==422
    assert acknowledge(c,ch,cid,pid,doc['document_id'],doc['revision'],name='Someone else').status_code==422
    with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():conn.execute('INSERT INTO case_signatures(tenant_id,signature_id) VALUES(%s,%s)',(d['tenant'],'forged'))
    assert requirements(c,cid)['signatures']==[]


def test_concurrent_acknowledgements_and_participants_preserve_revision(documents_case):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id'];doc=upload(c,ch,cid,requirements(c,cid)['revision']).json()
    def attempt(_):
        actor,hd=h._authenticated_client(d['user'],d['tenant'])
        return acknowledge(actor,hd,cid,d['case']['participant_id'],doc['document_id'],doc['revision']).status_code
    with ThreadPoolExecutor(2) as executor:assert sorted(executor.map(attempt,range(2)))==[200,409]
    revision=requirements(c,cid)['revision']
    def participant(n):
        actor,hd=h._authenticated_client(d['staff'],d['tenant'])
        return add(actor,hd,cid,revision,email=f'person{n}.{d["tenant"]}@example.test').status_code
    with ThreadPoolExecutor(2) as executor:assert sorted(executor.map(participant,range(2)))==[200,409]
    assert len(requirements(c,cid)['participants'])==2


def test_missing_signer_enrollment_and_invalidated_answers_block(ready_case):
    d,c,_,_,_=ready_case;cid=d['case']['case_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        conn.execute('UPDATE case_participants SET is_required_signer=FALSE WHERE tenant_id=%s AND case_id=%s',(d['tenant'],cid))
        conn.execute("UPDATE onboarding_responses SET is_invalidated_by_migration=TRUE WHERE tenant_id=%s AND case_id=%s AND field_key='first_name'",(d['tenant'],cid))
    view=requirements(c,cid)
    assert any(x.startswith('SIGNER_NOT_ON_CASE:') for x in view['missing'])
    assert any('personal_details.first_name' in x for x in view['missing'])


def test_checklist_page_and_existing_versions_remain_pinned(documents_case):
    d,c,_,s,_=documents_case;cid=d['case']['case_id']
    assert 'Local demonstration only' in c.get(f'/submission/{cid}').text
    assert 'id="participant"' not in c.get(f'/submission/{cid}').text
    assert 'id="participant"' in s.get(f'/submission/{cid}').text
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        row=conn.execute('SELECT workflow_version FROM onboarding_cases WHERE case_id=%s',(cid,)).fetchone()
        assert row[0]==2



def test_existing_workflow_version_remains_pinned_without_new_signature_policy(documents_case):
    d,c,ch,s,sh=documents_case;cid=d['case']['case_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        conn.execute("""INSERT INTO workflow_versions(tenant_id,workflow_id,version_number,form_schema,required_checks,required_documents,approval_policy)
          SELECT tenant_id,workflow_id,1,form_schema,required_checks,required_documents,
          approval_policy-'required_signer_roles'-'signature_document_categories'-'require_document_review'
          FROM workflow_versions WHERE tenant_id=%s AND workflow_id='wf_wealth' AND version_number=2""",(d['tenant'],))
        conn.execute('UPDATE onboarding_cases SET workflow_version=1 WHERE tenant_id=%s AND case_id=%s',(d['tenant'],cid))
        conn.execute('UPDATE case_participants SET is_required_signer=FALSE WHERE tenant_id=%s AND case_id=%s',(d['tenant'],cid))
    old=requirements(c,cid)
    assert old['signature_categories']==[] and not old['participants'][0]['requires_signature']
    assert not any(x.startswith('SIGNATURE_MISSING:') for x in old['missing'])
    assert 'No acknowledgements are required' in c.get(f'/submission/{cid}').text
    newer=s.post('/api/cases',headers=sh,json={'party_name':'New v2 case','first_name':'New','last_name':'Client','email':'new.'+d['tenant']+'@example.test'})
    assert newer.status_code==200,newer.text
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        assert conn.execute('SELECT workflow_version FROM onboarding_cases WHERE case_id=%s',(cid,)).fetchone()[0]==1
        assert conn.execute('SELECT workflow_version FROM onboarding_cases WHERE case_id=%s',(newer.json()['case_id'],)).fetchone()[0]==2


def test_participant_duplicate_and_failed_transaction_leave_no_partial_rows(documents_case):
    d,c,ch,s,sh=documents_case;cid=d['case']['case_id'];before=requirements(c,cid)
    duplicate=add(s,sh,cid,before['revision'],email=d['email'])
    assert duplicate.status_code==422,duplicate.text
    assert requirements(c,cid)['revision']==before['revision']
    with pytest.raises(RuntimeError,match='rollback'):
        with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
            conn.execute('SELECT public.cmd_add_case_participant(%s,%s,%s,%s,%s,%s)',
                (cid,before['revision'],'Rollback','Person','rollback.'+d['tenant']+'@example.test','REPRESENTATIVE'))
            raise RuntimeError('rollback')
    assert len(requirements(c,cid)['participants'])==1


def test_concurrent_submissions_commit_once(ready_case):
    d,c,ch,_,_=ready_case;cid=d['case']['case_id'];revision=requirements(c,cid)['revision']
    def attempt(_):
        actor,hd=h._authenticated_client(d['user'],d['tenant'])
        return actor.post(f'/api/cases/{cid}/submit',headers=hd,json={'expected_revision':revision}).status_code
    with ThreadPoolExecutor(2) as executor:results=list(executor.map(attempt,range(2)))
    assert results.count(200)==1 and sorted(results)[1] in (409,422)
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        assert conn.execute("SELECT count(*) FROM case_transition_audits WHERE case_id=%s AND trigger_action='SUBMIT'",(cid,)).fetchone()[0]==1
