"""Cloud storage regressions use real PostgreSQL guards and a deterministic fake blob adapter."""
import hashlib
from types import SimpleNamespace
import psycopg
import pytest
from pydantic import ValidationError
from backend.app.config import Settings, get_settings
from backend.app.db.pools import pool_manager
from backend.app.documents import blob_storage
from backend.app.documents.service import upload_case_document
from backend.tests import test_phase3_client_invitations_and_intake as h
from backend.tests.test_phase4_documents import documents_case, upload, PDF
from backend.tests.test_formal_review import full_case
from backend.tests import test_formal_review as formal

setup_test_pools = h.setup_test_pools
invitation_security_case = h.invitation_security_case

class MemoryBlobs:
    def __init__(self):
        self.objects = {}; self.puts = []; self.gets = []; self.fail_put = False
    def put(self, key, content, mime):
        blob_storage.blob_name(key)
        self.puts.append(key)
        if self.fail_put:
            raise blob_storage.DocumentStorageError("Synthetic Azure failure with private internal details")
        assert key not in self.objects, "Document versions must never overwrite a blob"
        self.objects[key] = bytes(content)
    def get(self, key, size):
        self.gets.append(key)
        if key not in self.objects:
            raise blob_storage.DocumentStorageError("Missing private object")
        return self.objects[key][:size + 1]

@pytest.fixture(autouse=True)
def azure_store(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_BACKEND", "azure")
    store = MemoryBlobs()
    monkeypatch.setattr(blob_storage, "get_document_store", lambda: store)
    return store

def metadata(d, cid):
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        return conn.execute("SELECT document_id,blob_storage_key,sha256_hash FROM case_documents WHERE tenant_id=%s AND case_id=%s ORDER BY created_at,document_id",(d['tenant'],cid)).fetchall()

def test_azure_upload_download_replacements_keep_metadata_and_no_db_payload(documents_case, azure_store):
    d, client, headers, staff, sh = documents_case; cid=d['case']['case_id']
    first=upload(client,headers,cid,1).json()
    second=upload(client,headers,cid,first['revision'],predecessor=first['document_id'],content=PDF+b'\nReplacement').json()
    rows=metadata(d,cid)
    assert len(rows)==2 and all(row[1].startswith('azure:v1/') for row in rows)
    assert all(d['email'] not in key for key in azure_store.objects)
    assert len(azure_store.objects)==2
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        assert conn.execute("SELECT count(*) FROM auth.case_document_content WHERE tenant_id=%s AND document_id=ANY(%s)",(d['tenant'],[first['document_id'],second['document_id']])).fetchone()[0]==0
    for doc,payload in [(first,PDF),(second,PDF+b'\nReplacement')]:
        for actor in (client,staff):
            r=actor.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download")
            assert r.status_code==200 and r.content==payload
            assert r.headers['cache-control']=='no-store'
            assert r.headers['x-content-type-options']=='nosniff'
            assert r.headers['content-security-policy']=='sandbox'
            assert r.headers['content-disposition'].startswith('attachment;')
    assert 'storage_key' not in first and 'storage_key' not in second

@pytest.mark.parametrize('failure',["signature","stale","csrf","category"])
def test_invalid_requests_never_reach_azure(documents_case,azure_store,failure):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    kwargs={'content':b'not PDF'} if failure=='signature' else {'revision':99} if failure=='stale' else {'category':'NOT_CONFIGURED'} if failure=='category' else {}
    revision=kwargs.pop('revision',1)
    r=upload(c,{} if failure=='csrf' else ch,cid,revision,**kwargs)
    assert r.status_code in (403,409,422)
    assert not azure_store.puts and not metadata(d,cid)


def test_other_client_and_cross_tenant_cannot_upload_or_download_cloud_payload(documents_case,azure_store):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    doc=upload(c,ch,cid,1).json(); key=metadata(d,cid)[0][1]
    u=h._create_user(f'blob-outsider.{cid}@example.test')
    h._create_staff_member(d['tenant'],u,f'blob-outsider.{cid}@example.test',['AdviserOperator'])
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("UPDATE staff_memberships SET team_scope='ASSIGNED_ONLY' WHERE tenant_id=%s AND user_id=%s",(d['tenant'],u))
    from backend.app.invitations.service import accept_invitation
    other_user=h._create_user(f"client.other.{d['tenant']}@example.com")
    with pool_manager.tenant_transaction(other_user,d['tenant']) as conn:
        accept_invitation(conn,d['other_invitation']['invitation_id'])
    other_client,other_headers=h._authenticated_client(other_user,d['tenant'])
    assert other_client.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download").status_code==403
    assert upload(other_client,other_headers,cid,doc['revision'],predecessor=doc['document_id']).status_code==403
    other,oh=h._authenticated_client(u,d['tenant'])
    assert other.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download").status_code==403
    assert upload(other,oh,cid,doc['revision'],predecessor=doc['document_id']).status_code==403
    tenant=h._create_unique_tenant('t_blob_other');uid=h._create_user(f'blob-other.{cid}@example.test')
    h._create_staff_member(tenant,uid,f'blob-other.{cid}@example.test',['TenantAdmin'])
    other,oh=h._authenticated_client(uid,tenant)
    assert other.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download").status_code in (403,404)
    assert upload(other,oh,cid,doc['revision'],predecessor=doc['document_id']).status_code in (403,404)
    assert len(azure_store.puts)==1 and not azure_store.gets
    assert key in azure_store.objects


def test_azure_failure_rolls_back_replacement_revision_history_and_audit(documents_case,azure_store):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    first=upload(c,ch,cid,1).json()
    before=c.get(f'/api/cases/{cid}/documents').json()
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        count=conn.execute('SELECT count(*) FROM case_transition_audits WHERE tenant_id=%s AND case_id=%s',(d['tenant'],cid)).fetchone()[0]
    azure_store.fail_put=True
    failed=upload(c,ch,cid,first['revision'],predecessor=first['document_id'])
    assert failed.status_code==503 and 'internal details' not in failed.text
    assert c.get(f'/api/cases/{cid}/documents').json()==before
    assert len(metadata(d,cid))==1 and len(azure_store.objects)==1
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        assert conn.execute('SELECT count(*) FROM case_transition_audits WHERE tenant_id=%s AND case_id=%s',(d['tenant'],cid)).fetchone()[0]==count
    assert c.get(f"/api/cases/{cid}/documents/{first['document_id']}/download").content==PDF

@pytest.mark.parametrize('corruption',['missing','hash','size'])
def test_missing_or_corrupt_blob_fails_closed_without_serving_bytes(documents_case,azure_store,corruption):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id'];doc=upload(c,ch,cid,1).json();key=metadata(d,cid)[0][1]
    if corruption=='missing':del azure_store.objects[key]
    elif corruption=='hash':azure_store.objects[key]=b'X'*len(PDF)
    else:azure_store.objects[key]=PDF+b'extra'
    response=c.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download")
    assert response.status_code==503 and 'attachment' not in response.headers.get('content-disposition','')


def test_legacy_postgres_download_works_after_switch_and_no_cloud_call(documents_case,azure_store,monkeypatch):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    monkeypatch.setattr(get_settings(),'DOCUMENT_STORAGE_BACKEND','postgres')
    doc=upload(c,ch,cid,1).json()
    monkeypatch.setattr(get_settings(),'DOCUMENT_STORAGE_BACKEND','azure')
    r=c.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download")
    assert r.status_code==200 and r.content==PDF and not azure_store.gets and not azure_store.puts


def test_missing_tenant_direct_sql_and_raw_locator_writes_denied(documents_case):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    with pool_manager.user_transaction(d['user']) as conn:
        with pytest.raises(psycopg.Error):
            with conn.transaction():conn.execute('SELECT cmd_prepare_azure_case_document(%s,1,%s,%s,%s,%s,NULL)',(cid,'PROOF_OF_IDENTITY','id.pdf','application/pdf',PDF))
        with pytest.raises(psycopg.Error):
            with conn.transaction():conn.execute('SELECT * FROM app_get_case_document_storage(%s,%s)',(cid,'doc_missing'))
    with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():conn.execute("UPDATE case_documents SET blob_storage_key='azure:forged'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("INSERT INTO case_documents SELECT * FROM case_documents LIMIT 0")


def test_full_formal_review_works_with_azure_and_post_submission_uploads_are_blocked(full_case,azure_store):
    formal.test_full_correction_resubmission_and_atomic_activation(full_case)
    f=full_case;cid=f['case']['case_id'];count=len(azure_store.puts)
    docs=f['client'].get(f'/api/cases/{cid}/documents').json()['documents']
    r=upload(f['client'],f['ch'],cid,formal.view(f)['revision'],predecessor=docs[0]['document_id'])
    assert r.status_code==422 and len(azure_store.puts)==count
    assert all(row[1].startswith('azure:') for row in metadata(f['d'],cid))


def test_storage_configuration_rejects_insecure_origins_and_production_cli():
    for url in ['http://example.com','https://evil.example','https://acct.blob.core.windows.net/path','https://user:pass@acct.blob.core.windows.net']:
        with pytest.raises(ValidationError):Settings(_env_file=None,DOCUMENT_STORAGE_BACKEND='azure',AZURE_STORAGE_ACCOUNT_URL=url)
    with pytest.raises(ValidationError):
        Settings(_env_file=None,APP_ENV='production',SECRET_KEY='a'*40,DOCUMENT_STORAGE_BACKEND='azure',AZURE_STORAGE_ACCOUNT_URL='https://bradesdocs123.blob.core.windows.net',AZURE_STORAGE_AUTH_MODE='cli')


def test_adapter_uses_unique_private_blobs_and_bounded_downloads(monkeypatch):
    calls={}
    class FakeBlob:
        def upload_blob(self,data,**kwargs):calls['upload']=(data,kwargs)
        def download_blob(self,**kwargs):calls['download']=kwargs;return SimpleNamespace(readall=lambda:PDF)
    class FakeService:
        def __init__(self,url,**kwargs):calls['client']=(url,kwargs)
        def get_blob_client(self,container,name):calls['target']=(container,name);return FakeBlob()
    monkeypatch.setattr(blob_storage,'BlobServiceClient',FakeService)
    monkeypatch.setattr(blob_storage,'AzureCliCredential',lambda **kw:'cli-credential')
    store=blob_storage.AzureDocumentStore('https://bradesdocs123.blob.core.windows.net','documents','cli')
    key='azure:v1/tenants/74657374/cases/63617365/documents/doc_'+'a'*32+'/'+hashlib.sha256(PDF).hexdigest()
    store.put(key,PDF,'application/pdf');assert store.get(key,len(PDF))==PDF
    assert calls['target']==('documents',key.removeprefix('azure:'))
    assert calls['upload'][1]['overwrite'] is False
    assert calls['upload'][1]['content_settings'].cache_control=='no-store'
    assert calls['download']['length']==len(PDF)+1
    for invalid in ['https://other/blob','azure:../other','azure:v1/tenants/../cases/x']:
        with pytest.raises(blob_storage.DocumentStorageError):store.put(invalid,PDF,'application/pdf')


def test_rollback_after_cloud_success_keeps_object_private_and_unreachable(documents_case,azure_store):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    with pytest.raises(RuntimeError,match='Synthetic rollback'):
        with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
            result=upload_case_document(conn,cid,1,'PROOF_OF_IDENTITY','synthetic.pdf','application/pdf',PDF)
            raise RuntimeError('Synthetic rollback')
    # Distributed commit failure must not delete a potentially committed file.
    # Unreferenced blobs are reported by the reconciliation tool, never served.
    assert len(azure_store.objects)==1 and not metadata(d,cid)
    assert c.get(f"/api/cases/{cid}/documents/{result['document_id']}/download").status_code==404
    assert not azure_store.gets


def test_reconciliation_reports_only_aged_orphans_and_missing_payloads():
    from datetime import datetime, timedelta, timezone
    from backend.scripts.audit_document_blobs import compare_inventory
    now=datetime.now(timezone.utc)
    report=compare_inventory({'azure:valid','azure:missing'}, {
        'azure:valid':now-timedelta(days=2),
        'azure:old-orphan':now-timedelta(days=2),
        'azure:in-flight':now},now)
    assert report['missing_payloads']==['azure:missing']
    assert report['unreferenced_older_than_grace_period']==['azure:old-orphan']


@pytest.mark.parametrize('tampering',['locator','size'])
def test_imported_or_corrupt_metadata_cannot_cross_blob_namespaces(documents_case,azure_store,tampering):
    d,c,ch,_,_=documents_case;cid=d['case']['case_id'];doc=upload(c,ch,cid,1).json()
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(d['tenant'],))
        if tampering=='locator':
            # Even a privileged bad import must not redirect a tenant's download.
            conn.execute("UPDATE case_documents SET blob_storage_key=replace(blob_storage_key,'/tenants/','/tenants/00') WHERE tenant_id=%s AND document_id=%s",(d['tenant'],doc['document_id']))
        else:
            conn.execute("UPDATE case_documents SET file_bytes=5242881 WHERE tenant_id=%s AND document_id=%s",(d['tenant'],doc['document_id']))
    response=c.get(f"/api/cases/{cid}/documents/{doc['document_id']}/download")
    assert response.status_code==503 and not azure_store.gets


def test_azure_payload_is_never_inserted_even_temporarily(documents_case,azure_store):
    from psycopg import sql
    d,c,ch,_,_=documents_case;cid=d['case']['case_id']
    with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
        conn.execute("CREATE FUNCTION auth.reject_transient_payload() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Azure payload must not be inserted into PostgreSQL'; END $$")
        conn.execute(sql.SQL("CREATE TRIGGER reject_transient_payload BEFORE INSERT ON auth.case_document_content FOR EACH ROW WHEN (NEW.tenant_id={}) EXECUTE FUNCTION auth.reject_transient_payload()").format(sql.Literal(d['tenant'])))
    try:
        result=upload(c,ch,cid,1)
        assert result.status_code==200,result.text
        assert len(azure_store.objects)==1
        with pool_manager.tenant_transaction(d['user'],d['tenant']) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():conn.execute("SELECT app_upload_document_payload(%s,1,'PROOF_OF_IDENTITY','id.pdf','application/pdf',%s,NULL,'azure')",(cid,PDF))
    finally:
        with psycopg.connect(h.get_bootstrap_dsn(h._phase3_dbname)) as conn:
            conn.execute('DROP TRIGGER reject_transient_payload ON auth.case_document_content')
            conn.execute('DROP FUNCTION auth.reject_transient_payload()')
