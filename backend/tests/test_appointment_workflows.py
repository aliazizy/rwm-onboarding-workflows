"""Durability, stale approvals, replay, revocation and provider failure regressions."""
from datetime import datetime, timedelta, timezone, date
from concurrent.futures import ThreadPoolExecutor
import uuid
import psycopg
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case
from backend.tests.test_appointment_management import completed, notes
setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case


def workflow(fixture):
    d, client, headers, staff, sh = fixture
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['AdviserOperator'] WHERE tenant_id=%s AND user_id=%s", (d['tenant'],d['staff']))
    wid='wf_'+uuid.uuid4().hex
    start=datetime.now(timezone.utc)+timedelta(days=2)
    data=dict(title='Review goals',recipient_user_id=d['user'],starts_at=start.isoformat(),ends_at=(start+timedelta(hours=1)).isoformat())
    return wid,data


def send(fixture,wid,action,revision=1,data=None,key=None):
    d,client,headers,staff,sh=fixture
    return staff.post('/api/appointment-workflows/'+wid,headers=sh,json=dict(case_id=d['case']['case_id'],action=action,expected_revision=revision,event_key=key or action,data=data or {}))


def ready(f):
    wid,data=workflow(f)
    a=send(f,wid,'Start',data=data);assert a.status_code==200,a.text
    b=send(f,wid,'Prepare');assert b.status_code==200,b.text
    assert send(f,wid,'Prepare').json()==b.json()
    return wid,data


def test_request_wait_restart_counterproposal_and_replay(documents_case):
    f=documents_case;d,client,headers,staff,sh=f;wid,data=ready(f)
    a=send(f,wid,'ConfirmRequest',2);assert a.status_code==200,a.text
    assert send(f,wid,'ConfirmRequest',2).json()==a.json()
    meeting=a.json()['activity_id']
    # New API/worker instance can resume entirely from committed database state.
    other,oh=h._authenticated_client(d['staff'],d['tenant'])
    persisted=other.get('/api/appointment-workflows/'+wid).json()
    assert persisted['state']=='WaitingClient'
    future=datetime.now(timezone.utc)+timedelta(days=3)
    assert client.post('/api/activities/'+meeting+'/propose-time',headers=headers,json=dict(expected_revision=1,starts_at=future.isoformat(),ends_at=(future+timedelta(hours=1)).isoformat())).status_code==200
    assert staff.post('/api/activities/'+meeting+'/actions',headers=sh,json=dict(expected_revision=2,action='Accept')).status_code==200
    synced=send(f,wid,'Sync',3);assert synced.status_code==200,synced.text
    assert synced.json()['state']=='Confirmed'
    assert sum(i['kind']=='Appointment' for i in client.get('/api/activities').json()['items'])==1
    assert len(other.get('/api/appointment-workflows/'+wid).json()['events'])==4


def test_stale_approval_and_revoked_permissions(documents_case):
    f=documents_case;d,client,headers,staff,sh=f;wid,data=ready(f)
    assert send(f,wid,'ConfirmRequest',1).status_code==409
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE auth.appointment_workflows SET approval_expires_at=now()-interval '1 second' WHERE workflow_id=%s",(wid,))
    assert send(f,wid,'ConfirmRequest',2).status_code==409
    assert client.get('/api/appointment-workflows/'+wid).status_code==403
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['CaseManager'] WHERE tenant_id=%s AND user_id=%s",(d['tenant'],d['staff']))
    assert send(f,wid,'Start',data=data).status_code==403
    assert send(f,wid,'ConfirmRequest',2).status_code==403


def test_concurrent_duplicate_confirmation_creates_one_meeting(documents_case):
    f=documents_case;wid,data=ready(f)
    with ThreadPoolExecutor(2) as workers:
        results=list(workers.map(lambda _:send(f,wid,'ConfirmRequest',2),range(2)))
    assert all(r.status_code==200 for r in results),[r.text for r in results]
    assert results[0].json()['activity_id']==results[1].json()['activity_id']
    assert send(f,wid,'ConfirmRequest',2,data={'different':True}).status_code==409


def test_transcript_provider_failure_and_single_task_commit(documents_case,monkeypatch):
    f=documents_case;d,client,headers,staff,sh=f;wid,data=ready(f)
    result=send(f,wid,'ConfirmRequest',2).json();mid=result['activity_id']
    assert client.post('/api/activities/'+mid+'/actions',headers=headers,json=dict(expected_revision=1,action='Accept')).status_code==200
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE auth.workspace_activities SET starts_at=now()-interval '2 hours',ends_at=now()-interval '1 hour' WHERE activity_id=%s",(mid,))
    assert staff.post('/api/activities/'+mid+'/actions',headers=sh,json=dict(expected_revision=2,action='Complete')).status_code==200
    assert notes(staff,sh,{'activity_id':mid}).status_code==200
    assert send(f,wid,'Sync',3).json()['state']=='Completed'
    from fastapi import HTTPException
    import backend.app.meetings as provider
    original=provider.analyse_transcript
    def fail(*args):raise HTTPException(503,'Synthetic provider failure')
    monkeypatch.setattr(provider,'analyse_transcript',fail)
    assert send(f,wid,'DraftFollowups',4).status_code==503
    assert staff.get('/api/appointment-workflows/'+wid).json()['revision']==4
    monkeypatch.setattr(provider,'analyse_transcript',original)
    monkeypatch.setattr(h.get_settings(),'MEETING_AI_ENABLED',False)
    draft=send(f,wid,'DraftFollowups',4);assert draft.status_code==200,draft.text
    monkeypatch.setattr(provider,'analyse_transcript',fail)
    assert send(f,wid,'DraftFollowups',4).json()==draft.json()
    tasks=[dict(title='Edited action',recipient_user_id=d['user'],due_date=date.today().isoformat())]
    a=send(f,wid,'ConfirmTasks',5,{'tasks':tasks});assert a.status_code==200,a.text
    assert send(f,wid,'ConfirmTasks',5,{'tasks':tasks}).json()==a.json()
    linked=[i for i in client.get('/api/activities').json()['items'] if i.get('source_meeting_id')==mid]
    assert len(linked)==1 and linked[0]['title']=='Edited action'


def test_missing_context_cross_tenant_and_direct_table_access(documents_case):
    f=documents_case;d,client,headers,staff,sh=f;wid,data=ready(f)
    from backend.app.db.pools import pool_manager
    with pool_manager.tenant_transaction(user_id=d['staff'],tenant_id=d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute('SELECT * FROM auth.appointment_workflows')
    # A different active tenant cannot resolve this workflow id.
    tenant=h._create_unique_tenant();user=h._create_user(tenant+'@example.test')
    h._create_staff_member(tenant,user,tenant+'@example.test',['AdviserOperator'])
    other,oh=h._authenticated_client(user,tenant)
    assert other.get('/api/appointment-workflows/'+wid).status_code==404
    with psycopg.connect(h.get_app_dsn(h._phase3_dbname)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT cmd_appointment_workflow(%s,NULL,1,'missing','Read','{}')",(wid,))


def test_process_exit_after_commit_replays_without_duplicate(documents_case):
    import subprocess,sys,json
    f=documents_case;d,client,headers,staff,sh=f;wid,data=ready(f)
    # A separate executor commits, then exits without returning a response.
    script="""import sys,psycopg,os
with psycopg.connect(sys.argv[1]) as conn:
 conn.execute("SELECT set_config('app.current_user_id',%s,true)",(sys.argv[2],))
 conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(sys.argv[3],))
 conn.execute("SELECT cmd_appointment_workflow(%s,NULL,2,'ConfirmRequest','ConfirmRequest','{}')",(sys.argv[4],))
os._exit(0)
"""
    subprocess.run([sys.executable,'-c',script,h.get_app_dsn(h._phase3_dbname),d['staff'],d['tenant'],wid],check=True)
    replay=send(f,wid,'ConfirmRequest',2)
    assert replay.status_code==200,replay.text
    assert replay.json()['state']=='WaitingClient'
    assert sum(i['kind']=='Appointment' for i in client.get('/api/activities').json()['items'])==1


def test_0017_upgrade_and_reverse_preserves_existing_activities():
    from backend.scripts.db import get_alembic_config
    from alembic import command
    name='brades_verify_agentic_upgrade_'+uuid.uuid4().hex[:10]
    h.create_database(name)
    try:
        h.run_migrations(name,'0016')
        with psycopg.connect(h.get_bootstrap_dsn(name)) as conn:
            before=conn.execute('SELECT count(*) FROM auth.workspace_activities').fetchone()[0]
        h.run_migrations(name,'head')
        with psycopg.connect(h.get_bootstrap_dsn(name)) as conn:
            assert conn.execute('SELECT count(*) FROM auth.workspace_activities').fetchone()[0]==before
            assert conn.execute('SELECT version_num FROM alembic.alembic_version').fetchone()[0]=='0018'
        command.downgrade(get_alembic_config(name),'0016')
        with psycopg.connect(h.get_bootstrap_dsn(name)) as conn:
            assert conn.execute("SELECT to_regclass('auth.appointment_workflows')").fetchone()[0] is None
        h.run_migrations(name,'head')
    finally:h.drop_database(name)


def test_stale_transcript_and_atomic_invalid_assignment(documents_case,monkeypatch):
    f=documents_case;d,client,headers,staff,sh=f;wid,data=ready(f)
    result=send(f,wid,'ConfirmRequest',2).json();mid=result['activity_id']
    assert client.post('/api/activities/'+mid+'/actions',headers=headers,json=dict(expected_revision=1,action='Accept')).status_code==200
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE auth.workspace_activities SET starts_at=now()-interval '2 hours',ends_at=now()-interval '1 hour' WHERE activity_id=%s",(mid,))
    assert staff.post('/api/activities/'+mid+'/actions',headers=sh,json=dict(expected_revision=2,action='Complete')).status_code==200
    assert notes(staff,sh,{'activity_id':mid}).status_code==200
    assert send(f,wid,'Sync',3).status_code==200
    monkeypatch.setattr(h.get_settings(),'MEETING_AI_ENABLED',False)
    assert send(f,wid,'DraftFollowups',4).status_code==200
    tasks=[dict(title='Review',recipient_user_id=d['user'],due_date=date.today().isoformat()),dict(title='Invalid owner',recipient_user_id='unknown',due_date=date.today().isoformat())]
    assert send(f,wid,'ConfirmTasks',5,{'tasks':tasks}).status_code==403
    assert not any(i.get('source_meeting_id')==mid for i in client.get('/api/activities').json()['items'])
    assert notes(staff,sh,{'activity_id':mid},4).status_code==200
    assert send(f,wid,'ConfirmTasks',5,{'tasks':tasks[:1]},key='updated').status_code==409
    assert staff.get('/api/appointment-workflows/'+wid).json()['state']=='DraftFollowups'


def test_read_key_collision_and_original_preparation_replay(documents_case):
    f=documents_case;d,client,headers,staff,sh=f;wid,data=workflow(f)
    assert send(f,wid,'Start',data=data,key='read').status_code==200
    first=send(f,wid,'Prepare',key='first');assert first.status_code==200
    second=send(f,wid,'Prepare',2,key='second');assert second.status_code==200
    assert send(f,wid,'Prepare',1,key='first').json()==first.json()
    current=staff.get('/api/appointment-workflows/'+wid).json()
    assert current['revision']==3 and len(current['events'])==3


@pytest.mark.parametrize('consent',['false','true',1,{},[]])
def test_transcript_consent_requires_json_boolean(documents_case,monkeypatch,consent):
    f=documents_case;wid,data=ready(f)
    import backend.app.meetings as provider
    def forbidden(*args):raise AssertionError('Provider must not be called')
    monkeypatch.setattr(provider,'analyse_transcript',forbidden)
    assert send(f,wid,'DraftFollowups',2,{'consent':consent}).status_code==422


def test_invalid_phase_never_calls_transcript_provider(documents_case,monkeypatch):
    f=documents_case;wid,data=ready(f)
    import backend.app.api.workflows as api
    def forbidden(*args):raise AssertionError('Analysis must not run before completed meeting')
    monkeypatch.setattr(api,'analyse_meeting',forbidden)
    assert send(f,wid,'DraftFollowups',2,{'consent':True}).status_code==422


def test_0018_upgrade_preserves_existing_workflow_receipts():
    from backend.scripts.db import get_alembic_config
    from backend.app.cases.service import create_onboarding_case
    from alembic import command
    name='brades_verify_receipt_upgrade_'+uuid.uuid4().hex[:10]
    h.create_database(name)
    try:
        h.run_migrations(name,'0017')
        with psycopg.connect(h.get_bootstrap_dsn(name)) as conn:
            conn.execute("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES('t_receipt','Synthetic','Synthetic','GBR')")
            conn.execute("SELECT set_config('app.current_tenant_id','t_receipt',true)")
            case=create_onboarding_case(conn,'Synthetic','Test','Client','receipt@example.test')
            conn.execute("INSERT INTO auth.appointment_workflows(tenant_id,workflow_id,case_id,owner_user_id) VALUES('t_receipt','wf_existing',%s,'synthetic')",(case['case_id'],))
            conn.execute("INSERT INTO auth.appointment_workflow_events(tenant_id,workflow_id,event_key,actor_user_id,action,request,result) VALUES('t_receipt','wf_existing','read','synthetic','Start','{}','{\"state\":\"Preparing\"}')")
        h.run_migrations(name,'head')
        with psycopg.connect(h.get_bootstrap_dsn(name)) as conn:
            assert conn.execute("SELECT result FROM auth.appointment_workflow_events WHERE workflow_id='wf_existing'").fetchone()[0]=={'state':'Preparing'}
            assert conn.execute("SELECT state FROM auth.appointment_workflows WHERE workflow_id='wf_existing'").fetchone()[0]=='Preparing'
        command.downgrade(get_alembic_config(name),'0017')
        h.run_migrations(name,'head')
        with psycopg.connect(h.get_bootstrap_dsn(name)) as conn:
            assert conn.execute("SELECT count(*) FROM auth.appointment_workflow_events WHERE workflow_id='wf_existing'").fetchone()[0]==1
    finally:h.drop_database(name)
