import base64
import httpx
import psycopg
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from backend.tests.test_phase3_client_invitations_and_intake import (setup_test_pools, invitation_security_case, _authenticated_client, _phase3_dbname, _create_unique_tenant)
from backend.app.config import get_settings
from backend.app.db.pools import pool_manager
from backend.app.invitations.service import accept_invitation
from backend.app.main import app
from backend.scripts.db import get_bootstrap_dsn


@pytest.fixture
def scenario(invitation_security_case,monkeypatch):
    data=invitation_security_case
    with pool_manager.tenant_transaction(data['user'],data['tenant']) as conn:accept_invitation(conn,data['invitation']['invitation_id'])
    client,headers=_authenticated_client(data['user'],data['tenant'])
    settings=get_settings()
    monkeypatch.setattr(settings,'INTAKE_AI_ENABLED',True);monkeypatch.setattr(settings,'AI_API_KEY',SecretStr('synthetic-key'));monkeypatch.setattr(settings,'AI_MODEL','synthetic-vision')
    called=[]
    def extract(files,schema,settings):
        called.append(schema)
        return [{'step_key':'personal_details','field_key':'first_name','field_value':'Taylor','source':{'name':'test.pdf','file':0,'page':1,'quote':'Taylor'}}]
    monkeypatch.setattr('backend.app.api.intake_assistant.extract_suggestions',extract)
    url='/api/cases/'+data['case']['case_id']+'/intake-assistant'
    payload={'consent':True,'expected_revision':1,'files':[{'name':'test.pdf','content':base64.b64encode(b'%PDF-synthetic').decode()}]}
    return data,client,headers,url,payload,called


def test_review_then_save_and_resume_with_stale_protection(scenario):
    data,client,headers,url,body,called=scenario
    before=client.get(url.replace('/intake-assistant','/intake')).json()
    body['expected_revision']=before['revision']
    result=client.post(url,headers=headers,json=body)
    assert result.status_code==200 and result.headers['cache-control']=='no-store'
    assert called==[before['schema']] and result.json()['persisted'] is False
    after=client.get(url.replace('/intake-assistant','/intake')).json()
    assert after['responses']==before['responses'] and after['revision']==before['revision']
    # Client edits Taylor to Alex before accepting; save uses existing guarded command.
    saved=client.put(url.replace('/intake-assistant','/intake'),headers=headers,json={'expected_revision':before['revision'],'responses':[{'step_key':'personal_details','field_key':'first_name','field_value':'Alex'}]})
    assert saved.status_code==200
    resumed=client.get(url.replace('/intake-assistant','/intake')).json()
    assert any(x['field_value']=='Alex' for x in resumed['responses'])
    assert client.post(url,headers=headers,json=body).status_code==409
    assert client.put(url.replace('/intake-assistant','/intake'),headers=headers,json={'expected_revision':before['revision'],'responses':[]}).status_code==409


def test_auth_csrf_case_and_tenant_denials_precede_provider(scenario):
    data,client,headers,url,body,called=scenario
    assert TestClient(app).post(url,json=body).status_code in (401,403)
    assert client.post(url,json=body).status_code==403
    assert client.post(url,headers={'X-CSRF-Token':'wrong'},json=body).status_code==403
    assert client.post(url.replace(data['case']['case_id'],data['other_case']['case_id']),headers=headers,json=body).status_code==403
    other,oh=_authenticated_client(data['other_staff'],data['tenant'])
    with psycopg.connect(get_bootstrap_dsn(_phase3_dbname)) as c:c.execute("UPDATE staff_memberships SET team_scope='ASSIGNED_ONLY' WHERE user_id=%s",(data['other_staff'],))
    assert other.post(url,headers=oh,json=body).status_code==403
    other_tenant=_create_unique_tenant('t_prefill_other')
    other,oh=_authenticated_client(data['user'],other_tenant)
    assert other.post(url,headers=oh,json=body).status_code==403
    no_tenant,nh=_authenticated_client(data['user'],None)
    assert no_tenant.post(url,headers=nh,json=body).status_code==403
    assert called==[]


def test_consent_disabled_readonly_and_provider_failures(scenario,monkeypatch):
    data,client,headers,url,body,called=scenario
    assert client.post(url,headers=headers,json={**body,'consent':False}).status_code==422
    settings=get_settings();monkeypatch.setattr(settings,'INTAKE_AI_ENABLED',False)
    assert client.get(url).json()['enabled'] is False
    assert client.post(url,headers=headers,json=body).status_code==503
    assert called==[]
    monkeypatch.setattr(settings,'INTAKE_AI_ENABLED',True)
    def broken(*a):raise httpx.ReadTimeout('private provider data must never reach client')
    monkeypatch.setattr('backend.app.api.intake_assistant.extract_suggestions',broken)
    response=client.post(url,headers=headers,json=body)
    assert response.status_code==502 and 'private provider data' not in response.text
    with psycopg.connect(get_bootstrap_dsn(_phase3_dbname)) as c:c.execute("UPDATE onboarding_cases SET case_state='Submitted' WHERE case_id=%s",(data['case']['case_id'],))
    assert client.post(url,headers=headers,json=body).status_code in (403,409)


def test_upload_body_limit_and_revoked_client_access(scenario,monkeypatch):
    data,client,headers,url,body,called=scenario
    monkeypatch.setattr('backend.app.api.intake_assistant.MAX_REQUEST',100)
    assert client.post(url,headers=headers,json=body).status_code==413
    assert called==[]
    with psycopg.connect(get_bootstrap_dsn(_phase3_dbname)) as c:
        c.execute("UPDATE portal_access_grants SET is_revoked=true WHERE tenant_id=%s AND user_id=%s",(data['tenant'],data['user']))
    assert client.get(url).status_code==403


def test_real_upload_validation_runs_before_provider(scenario,monkeypatch):
    data,client,headers,url,body,called=scenario
    from backend.app.intake.extraction import extract_suggestions
    monkeypatch.setattr('backend.app.api.intake_assistant.extract_suggestions',extract_suggestions)
    response=client.post(url,headers=headers,json={**body,'files':[]})
    assert response.status_code==422 and 'one and five' in response.text


def test_sequential_reviewed_chat_saves_preserve_answers_and_do_not_infer_preferences(scenario):
    data, client, headers, url, body, called = scenario
    intake_url = url.replace('/intake-assistant', '/intake')
    current = client.get(intake_url).json()
    first = client.put(intake_url, headers=headers, json={
        'expected_revision': current['revision'],
        'responses': [{'step_key': 'personal_details', 'field_key': 'first_name', 'field_value': 'Taylor Reviewed'}],
    })
    assert first.status_code == 200
    body['expected_revision'] = first.json()['revision']
    assert client.post(url, headers=headers, json=body).status_code == 200
    # Reading a second document is read-only; only an explicit confirmation saves.
    assert client.get(intake_url).json()['revision'] == body['expected_revision']
    second = client.put(intake_url, headers=headers, json={
        'expected_revision': body['expected_revision'],
        'responses': [{'step_key': 'personal_details', 'field_key': 'last_name', 'field_value': 'Synthetic'}],
    })
    assert second.status_code == 200
    current = client.get(intake_url).json()
    answers = {(r['step_key'], r['field_key']): r['field_value'] for r in current['responses']}
    assert answers[('personal_details', 'first_name')] == 'Taylor Reviewed'
    assert answers[('personal_details', 'last_name')] == 'Synthetic'
    assert ('investment_objectives', 'esg_preference') not in answers
    assert client.put(intake_url, headers=headers, json={
        'expected_revision': current['revision'],
        'responses': [{'step_key': 'investment_objectives', 'field_key': 'esg_preference', 'field_value': False}],
    }).status_code == 200
    assert any(r['field_key'] == 'esg_preference' and r['field_value'] is False for r in client.get(intake_url).json()['responses'])
