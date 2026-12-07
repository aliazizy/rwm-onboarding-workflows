"""Appointment negotiation, assigned-adviser notes and atomic linked follow-ups."""
from datetime import datetime, timedelta, timezone, date
from concurrent.futures import ThreadPoolExecutor
import psycopg
import pytest
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case
from backend.tests.test_activities import create, action
from backend.app.db.pools import pool_manager
from backend.app.config import get_settings
setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case


def meeting(d, client, headers):
    r=create(client,headers,d,'Appointment',recipient=d['staff'])
    assert r.status_code==200,r.text
    return r.json()


def completed(fixture):
    d,client,headers,staff,sh=fixture
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['AdviserOperator'] WHERE tenant_id=%s AND user_id=%s",(d['tenant'],d['staff']))
    m=meeting(d,client,headers)
    assert action(staff,sh,m,'Accept').status_code==200
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE auth.workspace_activities SET starts_at=now()-interval '2 hours',ends_at=now()-interval '1 hour' WHERE activity_id=%s",(m['activity_id'],))
    assert action(client,headers,m,'Complete',2).status_code==422
    assert action(staff,sh,m,'Complete',2).status_code==200
    return m


def post(client,headers,m,path,**body):
    return client.post('/api/activities/'+m['activity_id']+'/'+path,headers=headers,json=body)


def notes(client,headers,m,revision=3,**extra):
    return post(client,headers,m,'notes',expected_revision=revision,transcript='Adviser: I will send the review summary.\nClient: I will upload my payslip.',summary='Reviewed next steps.',**extra)


def test_counterproposal_changes_responder_and_requires_new_acceptance(documents_case):
    d,client,headers,staff,sh=documents_case;m=meeting(d,client,headers)
    future=datetime.now(timezone.utc)+timedelta(days=2)
    r=post(staff,sh,m,'propose-time',expected_revision=1,starts_at=future.isoformat(),ends_at=(future+timedelta(hours=1)).isoformat())
    assert r.status_code==200,r.text
    assert action(staff,sh,m,'Accept',2).status_code==422
    assert action(client,headers,m,'Accept',1).status_code==409
    assert action(client,headers,m,'Accept',2).status_code==200
    for viewer in (staff,client):
        found=next(i for i in viewer.get('/api/activities').json()['items'] if i['activity_id']==m['activity_id'])
        assert found['status']=='Confirmed' and found['revision']==3
        assert datetime.fromisoformat(found['starts_at'])==future
    assert any(i['kind']=='Notification' and i['meeting_data']['activity_id']==m['activity_id'] for i in client.get('/api/activities').json()['items'])


def test_decline_terminal_and_past_proposals_blocked(documents_case):
    d,client,headers,staff,sh=documents_case;m=meeting(d,client,headers)
    assert action(client,headers,m,'Decline').status_code==422
    assert action(staff,sh,m,'Decline').status_code==200
    assert action(staff,sh,m,'Accept',2).status_code==422
    future=datetime.now(timezone.utc)+timedelta(days=2)
    assert post(staff,sh,m,'propose-time',expected_revision=2,starts_at=future.isoformat(),ends_at=(future+timedelta(hours=1)).isoformat()).status_code==422
    m=meeting(d,client,headers)
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE auth.workspace_activities SET starts_at=now()-interval '2 hours',ends_at=now()-interval '1 hour' WHERE activity_id=%s",(m['activity_id'],))
    assert post(staff,sh,m,'propose-time',expected_revision=1,starts_at=future.isoformat(),ends_at=(future+timedelta(hours=1)).isoformat()).status_code==422
    assert action(staff,sh,m,'Decline').status_code==422


def test_completed_notes_readonly_client_and_assigned_adviser_guard(documents_case):
    d,client,headers,staff,sh=documents_case;m=completed(documents_case)
    assert notes(client,headers,m).status_code==403
    assert notes(staff,sh,m).status_code==200
    assert notes(staff,sh,m).status_code==409
    item=next(i for i in client.get('/api/activities').json()['items'] if i['activity_id']==m['activity_id'])
    assert item['meeting_data']['transcript'].startswith('Adviser:') and not item['can_manage_session']
    # Tenant-wide administrator cannot see or edit another participant's private session.
    uid=h._create_user(d['tenant']+'.admin@example.test');h._create_staff_member(d['tenant'],uid,d['tenant']+'.admin@example.test',['TenantAdmin'])
    admin,ah=h._authenticated_client(uid,d['tenant'])
    assert not any(i['activity_id']==m['activity_id'] for i in admin.get('/api/activities').json()['items'])
    assert notes(admin,ah,m,4).status_code==403
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET roles=ARRAY['CaseManager'] WHERE tenant_id=%s AND user_id=%s",(d['tenant'],d['staff']))
    assert notes(staff,sh,m,4).status_code==403


def test_followups_atomic_selected_assigned_and_linked(documents_case):
    d,client,headers,staff,sh=documents_case;m=completed(documents_case)
    assert notes(staff,sh,m).status_code==200
    today=date.today().isoformat()
    tasks=[dict(title='Upload payslip',recipient_user_id=d['user'],due_date=today),dict(title='Send summary',recipient_user_id=d['staff'],due_date=today)]
    assert post(client,headers,m,'followups',expected_revision=4,tasks=tasks).status_code==403
    bad=[tasks[0],{**tasks[1],'recipient_user_id':'unknown'}]
    assert post(staff,sh,m,'followups',expected_revision=4,tasks=bad).status_code==403
    assert not any(i.get('source_meeting_id')==m['activity_id'] for i in client.get('/api/activities').json()['items'])
    r=post(staff,sh,m,'followups',expected_revision=4,tasks=tasks)
    assert r.status_code==200,r.text
    assert len(r.json()['items'])==2
    assert post(staff,sh,m,'followups',expected_revision=4,tasks=tasks).status_code==409
    assert post(staff,sh,m,'followups',expected_revision=5,tasks=tasks).status_code==422
    linked=next(i for i in client.get('/api/activities').json()['items'] if i.get('source_meeting_id')==m['activity_id'])
    assert linked['title']=='Upload payslip'
    assert action(client,headers,linked,'Complete').status_code==200


def test_task_edit_permissions_reassignment_notifications_and_closed_guard(documents_case):
    d,client,headers,staff,sh=documents_case;t=create(staff,sh,d).json()
    body=dict(expected_revision=1,recipient_user_id=d['staff'],due_date=(date.today()+timedelta(days=3)).isoformat())
    assert post(client,headers,t,'task',**body).status_code==403
    assert post(staff,sh,t,'task',**body).status_code==200
    assert action(client,headers,t,'Complete',2).status_code==403
    assert action(staff,sh,t,'Complete',2).status_code==200
    body['expected_revision']=3
    assert post(staff,sh,t,'task',**body).status_code==422


def test_analysis_drafts_no_writes_and_no_external_call_without_enablement(documents_case,monkeypatch):
    d,client,headers,staff,sh=documents_case;m=completed(documents_case);assert notes(staff,sh,m).status_code==200
    monkeypatch.setattr(get_settings(),'MEETING_AI_ENABLED',False)
    def fail(*a,**k):raise AssertionError('No provider call permitted')
    monkeypatch.setattr('backend.app.meetings.httpx.Client',fail)
    before=staff.get('/api/activities').json()
    r=post(staff,sh,m,'analyse',expected_revision=4)
    assert r.status_code==200,r.text
    assert r.json()['mode']=='guided' and len(r.json()['tasks'])==2
    assert staff.get('/api/activities').json()==before
    assert post(client,headers,m,'analyse',expected_revision=4).status_code==403
    assert post(staff,sh,m,'analyse',expected_revision=3).status_code==409
    monkeypatch.setattr(get_settings(),'MEETING_AI_ENABLED',True)
    assert post(staff,sh,m,'analyse',expected_revision=4).status_code==422


def test_new_commands_missing_context_csrf_and_concurrent_followups(documents_case):
    d,client,headers,staff,sh=documents_case;m=completed(documents_case);assert notes(staff,sh,m).status_code==200
    assert post(staff,{},m,'notes',expected_revision=4,transcript='Test',summary='').status_code==403
    with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id','',true)")
        for query,args in [
            ('SELECT cmd_save_meeting_notes(%s,4,%s,%s)',(m['activity_id'],'No context','')),
            ('SELECT cmd_save_meeting_followups(%s,4,%s::jsonb)',(m['activity_id'],'[]')),
            ('SELECT cmd_propose_meeting_time(%s,4,now(),now())',(m['activity_id'],)),
            ('SELECT cmd_edit_workspace_task(%s,4,%s,current_date)',(m['activity_id'],d['staff']))]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():conn.execute(query,args)
    def save():
        from psycopg.types.json import Jsonb
        try:
            with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
                conn.execute('SELECT cmd_save_meeting_followups(%s,4,%s)',(m['activity_id'],Jsonb([dict(title='Concurrent task',recipient_user_id=d['user'],due_date=date.today().isoformat())])))
            return 'ok'
        except psycopg.Error as exc:
            assert 'STALE_REVISION' in str(exc);return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(lambda _:save(),range(2)))==['conflict','ok']


def test_ai_analysis_validates_sources_and_never_falls_back_to_chat_credentials(monkeypatch):
    from backend.app.meetings import analyse_transcript
    from pydantic import SecretStr
    from fastapi import HTTPException
    import json
    settings=get_settings()
    monkeypatch.setattr(settings,'MEETING_AI_ENABLED',True)
    monkeypatch.setattr(settings,'MEETING_AI_API_KEY',None)
    monkeypatch.setattr(settings,'MEETING_AI_MODEL',None)
    monkeypatch.setattr(settings,'MEETING_AI_BASE_URL',None)
    with pytest.raises(HTTPException) as exc:analyse_transcript('Client: I will upload a payslip.',True)
    assert exc.value.status_code==503
    monkeypatch.setattr(settings,'MEETING_AI_API_KEY',SecretStr('synthetic-only-key'))
    monkeypatch.setattr(settings,'MEETING_AI_MODEL','synthetic-model')
    monkeypatch.setattr(settings,'MEETING_AI_BASE_URL','https://synthetic.invalid/v1')
    transcript='Client: I will upload a payslip.'
    payload={'summary':'Agreed evidence follow-up.','tasks':[{'title':'Upload payslip','source_quote':transcript}]}
    calls=[]
    class FakeClient:
        def __init__(self,**kw):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):
            calls.append((url,kwargs))
            return self
        def raise_for_status(self):pass
        def json(self):return {'choices':[{'message':{'content':json.dumps(payload)}}]}
    monkeypatch.setattr('backend.app.meetings.httpx.Client',FakeClient)
    assert analyse_transcript(transcript,True)['mode']=='ai'
    assert calls[0][0]=='https://synthetic.invalid/v1/chat/completions'
    assert calls[0][1]['json']['messages'][1]['content']==transcript
    payload['tasks'][0]['source_quote']='Invented evidence'
    with pytest.raises(HTTPException) as exc:analyse_transcript(transcript,True)
    assert exc.value.status_code==503


def test_concurrent_overlapping_acceptances_have_one_winner(documents_case):
    d,client,headers,staff,sh=documents_case
    start=datetime.now(timezone.utc)+timedelta(days=3)
    kwargs=dict(starts_at=start.isoformat(),ends_at=(start+timedelta(hours=1)).isoformat())
    first=create(client,headers,d,'Appointment',recipient=d['staff'],**kwargs).json()
    second=create(client,headers,d,'Appointment',recipient=d['staff'],**kwargs).json()
    def accept(m):
        try:
            with pool_manager.tenant_transaction(d['staff'],d['tenant']) as conn:
                conn.execute('SELECT cmd_update_workspace_activity(%s,1,%s)',(m['activity_id'],'Accept'))
            return 'ok'
        except psycopg.Error as exc:
            assert 'already has a confirmed appointment' in str(exc);return 'overlap'
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(accept,[first,second]))==['ok','overlap']


def test_meeting_note_access_revocation_and_cross_tenant_rejected(documents_case):
    d,client,headers,staff,sh=documents_case;m=completed(documents_case);assert notes(staff,sh,m).status_code==200
    tid=h._create_unique_tenant('t_notes_other');uid=h._create_user(tid+'@example.test')
    h._create_staff_member(tid,uid,tid+'@example.test',['AdviserOperator'])
    other,oh=h._authenticated_client(uid,tid)
    assert notes(other,oh,m,4).status_code in (403,404)
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE portal_access_grants SET is_revoked=true,revoked_at=now() WHERE tenant_id=%s AND user_id=%s',(d['tenant'],d['user']))
    assert client.get('/api/activities').status_code==403
    assert notes(client,headers,m,4).status_code==403


def test_responding_acknowledges_only_personal_related_notification(documents_case):
    d,client,headers,staff,sh=documents_case;m=meeting(d,client,headers)
    before=staff.get('/api/activities').json()['items']
    note=next(i for i in before if i['kind']=='Notification' and i['meeting_data']['activity_id']==m['activity_id'])
    assert note['status']=='Unread'
    assert action(staff,sh,m,'Accept').status_code==200
    after=staff.get('/api/activities').json()['items']
    assert next(i for i in after if i['activity_id']==note['activity_id'])['status']=='Read'
    assert any(i['kind']=='Notification' and i['status']=='Unread' and i['meeting_data']['activity_id']==m['activity_id'] for i in client.get('/api/activities').json()['items'])
