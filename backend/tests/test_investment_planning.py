"""Illustrative planning during incomplete onboarding, with explicit adviser publication."""
from concurrent.futures import ThreadPoolExecutor
import psycopg
import pytest
from psycopg.types.json import Jsonb
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case
from backend.app.db.pools import pool_manager
setup_test_pools=h.setup_test_pools
invitation_security_case=h.invitation_security_case

PLAN={'title':'Synthetic retirement illustration','goal':'Build a retirement fund over ten years.',
 'horizon_years':10,'risk_profile':'Moderate','investment_amount':100000,'monthly_contribution':500,'liquidity_reserve':20000,
 'allocation':{'equities':50,'bonds':35,'cash':10,'alternatives':5},'rationale':'Synthetic discussion only; income needs and capacity for loss still to be assessed.'}


def promote(d):
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['AdviserOperator'] WHERE tenant_id=%s AND user_id=%s",(d['tenant'],d['staff']))


def save(client,headers,cid,**changes):
    body=dict(proposal_id=None,expected_revision=0,expected_case_revision=1,plan=PLAN);body.update(changes)
    return client.post('/api/planning/'+cid,headers=headers,json=body)


def act(client,headers,cid,pid,revision=1,action='Share',reviewed=True):
    return client.post(f'/api/planning/{cid}/{pid}/actions',headers=headers,json=dict(expected_revision=revision,action=action,reviewed=reviewed))


def test_private_draft_while_onboarding_then_reviewed_client_visible_illustration(documents_case):
    d,client,headers,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    before=staff.get('/api/planning/'+cid)
    assert before.status_code==200,before.text
    assert before.json()['can_edit'] and before.json()['intake_progress']<100
    r=save(staff,sh,cid);assert r.status_code==200,r.text
    pid=r.json()['proposal_id']
    assert client.get('/api/planning/'+cid).json()['proposals']==[]
    assert act(staff,sh,cid,pid,reviewed=False).status_code==422
    assert act(client,headers,cid,pid).status_code==403
    assert act(staff,sh,cid,pid).status_code==200
    view=client.get('/api/planning/'+cid)
    assert view.headers['cache-control']=='no-store'
    assert not view.json()['can_edit']
    p=view.json()['proposals'][0]
    assert p['status']=='Shared' and p['plan']['illustrative'] and p['plan']['currency']=='GBP'
    assert save(staff,sh,cid,proposal_id=pid,expected_revision=2).status_code==422
    assert staff.get('/api/planning/'+cid).json()['case_revision']==1
    assert client.get('/api/cases/'+cid+'/intake').json()['state']==before.json()['case_state']
    assert any(i['title']=='Illustrative investment proposal available' for i in client.get('/api/activities').json()['items'])
    assert act(staff,sh,cid,pid,revision=2,action='Withdraw').status_code==200
    assert client.get('/api/planning/'+cid).json()['proposals'][0]['status']=='Withdrawn'


def test_client_and_unassigned_staff_cannot_create_or_publish(documents_case):
    d,client,headers,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    assert save(client,headers,cid).status_code==403
    assert save(staff,{},cid).status_code==403
    uid=h._create_user('planning.admin.'+d['tenant']+'@example.test');h._create_staff_member(d['tenant'],uid,'planning.admin.'+d['tenant']+'@example.test',['TenantAdmin'])
    admin,ah=h._authenticated_client(uid,d['tenant'])
    assert not admin.get('/api/planning/'+cid).json()['can_edit']
    assert save(admin,ah,cid).status_code==403
    p=save(staff,sh,cid).json()
    assert act(admin,ah,cid,p['proposal_id']).status_code==403
    assert client.get('/api/planning/'+d['other_case']['case_id']).status_code==403
    tid=h._create_unique_tenant('t_planning_other');u=h._create_user(tid+'@example.test');h._create_staff_member(tid,u,tid+'@example.test',['TenantAdmin'])
    other,oh=h._authenticated_client(u,tid)
    assert other.get('/api/planning/'+cid).status_code in (403,404)
    assert act(other,oh,cid,p['proposal_id']).status_code in (403,404)


@pytest.mark.parametrize('changes',[
 {'allocation':{'equities':60,'bonds':35,'cash':10,'alternatives':5}},
 {'allocation':{'equities':-1,'bonds':86,'cash':10,'alternatives':5}},
 {'horizon_years':True},{'goal':' '},{'investment_amount':0},{'investment_amount':'NaN'},{'execute_trade':True}])
def test_invalid_plans_never_persist(documents_case,changes):
    d,_,_,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    assert save(staff,sh,cid,plan={**PLAN,**changes}).status_code==422
    assert staff.get('/api/planning/'+cid).json()['proposals']==[]


def test_intake_changes_require_review_and_stale_proposal_cannot_overwrite(documents_case):
    d,client,headers,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    pid=save(staff,sh,cid).json()['proposal_id']
    r=client.put('/api/cases/'+cid+'/intake',headers=headers,json={'expected_revision':1,'responses':[{'step_key':'investment_objectives','field_key':'risk_tolerance','field_value':'Conservative'}]})
    assert r.status_code==200,r.text
    assert act(staff,sh,cid,pid).status_code==409
    assert save(staff,sh,cid,proposal_id=pid,expected_revision=1).status_code==409
    assert save(staff,sh,cid,proposal_id=pid,expected_revision=1,expected_case_revision=2).status_code==200
    assert save(staff,sh,cid,proposal_id=pid,expected_revision=1,expected_case_revision=2).status_code==409
    assert act(staff,sh,cid,pid,revision=2).status_code==200


def test_direct_commands_missing_context_and_rls_are_denied(documents_case):
    d,_,_,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():conn.execute('SELECT * FROM auth.investment_proposals')
        conn.execute("SELECT set_config('app.current_tenant_id','',true)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():conn.execute('SELECT cmd_save_investment_proposal(%s,NULL,0,1,%s)',(cid,Jsonb(PLAN)))


def test_concurrent_edits_and_transaction_rollback(documents_case):
    d,_,_,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    with pytest.raises(RuntimeError):
        with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
            conn.execute('SELECT cmd_save_investment_proposal(%s,NULL,0,1,%s)',(cid,Jsonb(PLAN)))
            raise RuntimeError('rollback')
    assert staff.get('/api/planning/'+cid).json()['proposals']==[]
    pid=save(staff,sh,cid).json()['proposal_id']
    def edit(_):
        try:
            with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
                conn.execute('SELECT cmd_save_investment_proposal(%s,%s,1,1,%s)',(cid,pid,Jsonb(PLAN)))
            return 'ok'
        except psycopg.Error as exc:
            assert 'STALE_REVISION' in str(exc);return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(edit,range(2)))==['conflict','ok']


def test_assignment_revocation_removes_write_access(documents_case):
    d,_,_,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    pid=save(staff,sh,cid).json()['proposal_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE service_engagements SET assigned_adviser_id=(SELECT membership_id FROM staff_memberships WHERE tenant_id=%s AND user_id=%s) WHERE tenant_id=%s AND engagement_id=%s',(d['tenant'],d['other_staff'],d['tenant'],d['case']['engagement_id']))
    assert save(staff,sh,cid,proposal_id=pid,expected_revision=1).status_code==403
    assert act(staff,sh,cid,pid).status_code==403


def test_invalidated_preferences_are_not_used_as_planning_facts(documents_case):
    d,client,headers,staff,sh=documents_case;promote(d);cid=d['case']['case_id']
    assert client.put('/api/cases/'+cid+'/intake',headers=headers,json={'expected_revision':1,'responses':[{'step_key':'investment_objectives','field_key':'risk_tolerance','field_value':'Moderate'},{'step_key':'investment_objectives','field_key':'esg_preference','field_value':False}]}).status_code==200
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true),set_config('app.current_user_id',%s,true)",(d['tenant'],d['staff']))
        conn.execute("UPDATE onboarding_responses SET is_invalidated_by_migration=true WHERE case_id=%s AND field_key='risk_tolerance'",(cid,))
    data=staff.get('/api/planning/'+cid).json()
    assert 'risk_tolerance' not in data['facts'] and 'risk_tolerance' in data['missing_fields']
    assert data['facts']['esg_preference'] is False and 'esg_preference' not in data['missing_fields']
