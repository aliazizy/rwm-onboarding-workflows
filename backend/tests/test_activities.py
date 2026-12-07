"""Real PostgreSQL permission, transaction, deadline and appointment regressions."""
from datetime import datetime, timedelta, timezone, date
from concurrent.futures import ThreadPoolExecutor
import psycopg
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case
from backend.app.db.pools import pool_manager
setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case

def create(client, headers, d, kind='Task', recipient=None, **kw):
    body = dict(case_id=d['case']['case_id'], kind=kind, title='Synthetic follow-up', recipient_user_id=recipient or d['user'])
    if kind == 'Task': body['due_date'] = date.today().isoformat()
    else:
        start = datetime.now(timezone.utc) + timedelta(hours=1)
        body.update(starts_at=start.isoformat(), ends_at=(start+timedelta(minutes=30)).isoformat())
    body.update(kw)
    return client.post('/api/activities', headers=headers, json=body)

def action(client, headers, item, act, revision=1):
    return client.post('/api/activities/'+item['activity_id']+'/actions', headers=headers, json={'expected_revision':revision,'action':act})

def test_task_assignment_notification_and_completion(documents_case):
    d, client, headers, staff, sh = documents_case
    made = create(staff, sh, d)
    assert made.status_code == 200, made.text
    task = made.json()
    items = client.get('/api/activities').json()['items']
    assert {i['kind'] for i in items} == {'Task','Notification'}
    briefing = client.get('/api/assistant/briefing?timezone=Europe/London')
    assert briefing.status_code == 200, briefing.text
    assert briefing.headers['cache-control'] == 'no-store'
    assert any('due today' in i['label'] or 'Overdue' in i['label'] for i in briefing.json()['suggestions'])
    note = next(i for i in items if i['kind']=='Notification')
    assert action(client,headers,note,'Read').status_code == 200
    assert action(staff,sh,task,'Complete').status_code == 422
    assert action(client,headers,task,'Complete').status_code == 200
    assert action(client,headers,task,'Complete').status_code == 409
    assert any(i['kind']=='Notification' for i in staff.get('/api/activities').json()['items'])
    assert not any('Task due today' in i['label'] for i in client.get('/api/assistant/briefing').json()['suggestions'])
    answer = client.post('/api/assistant', headers=headers, json={'message':'my tasks today'}).json()
    assert answer['read_only'] and answer['mode']=='guided'

def test_csrf_cross_case_cross_tenant_and_recipient_guards(documents_case):
    d, client, headers, staff, sh = documents_case
    assert create(staff,{},d).status_code == 403
    assert create(client,headers,d,recipient=d['staff']).status_code == 403
    assert create(staff,sh,d,recipient='missing-user').status_code == 403
    assert create(client,headers,d,case_id=d['other_case']['case_id']).status_code == 403
    task = create(staff,sh,d).json()
    tid=h._create_unique_tenant('t_activity_other');uid=h._create_user(tid+'@example.test')
    h._create_staff_member(tid,uid,tid+'@example.test',['TenantAdmin'])
    other,oh=h._authenticated_client(uid,tid)
    assert other.get('/api/activities').json()['items']==[]
    assert action(other,oh,task,'Complete').status_code in (403,404)
    assert other.get('/api/activities/recipients/'+d['case']['case_id']).status_code in (403,404)
    assert client.get('/api/assistant/briefing?timezone=bad/zone').status_code == 422

def test_revocation_hides_items_and_blocks_actions(documents_case):
    d, client, headers, staff, sh=documents_case
    task=create(staff,sh,d).json()
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE portal_access_grants SET is_revoked=true,revoked_at=now() WHERE tenant_id=%s AND user_id=%s',(d['tenant'],d['user']))
    assert client.get('/api/activities').status_code == 403
    assert action(client,headers,task,'Complete').status_code == 403
    assert create(staff,sh,d).status_code == 403

def test_appointment_shared_confirmation_and_past_guards(documents_case):
    d,client,headers,staff,sh=documents_case
    made=create(client,headers,d,'Appointment',recipient=d['staff'])
    assert made.status_code == 200,made.text
    meeting=made.json()
    assert any(i['activity_id']==meeting['activity_id'] for i in staff.get('/api/activities').json()['items'])
    assert action(client,headers,meeting,'Accept').status_code == 422
    assert action(staff,sh,meeting,'Accept').status_code == 200
    for viewer in (client,staff):
        assert next(i for i in viewer.get('/api/activities').json()['items'] if i['activity_id']==meeting['activity_id'])['status']=='Confirmed'
    pending=create(client,headers,d,'Appointment',recipient=d['staff']).json()
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE auth.workspace_activities SET starts_at=now()-interval '2 hours',ends_at=now()-interval '1 hour' WHERE activity_id IN (%s,%s)",(meeting['activity_id'],pending['activity_id']))
    for viewer,vh in [(client,headers),(staff,sh)]:
        items=viewer.get('/api/activities').json()['items']
        assert next(i for i in items if i['activity_id']==pending['activity_id'])['display_status']=='Expired'
        for item,rev in [(pending,1),(meeting,2)]:
            for act in ('Accept','Cancel'):
                assert action(viewer,vh,item,act,rev).status_code==422

@pytest.mark.parametrize('role',['AdviserOperator','CaseManager','ComplianceOfficer','TenantAdmin','Auditor'])
def test_personal_role_priorities_and_auditor_creation_guard(documents_case,role):
    d,client,headers,staff,sh=documents_case
    uid=h._create_user(role+'.'+d['tenant']+'@example.test')
    h._create_staff_member(d['tenant'],uid,role+'.'+d['tenant']+'@example.test',[role])
    personal,ph=h._authenticated_client(uid,d['tenant'])
    made=create(staff,sh,d,recipient=uid)
    assert made.status_code==200,made.text
    brief=personal.get('/api/assistant/briefing').json()
    assert any(i['href'].endswith(made.json()['activity_id']) for i in brief['suggestions'])
    assert action(personal,ph,made.json(),'Complete').status_code==200
    if role=='Auditor': assert create(personal,ph,d,recipient=uid).status_code==403

def test_activity_atomic_rollback_rls_and_no_context(documents_case):
    d,client,headers,staff,sh=documents_case
    before=client.get('/api/activities').json()
    with pytest.raises(RuntimeError):
        with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
            conn.execute('SELECT public.cmd_create_workspace_activity(%s,%s,%s,%s,%s,NULL,NULL)',(d['case']['case_id'],'Task','Rollback synthetic task',d['user'],date.today()))
            raise RuntimeError('rollback')
    assert client.get('/api/activities').json()==before
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction(): conn.execute('SELECT * FROM auth.workspace_activities')
        conn.execute("SELECT set_config('app.current_tenant_id','',true)")
        assert conn.execute('SELECT public.app_list_workspace_activities()').fetchone()[0]==[]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction(): conn.execute('SELECT public.cmd_create_workspace_activity(%s,%s,%s,%s,%s,NULL,NULL)',(d['case']['case_id'],'Task','No context',d['user'],date.today()))

def test_concurrent_completion_has_one_winner(documents_case):
    d,client,headers,staff,sh=documents_case
    task=create(staff,sh,d).json()
    def complete():
        try:
            with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
                conn.execute('SELECT public.cmd_update_workspace_activity(%s,1,%s)',(task['activity_id'],'Complete'))
            return 'ok'
        except psycopg.Error as exc:
            assert 'STALE_REVISION' in str(exc)
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(lambda _:complete(),range(2)))==['conflict','ok']


def test_same_tenant_privacy_and_case_scope(documents_case):
    d,client,headers,staff,sh=documents_case
    task=create(staff,sh,d).json()
    uid=h._create_user('unrelated.'+d['tenant']+'@example.test')
    mid=h._create_staff_member(d['tenant'],uid,'unrelated.'+d['tenant']+'@example.test',['AdviserOperator'])
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET team_scope='ASSIGNED' WHERE membership_id=%s",(mid,))
    other,oh=h._authenticated_client(uid,d['tenant'])
    assert other.get('/api/activities').json()['items']==[]
    assert action(other,oh,task,'Complete').status_code==403
    assert create(staff,sh,d,recipient=uid).status_code==403
    assert other.get('/api/activities/recipients/'+d['case']['case_id']).status_code==403

@pytest.mark.parametrize('changes',[
    {'title':'   '}, {'due_date':None}, {'kind':'Notification'},
    {'kind':'Appointment','due_date':None,'starts_at':'2026-01-01T10:00:00','ends_at':'2026-01-01T11:00:00'},
])
def test_invalid_activities_do_not_create_notifications(documents_case,changes):
    d,client,headers,staff,sh=documents_case
    before=client.get('/api/activities').json()
    assert create(staff,sh,d,**changes).status_code==422
    assert client.get('/api/activities').json()==before
