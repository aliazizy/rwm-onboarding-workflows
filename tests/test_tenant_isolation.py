"""Integration tests for database/01_core_schema.sql.

Run only against an explicitly named brades_verify_* database. Each test creates
unique synthetic tenants; existing databases and fixtures are never truncated.
Requires psycopg2-binary. Set BRADES_TEST_DB and optionally normal PG* variables.
The bootstrap connection must be able to seed fixtures; application operations
connect as the actual brades_app_user role. Fixtures are retained for inspection.
"""
import os
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg2
from psycopg2.extras import Json

DB = os.environ.get('BRADES_TEST_DB', '')
if not DB.startswith('brades_verify_'):
    raise RuntimeError('Set BRADES_TEST_DB to a dedicated brades_verify_* database')


class CoreSchemaTests(unittest.TestCase):
    def setUp(self):
        self.admin = psycopg2.connect(dbname=DB)
        self.admin.autocommit = True
        self.addCleanup(self.admin.close)
        self.t = 't_' + uuid.uuid4().hex[:20]
        self.other = 't_' + uuid.uuid4().hex[:20]
        self.a("SELECT set_config('app.current_tenant_id',%s,false)", (self.t,))
        self.users = {name: name + '_' + uuid.uuid4().hex[:20]
                      for name in ('operator', 'approver', 'second', 'client', 'inactive')}
        self.a("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES (%s,'Synthetic','Demo','GBR'),(%s,'Other','Other','GBR')", (self.t,self.other))
        for name, user in self.users.items():
            self.a('INSERT INTO auth.user_accounts(user_id,auth_email) VALUES(%s,%s)', (user,user+'@example.test'))
        for name, roles in [('operator',['CaseManager']),('approver',['ComplianceOfficer']),('second',['ComplianceOfficer']),('inactive',['ComplianceOfficer'])]:
            self.a('INSERT INTO staff_memberships(tenant_id,membership_id,user_id,staff_email,full_name,roles,is_active) VALUES(%s,%s,%s,%s,%s,%s,%s)', (self.t,name,self.users[name],name+'@example.test',name,roles,name!='inactive'))
        self.a("INSERT INTO client_parties(tenant_id,party_id,party_type,display_name) VALUES(%s,'party','JOINT_RELATIONSHIP','Demo'),(%s,'unrelated','INDIVIDUAL','Other')", (self.t,self.t))
        for person in ('one','two','stranger'):
            self.a('INSERT INTO tenant_person_profiles(tenant_id,person_id,first_name,last_name) VALUES(%s,%s,%s,\'Demo\')', (self.t,person,person))
            self.a("INSERT INTO party_participants(tenant_id,participant_id,party_id,person_id,role_type,has_signing_authority) VALUES(%s,%s,%s,%s,'PRIMARY_HOLDER',TRUE)", (self.t,person,'unrelated' if person=='stranger' else 'party',person))
        self.a("INSERT INTO service_engagements(tenant_id,engagement_id,party_id,industry_module,engagement_name) VALUES(%s,'eng','party','WEALTH','Demo')", (self.t,))
        self.a("INSERT INTO workflow_definitions(tenant_id,workflow_id,name,industry_module,target_party_type,jurisdiction_code) VALUES(%s,'wf','Demo','WEALTH','JOINT_RELATIONSHIP','GBR')", (self.t,))
        policy = {'kyc_participant_roles':['PRIMARY_HOLDER'], 'signature_document_categories':['AGREEMENT'], 'approver_roles':['ComplianceOfficer'], 'override_approver_roles':['ComplianceOfficer']}
        self.a('INSERT INTO workflow_versions(tenant_id,workflow_id,version_number,form_schema,required_checks,required_documents,approval_policy) VALUES(%s,\'wf\',1,%s,%s,%s,%s)', (self.t,Json({'required_fields':['profile.name']}),Json(['BIOMETRIC_IDENTITY','SANCTIONS_SCREENING']),Json(['AGREEMENT']),Json(policy)))
        self.a("INSERT INTO onboarding_cases(tenant_id,case_id,party_id,engagement_id,workflow_id,workflow_version,case_state,assigned_operator_id) VALUES(%s,'case','party','eng','wf',1,'InProgress','operator')", (self.t,))
        for person in ('one','two'):
            self.a("INSERT INTO case_participants(tenant_id,case_id,party_id,participant_id,is_required_signer) VALUES(%s,'case','party',%s,TRUE)", (self.t,person))
            for kind in ('BIOMETRIC_IDENTITY','SANCTIONS_SCREENING'):
                self.a("INSERT INTO verification_checks(tenant_id,check_id,case_id,participant_id,check_type,status) VALUES(%s,%s,'case',%s,%s,'Passed')", (self.t,person+'_'+kind,person,kind))
        self.a("INSERT INTO onboarding_responses(tenant_id,response_id,case_id,step_key,field_key,field_value,updated_by_user_id) VALUES(%s,'response','case','profile','name','\"Demo\"',%s)", (self.t,self.users['client']))
        self.a("INSERT INTO case_documents(tenant_id,document_id,case_id,document_family_id,doc_category,blob_storage_key,file_name,file_bytes,mime_type,sha256_hash,uploaded_by_user_id) VALUES(%s,'doc','case','family','AGREEMENT','synthetic/doc','demo.pdf',100,'application/pdf',%s,%s)", (self.t,'a'*64,self.users['client']))
        for person in ('one','two'):
            self.a("INSERT INTO case_signatures(tenant_id,signature_id,case_id,participant_id,document_id,document_sha256,signer_user_id,signer_capacity,signature_type,signature_evidence) VALUES(%s,%s,'case',%s,'doc',%s,%s,'HOLDER','ELECTRONIC','{}')", (self.t,person,person,'a'*64,self.users['client']))
        self.a("INSERT INTO portal_access_grants(tenant_id,grant_id,user_id,party_id,engagement_id,granted_capacity,scope_permissions) VALUES(%s,'grant',%s,'party','eng','HOLDER',ARRAY['SUBMIT_ONBOARDING'])", (self.t,self.users['client']))

    def a(self, sql, params=()):
        with self.admin.cursor() as c:
            c.execute(sql, params)
            return c.fetchall() if c.description else c.rowcount

    def connect(self):
        c = psycopg2.connect(dbname=DB,user='brades_app_user')
        self.addCleanup(c.close)
        return c

    def context(self,c,user='approver',tenant=None):
        with c.cursor() as cur:
            cur.execute("SELECT set_config('app.current_tenant_id',%s,true),set_config('app.current_user_id',%s,true)", (tenant or self.t,self.users.get(user,user)))
            cur.execute("SET LOCAL statement_timeout='8s'")

    def call(self,sql,params=(),user='approver',tenant=None):
        c=self.connect()
        try:
            self.context(c,user,tenant)
            with c.cursor() as cur:
                cur.execute(sql,params)
                result=cur.fetchall() if cur.description else cur.rowcount
            c.commit()
            return result
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def rejected(self,sql,params=(),message=None,code=None,user='approver',tenant=None):
        with self.assertRaises(psycopg2.Error) as caught:
            self.call(sql,params,user,tenant)
        if message:
            self.assertIn(message,str(caught.exception))
        if code:
            self.assertEqual(caught.exception.pgcode,code)

    def review(self):
        if self.a("SELECT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='onboarding_cases' AND column_name='compliance_assignee_id')")[0][0]:
            # Bootstrap assignment for shared baseline/head fixtures; command permission
            # and assignment audit behavior have dedicated formal-review regressions.
            self.a("UPDATE onboarding_cases SET review_started_by='operator',compliance_assignee_id='approver' WHERE tenant_id=%s",(self.t,))
        self.call('SELECT cmd_submit_case(%s,%s)',('case',1),user='client')
        return self.call('SELECT cmd_begin_review(%s,%s)',('case',2),user='operator')[0][0]

    def approve(self,review,user='approver'):
        return self.call('SELECT cmd_approve_case(%s,%s,%s,%s)',('case',review['revision'],review['snapshot_hash'],'Synthetic approval'),user=user)

    def state(self):
        return self.a("SELECT c.case_state,e.status,(SELECT count(*) FROM case_approvals a WHERE a.tenant_id=c.tenant_id),(SELECT count(*) FROM case_transition_audits a WHERE a.tenant_id=c.tenant_id) FROM onboarding_cases c JOIN service_engagements e USING(tenant_id,engagement_id) WHERE c.tenant_id=%s",(self.t,))[0]

    def test_role_function_and_rls_metadata(self):
        roles=self.a("SELECT rolname,rolsuper,rolbypassrls,rolcanlogin FROM pg_roles WHERE rolname IN ('brades_app_user','brades_command_owner')")
        self.assertEqual(len(roles),2)
        for name,superuser,bypass,login in roles:
            self.assertFalse(superuser); self.assertFalse(bypass)
            if name=='brades_command_owner': self.assertFalse(login)
        functions=self.a("SELECT p.proname,r.rolname,p.proconfig,EXISTS(SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee=0 AND privilege_type='EXECUTE') FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.prosecdef")
        self.assertGreater(len(functions),5)
        for name,owner,config,public in functions:
            self.assertEqual(owner,'brades_command_owner',name)
            self.assertIn('search_path=pg_catalog, public, pg_temp',config,name)
            self.assertFalse(public,name)
        tables=self.a("SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r' AND c.relname<>'verification_check_types'")
        self.assertEqual(len(tables),22)
        for name,enabled,forced in tables: self.assertTrue(enabled and forced,name)

    def test_auth_and_sensitive_writes_denied(self):
        for sql in ["SELECT * FROM auth.user_accounts", "UPDATE auth.user_accounts SET is_suspended=FALSE", "UPDATE staff_memberships SET roles=ARRAY['TenantAdmin']", "UPDATE onboarding_cases SET case_state='Approved'", "UPDATE service_engagements SET status='ACTIVE'", "DELETE FROM case_transition_audits", "UPDATE case_transition_audits SET to_state='Approved'", "UPDATE workflow_versions SET required_checks='[]'", "INSERT INTO case_approvals(tenant_id) VALUES('forged')", "INSERT INTO case_transition_audits(tenant_id) VALUES('forged')", "UPDATE verification_checks SET status='Passed'", "SELECT compute_case_snapshot('x','x')"]:
            with self.subTest(sql=sql): self.rejected(sql,code='42501')

    def test_context_resets_and_missing_context_fails_closed(self):
        c=self.connect()
        for finish in (c.commit,c.rollback):
            self.context(c)
            with c.cursor() as cur:
                cur.execute('SELECT count(*) FROM tenants'); self.assertEqual(cur.fetchone()[0],1)
            finish()
            with c.cursor() as cur:
                cur.execute("SELECT NULLIF(current_setting('app.current_tenant_id',true),''),NULLIF(current_setting('app.current_user_id',true),'')")
                self.assertEqual(cur.fetchone(),(None,None))
                cur.execute('SELECT count(*) FROM tenants'); self.assertEqual(cur.fetchone()[0],0)
            c.rollback()
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            with c.cursor() as cur: cur.execute("INSERT INTO client_parties(tenant_id,party_id,party_type,display_name) VALUES('x','x','INDIVIDUAL','X')")
        c.rollback()
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            with c.cursor() as cur: cur.execute("SELECT cmd_begin_review('case',1)")
        c.rollback()

    def test_cross_tenant_reads_writes_and_command_identity(self):
        self.assertEqual(self.call('SELECT tenant_id FROM tenants'),[(self.t,)])
        self.rejected("INSERT INTO client_parties(tenant_id,party_id,party_type,display_name) VALUES(%s,'bad','INDIVIDUAL','X')",(self.other,),code='42501')
        self.rejected("SELECT cmd_begin_review('case',1)",tenant=self.other,message='ACTOR_NOT_ACTIVE_MEMBER',code='42501')
        self.rejected("SELECT cmd_begin_review('case',1)",user='inactive',message='ACTOR_NOT_ACTIVE_MEMBER',code='42501')
        self.assertEqual(self.call('UPDATE client_parties SET display_name=\'bad\' WHERE tenant_id=%s',(self.other,)),0)

    def test_unrelated_and_nonexistent_participants_rejected(self):
        for party,person in [('party','stranger'),('unrelated','stranger'),('party','ghost')]:
            with self.subTest(party=party,person=person):
                self.rejected("INSERT INTO case_participants(tenant_id,case_id,party_id,participant_id) VALUES(%s,'case',%s,%s)",(self.t,party,person),code='23503')
        self.rejected("INSERT INTO verification_checks(tenant_id,check_id,case_id,participant_id,check_type) VALUES(%s,'ghost','case','ghost','BIOMETRIC_IDENTITY')",(self.t,),code='23503')
        self.assertEqual(self.call('SELECT count(*) FROM verification_checks')[0][0],4)

    def test_complete_client_submit_review_approve_and_audit(self):
        r=self.review(); self.approve(r)
        self.assertEqual(self.state(),('Approved','ACTIVE',1,3))
        self.assertTrue(self.call("SELECT verify_case_audit_chain('case')")[0][0])
        self.a("UPDATE case_transition_audits SET event_payload='{\"tampered\":true}' WHERE tenant_id=%s AND trigger_action='APPROVE'",(self.t,))
        self.assertFalse(self.call("SELECT verify_case_audit_chain('case')")[0][0])

    def test_submission_requires_all_evidence(self):
        # Each omission is tested alone, then restored, within this fixture.
        omissions=[("DELETE FROM case_signatures WHERE tenant_id=%s AND signature_id='two'",'SIGNATURE_MISSING'),("DELETE FROM verification_checks WHERE tenant_id=%s AND check_id='two_BIOMETRIC_IDENTITY'",'CHECK_MISSING'),("UPDATE case_documents SET is_superseded=TRUE WHERE tenant_id=%s",'DOCUMENT_MISSING'),("DELETE FROM onboarding_responses WHERE tenant_id=%s",'FIELD_MISSING')]
        for mutation,reason in omissions:
            with self.subTest(reason=reason):
                self.admin.autocommit=False
                try:
                    self.a(mutation,(self.t,))
                    # Query as bootstrap here only to observe uncommitted omission;
                    # rollback fixture and test command separately with committed omission below.
                    self.a("SELECT set_config('app.current_tenant_id',%s,true)",(self.t,))
                    missing=self.a("SELECT case_missing_requirements(%s,'case','SUBMIT')",(self.t,))[0][0]
                    self.assertTrue(any(reason in x for x in missing),missing)
                finally:
                    self.admin.rollback(); self.admin.autocommit=True
        self.a("DELETE FROM verification_checks WHERE tenant_id=%s AND check_id='two_BIOMETRIC_IDENTITY'",(self.t,))
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='CHECK_MISSING')
        self.assertEqual(self.state(),('InProgress','PENDING_ONBOARDING',0,0))

    def test_approval_missing_check_rolls_back(self):
        r=self.review()
        # Bootstrap simulates corrupt/imported evidence; app edits are independently denied.
        self.a('SET session_replication_role = replica')
        try: self.a("DELETE FROM verification_checks WHERE tenant_id=%s AND check_id='two_BIOMETRIC_IDENTITY'",(self.t,))
        finally: self.a('SET session_replication_role = origin')
        # Re-pin hash as bootstrap to reach completeness validation instead of snapshot check.
        h=self.a("SELECT compute_case_snapshot(%s,'case')",(self.t,))[0][0]
        self.a('UPDATE onboarding_cases SET snapshot_hash=%s WHERE tenant_id=%s',(h,self.t)); r['snapshot_hash']=h
        with self.assertRaisesRegex(psycopg2.Error,'CHECK_MISSING'): self.approve(r)
        self.assertEqual(self.state(),('UnderReview','PENDING_ONBOARDING',0,2))

    def test_stale_null_wrong_hash_and_actor_fail_without_side_effects(self):
        r=self.review()
        attempts=[('case',None,r['snapshot_hash'],'INVALID_INPUT'),('case',r['revision'],None,'INVALID_INPUT'),('case',99,r['snapshot_hash'],'STALE_REVISION'),('case',r['revision'],'wrong','SNAPSHOT_MISMATCH')]
        for case,rev,h,reason in attempts:
            self.rejected('SELECT cmd_approve_case(%s,%s,%s,\'test\')',(case,rev,h),message=reason)
            self.assertEqual(self.state(),('UnderReview','PENDING_ONBOARDING',0,2))
        with self.assertRaisesRegex(psycopg2.Error,'NOT_AUTHORIZED'): self.approve(r,user='operator')
        with self.assertRaisesRegex(psycopg2.Error,'ACTOR_NOT_ACTIVE_MEMBER|NOT_AUTHORIZED'): self.approve(r,user='client')
        self.a("UPDATE staff_memberships SET roles=ARRAY['CaseManager','ComplianceOfficer'] WHERE tenant_id=%s AND membership_id='operator'",(self.t,))
        with self.assertRaisesRegex(psycopg2.Error,'SEPARATION_OF_DUTIES'): self.approve(r,user='operator')
        self.assertEqual(self.state(),('UnderReview','PENDING_ONBOARDING',0,2))

    def test_review_evidence_edits_are_blocked(self):
        self.review()
        self.rejected("UPDATE onboarding_responses SET field_value='\"Changed\"' WHERE tenant_id=%s",(self.t,),message='CASE_NOT_EDITABLE')
        self.rejected("DELETE FROM case_participants WHERE tenant_id=%s",(self.t,),message='CASE_NOT_EDITABLE')

    def test_snapshot_detects_changed_evidence(self):
        r=self.review()
        self.a('SET session_replication_role = replica')
        try: self.a("UPDATE onboarding_responses SET field_value='\"changed\"' WHERE tenant_id=%s",(self.t,))
        finally: self.a('SET session_replication_role = origin')
        with self.assertRaisesRegex(psycopg2.Error,'SNAPSHOT_MISMATCH'): self.approve(r)
        self.assertEqual(self.state(),('UnderReview','PENDING_ONBOARDING',0,2))

    def test_sanctions_cannot_use_alternative_override_label(self):
        self.a("UPDATE verification_checks SET status='NeedsReview' WHERE tenant_id=%s AND check_type='SANCTIONS_SCREENING'",(self.t,))
        self.review()
        self.rejected("SELECT cmd_request_override('one_SANCTIONS_SCREENING','ADDRESS_ALTERNATIVE_EVIDENCE','Synthetic rationale','doc')",user='operator',message='OVERRIDE_NOT_PERMITTED')
        self.assertEqual(self.a('SELECT count(*) FROM compliance_overrides WHERE tenant_id=%s',(self.t,))[0][0],0)

    def test_override_dual_authorization_and_refresh_snapshot(self):
        self.a("UPDATE verification_checks SET status='NeedsReview' WHERE tenant_id=%s AND check_id='one_BIOMETRIC_IDENTITY'",(self.t,))
        r=self.review()
        o=self.call("SELECT cmd_request_override('one_BIOMETRIC_IDENTITY','ALTERNATIVE','Synthetic attestation','doc')",user='operator')[0][0]
        self.a("UPDATE staff_memberships SET roles=ARRAY['CaseManager','ComplianceOfficer'] WHERE tenant_id=%s AND membership_id='operator'",(self.t,))
        self.rejected("SELECT cmd_decide_override(%s,'Approved','test')",(o['override_id'],),user='operator',message='SEPARATION_OF_DUTIES')
        decision=self.call("SELECT cmd_decide_override(%s,'Approved','Evidence reviewed')",(o['override_id'],))[0][0]
        with self.assertRaisesRegex(psycopg2.Error,'STALE_REVISION'): self.approve(r)
        if self.a("SELECT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='onboarding_cases' AND column_name='compliance_assignee_id')")[0][0]:
            self.a("UPDATE onboarding_cases SET compliance_assignee_id='second' WHERE tenant_id=%s",(self.t,))
        self.approve({'revision':decision['case_revision'],'snapshot_hash':decision['snapshot_hash']},user='second')
        self.assertEqual(self.state(),('Approved','ACTIVE',1,5))

    def test_concurrent_approvals_serialize_and_only_one_commits(self):
        r=self.review(); first=self.connect(); self.context(first)
        with first.cursor() as cur:
            cur.execute("SELECT cmd_approve_case('case',%s,%s,'first')",(r['revision'],r['snapshot_hash']))
        started=threading.Event(); pid=[]
        def compete():
            c=psycopg2.connect(dbname=DB,user='brades_app_user')
            try:
                self.context(c,'approver'); pid.append(c.get_backend_pid()); started.set()
                with c.cursor() as cur: cur.execute("SELECT cmd_approve_case('case',%s,%s,'second')",(r['revision'],r['snapshot_hash']))
                c.commit(); return 'unexpected success'
            except psycopg2.Error as exc:
                c.rollback(); return str(exc)
            finally: c.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(compete)
            self.assertTrue(started.wait(3))
            blocked=False
            for _ in range(60):
                if self.a('SELECT cardinality(pg_blocking_pids(%s))',(pid[0],))[0][0]>0:
                    blocked=True; break
                time.sleep(.02)
            try: self.assertTrue(blocked,'second connection must wait on first approval lock')
            finally: first.commit()
            self.assertIn('INVALID_CASE_STATE',future.result(timeout=10))
        self.assertEqual(self.state(),('Approved','ACTIVE',1,3))

    def test_webhook_deduplication(self):
        sql="INSERT INTO inbound_webhook_events(tenant_id,event_id,provider_name,provider_event_id,payload) VALUES(%s,%s,'demo','external-event','{}')"
        self.call(sql,(self.t,'one'))
        self.rejected(sql,(self.t,'two'),code='23505')
        self.assertEqual(self.call('SELECT count(*) FROM inbound_webhook_events')[0][0],1)

    def test_missing_signature_blocks_submission(self):
        self.a("DELETE FROM case_signatures WHERE tenant_id=%s AND signature_id='two'",(self.t,))
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='SIGNATURE_MISSING')
        self.assertEqual(self.state(),('InProgress','PENDING_ONBOARDING',0,0))

    def test_missing_document_blocks_submission(self):
        self.a("UPDATE case_documents SET is_superseded=TRUE WHERE tenant_id=%s",(self.t,))
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='DOCUMENT_MISSING')
        self.assertEqual(self.state(),('InProgress','PENDING_ONBOARDING',0,0))

    def test_invalidated_response_blocks_submission(self):
        self.a('UPDATE onboarding_responses SET is_invalidated_by_migration=TRUE WHERE tenant_id=%s',(self.t,))
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='FIELD_MISSING')
        self.assertEqual(self.state(),('InProgress','PENDING_ONBOARDING',0,0))

    def test_required_party_participant_cannot_be_excluded_from_kyc(self):
        self.call("UPDATE case_participants SET is_required_kyc=FALSE WHERE participant_id='two'")
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='PARTICIPANT_NOT_ON_CASE:two')

    def test_revoked_portal_grant_cannot_submit(self):
        self.a('UPDATE portal_access_grants SET is_revoked=TRUE WHERE tenant_id=%s',(self.t,))
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='NOT_AUTHORIZED',code='42501')
        self.assertEqual(self.state(),('InProgress','PENDING_ONBOARDING',0,0))

    def test_portal_grant_must_match_engagement_party(self):
        self.rejected("INSERT INTO portal_access_grants(tenant_id,grant_id,user_id,party_id,engagement_id,granted_capacity,scope_permissions) VALUES(%s,'wrong',%s,'unrelated','eng','HOLDER',ARRAY['VIEW'])",(self.t,self.users['client']),code='23503')

    def test_wrong_document_hash_does_not_satisfy_signature(self):
        self.a('UPDATE case_signatures SET document_sha256=%s WHERE tenant_id=%s AND participant_id=\'two\'',('b'*64,self.t))
        self.rejected("SELECT cmd_submit_case('case',1)",user='client',message='SIGNATURE_MISSING')

    def test_approval_and_evidence_write_contend_on_case_lock(self):
        r=self.review(); first=self.connect(); self.context(first)
        with first.cursor() as cur:
            cur.execute("SELECT cmd_approve_case('case',%s,%s,'first')",(r['revision'],r['snapshot_hash']))
        started=threading.Event(); pid=[]
        def edit():
            c=psycopg2.connect(dbname=DB,user='brades_app_user')
            try:
                self.context(c,'operator'); pid.append(c.get_backend_pid()); started.set()
                with c.cursor() as cur:
                    cur.execute("UPDATE onboarding_responses SET field_value='\"racing edit\"' WHERE tenant_id=%s",(self.t,))
                c.commit(); return 'unexpected success'
            except psycopg2.Error as exc:
                c.rollback(); return str(exc)
            finally: c.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(edit); self.assertTrue(started.wait(3))
            blocked=False
            for _ in range(60):
                if self.a('SELECT cardinality(pg_blocking_pids(%s))',(pid[0],))[0][0]>0:
                    blocked=True; break
                time.sleep(.02)
            try: self.assertTrue(blocked,'evidence writer must wait on approval lock')
            finally: first.commit()
            self.assertIn('CASE_NOT_EDITABLE',future.result(timeout=10))
        self.assertEqual(self.a('SELECT field_value FROM onboarding_responses WHERE tenant_id=%s',(self.t,))[0][0],'Demo')
        self.assertEqual(self.state(),('Approved','ACTIVE',1,3))


if __name__=='__main__': unittest.main(verbosity=2)
