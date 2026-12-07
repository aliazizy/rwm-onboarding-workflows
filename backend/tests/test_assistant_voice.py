"""Voice is an authenticated ephemeral transcription, never an assistant action."""
import httpx
import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException
from backend.app.main import app
from backend.app.config import get_settings
from backend.app.api import assistant_voice as voice
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case

setup_test_pools=h.setup_test_pools
invitation_security_case=h.invitation_security_case
AUDIO=b'\x1aE\xdf\xa3'+b'synthetic audio fixture'


def enabled(monkeypatch):
    s=get_settings()
    monkeypatch.setattr(s,'VOICE_PROVIDER','remote')
    for key,value in [('VOICE_ENABLED',True),('VOICE_MODEL','synthetic-model'),('VOICE_BASE_URL','https://speech.example.test/v1')]:monkeypatch.setattr(s,key,value)
    from pydantic import SecretStr
    monkeypatch.setattr(s,'VOICE_API_KEY',SecretStr('synthetic-secret'))
    return s


def send(c,hdr=None,content=AUDIO,mime='audio/webm',consent='true'):
    return c.post('/api/assistant/voice/transcribe',content=content,headers={**(hdr or {}),'Content-Type':mime,'X-Voice-Consent':consent})


def test_auth_csrf_missing_and_revoked_tenant_never_transcribe(documents_case,monkeypatch):
    d,c,headers,staff,sh=documents_case;enabled(monkeypatch);calls=[]
    monkeypatch.setattr(voice,'transcribe',lambda *a:calls.append(a) or 'Hello')
    anonymous=TestClient(app)
    assert send(anonymous).status_code==401
    assert send(c).status_code==403
    no_tenant,nh=h._authenticated_client(d['user'],None)
    assert send(no_tenant,nh).status_code==403
    outsider=h._create_user('voice.outside.'+d['tenant']+'@example.test')
    other,oh=h._authenticated_client(outsider,d['tenant'])
    assert send(other,oh).status_code==403
    assert not calls
    before=c.get('/api/cases/'+d['case']['case_id']+'/intake').json()['revision']
    for actor,hdr in [(c,headers),(staff,sh)]:
        r=send(actor,hdr);assert r.status_code==200,r.text
        assert r.json()=={'text':'Hello','requires_review':True}
        assert r.headers['cache-control']=='no-store'
    assert c.get('/api/cases/'+d['case']['case_id']+'/intake').json()['revision']==before
    import psycopg
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute('UPDATE public.portal_access_grants SET is_revoked=TRUE WHERE tenant_id=%s AND user_id=%s', (d['tenant'], d['user']))
    assert send(c,headers).status_code==403
    assert len(calls)==2


def test_disabled_consent_invalid_and_oversized_audio_block_provider(documents_case,monkeypatch):
    _,c,headers,_,_=documents_case;calls=[]
    monkeypatch.setattr(voice,'transcribe',lambda *a:calls.append(a) or 'Hello')
    monkeypatch.setattr(get_settings(),'VOICE_ENABLED',False)
    assert not c.get('/api/assistant/voice/capabilities').json()['enabled']
    assert send(c,headers).status_code==503
    s=enabled(monkeypatch)
    assert send(c,headers,consent='false').status_code==422
    assert send(c,headers,content=b'').status_code==422
    assert send(c,headers,content=b'fake').status_code==422
    assert send(c,headers,mime='text/html').status_code==415
    assert send(c,headers,content=AUDIO+b'x'*voice.MAX_AUDIO_BYTES).status_code==413
    monkeypatch.setattr(s,'VOICE_BASE_URL','http://unapproved.example.test')
    assert send(c,headers).status_code==503
    assert not calls


@pytest.mark.parametrize('body',[{'text':' '},{'text':123},{'text':'x'*2001},{'unexpected':'value'}])
def test_provider_failure_or_invalid_text_is_safe(body,monkeypatch):
    s=enabled(monkeypatch)
    class Fake:
        def __init__(self,**kw):assert kw['follow_redirects'] is False
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kw):return httpx.Response(200,json=body,request=httpx.Request('POST','https://speech.example.test'))
    monkeypatch.setattr(voice.httpx,'Client',Fake)
    with pytest.raises(HTTPException) as error:voice.transcribe(AUDIO,'audio/webm',s)
    assert error.value.status_code==503
    assert 'synthetic-secret' not in str(error.value.detail)


def test_provider_receives_only_audio_and_model_returns_plain_text(monkeypatch):
    s=enabled(monkeypatch);seen={}
    class Fake:
        def __init__(self,**kw):seen.update(kw)
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kw):
            seen.update(url=url,**kw)
            return httpx.Response(200,json={'text':'  Arrange a meeting  '},request=httpx.Request('POST',url))
    monkeypatch.setattr(voice.httpx,'Client',Fake)
    assert voice.transcribe(AUDIO,'audio/webm',s)=='Arrange a meeting'
    assert seen['url']=='https://speech.example.test/v1/audio/transcriptions'
    assert seen['files']=={'file':('dictation.webm',AUDIO,'audio/webm')}
    assert seen['data']=={'model':'synthetic-model','response_format':'json'}
    assert 'json' not in seen


def test_local_mode_is_development_only_and_never_calls_remote(monkeypatch):
    from backend.app import local_speech
    s=enabled(monkeypatch)
    monkeypatch.setattr(s,'VOICE_PROVIDER','local')
    monkeypatch.setattr(s,'VOICE_LOCAL_MODEL_PATH','/synthetic/local-model')
    monkeypatch.setattr(local_speech,'local_available',lambda p:p=='/synthetic/local-model')
    monkeypatch.setattr(local_speech,'transcribe_local',lambda audio,path:'Locally transcribed text')
    monkeypatch.setattr(voice.httpx,'Client',lambda **kw:pytest.fail('Local speech must not use a remote provider'))
    for env in ['staging','production']:
        monkeypatch.setattr(s,'APP_ENV',env)
        assert not voice.available(s)
        with pytest.raises(HTTPException):voice.transcribe(AUDIO,'audio/webm',s)
    monkeypatch.setattr(s,'APP_ENV','development')
    assert voice.available(s)
    assert voice.transcribe(AUDIO,'audio/webm',s)=='Locally transcribed text'
    monkeypatch.setattr(local_speech,'local_available',lambda _:False)
    assert not voice.available(s)


def test_local_transcription_review_text_length_and_concurrency(monkeypatch):
    from types import SimpleNamespace
    from backend.app import local_speech
    monkeypatch.setattr(local_speech,'_decode_limited',lambda _:object())
    calls=[]
    class Model:
        def transcribe(self,samples,**kw):
            assert kw=={'language':'en','beam_size':1,'condition_on_previous_text':False}
            return [SimpleNamespace(text=' Hello '),SimpleNamespace(text=' world ')],None
    monkeypatch.setattr(local_speech,'_model',lambda path:calls.append(path) or Model())
    assert local_speech.transcribe_local(AUDIO,'cached-model')=='Hello world'
    assert calls==['cached-model']
    local_speech._lock.acquire()
    try:
        with pytest.raises(HTTPException) as e:local_speech.transcribe_local(AUDIO,'cached-model')
        assert e.value.status_code==429
    finally:local_speech._lock.release()
    monkeypatch.setattr(local_speech,'_decode_limited',lambda _:(_ for _ in ()).throw(RuntimeError('private details')))
    with pytest.raises(HTTPException) as e:local_speech.transcribe_local(AUDIO,'cached-model')
    assert e.value.status_code==503 and 'private details' not in str(e.value.detail)
    assert local_speech._lock.acquire(blocking=False)
    local_speech._lock.release()
