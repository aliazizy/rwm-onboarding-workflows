"""Automated migration and schema verification tests for Phase 1.

Verifies:
1. Strict database-name gate: exact 'brades_dev', pattern 'brades_verify_*', rejection of 'brades_dev_backup', and refusal to drop 'brades_dev'.
2. Deep schema-drift detection: catches dropped constraints, weakened RLS policies, column count drift, and privilege leaks.
3. Actual Alembic migration failure rollback: verifies both schema changes and the revision marker roll back cleanly on migration failure.
4. Empty database: bootstrap roles + alembic upgrade head + exact baseline verification + 23 schema tests.
5. Baseline database: apply 01_core_schema.sql, exact baseline verification, stamp 0001, alembic upgrade head (no-op) + 23 schema tests.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path
import psycopg2
import pytest
from backend.scripts.db import (
    create_database,
    drop_database,
    run_migrations,
    stamp_baseline,
    verify_baseline_schema,
    validate_dbname,
    get_bootstrap_dsn,
    bootstrap_roles,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_SCHEMA_SQL = REPO_ROOT / "database" / "01_core_schema.sql"
TEST_SUITE_PY = REPO_ROOT / "tests" / "test_tenant_isolation.py"
ALEMBIC_VERSIONS_DIR = REPO_ROOT / "backend" / "alembic" / "versions"


def run_schema_test_suite(dbname: str) -> None:
    """Run the existing 23 tenant isolation tests against dbname."""
    env = dict(os.environ)
    env["BRADES_TEST_DB"] = dbname
    result = subprocess.run(
        [sys.executable, str(TEST_SUITE_PY)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"23 schema tests failed against '{dbname}':\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    assert "Ran 23 tests" in result.stderr or "Ran 23 tests" in result.stdout
    assert "OK" in result.stderr or "OK" in result.stdout


def test_database_name_gate() -> None:
    """Enforce exact 'brades_dev' and strict pattern 'brades_verify_*'."""
    # Valid
    validate_dbname("brades_dev", allow_dev=True, allow_verify=False)
    validate_dbname("brades_verify_12345", allow_dev=False, allow_verify=True)

    # Substring / prefix drift must fail
    with pytest.raises(ValueError, match="Invalid database name"):
        validate_dbname("brades_dev_backup")

    with pytest.raises(ValueError, match="Invalid database name"):
        validate_dbname("brades_test")

    with pytest.raises(ValueError, match="Invalid database name"):
        validate_dbname("production_db")

    with pytest.raises(ValueError, match="illegal characters"):
        validate_dbname("brades_verify_db;DROP TABLE students;--")

    # Refusal to drop development database
    with pytest.raises(ValueError, match="Refusing to drop development database"):
        drop_database("brades_dev")


def test_empty_database_migration_and_schema_tests() -> None:
    """Empty DB: roles + alembic upgrade 0001 (baseline check) + upgrade head (0002) + 23 schema tests."""
    dbname = f"brades_verify_empty_{uuid.uuid4().hex[:12]}"
    bootstrap_roles()
    create_database(dbname)
    try:
        run_migrations(dbname, "0001")
        # Run exact baseline verification at 0001
        verify_baseline_schema(dbname)
        # Upgrade to head (0002) and run 23 schema tests
        run_migrations(dbname, "head")
        run_schema_test_suite(dbname)
    finally:
        drop_database(dbname)


def test_baseline_stamp_and_no_op_upgrade() -> None:
    """Baseline: apply 01_core_schema.sql, exact baseline check, stamp 0001, no-op 0001, upgrade head, 23 tests."""
    dbname = f"brades_verify_stamp_{uuid.uuid4().hex[:12]}"
    bootstrap_roles()
    create_database(dbname)
    try:
        # Apply baseline SQL directly (simulating existing baseline database)
        dsn = get_bootstrap_dsn(dbname)
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        with conn.cursor() as cur:
            with open(CORE_SCHEMA_SQL, "r", encoding="utf-8") as f:
                cur.execute(f.read())
        conn.close()

        # Stamp 0001 (includes exact-match baseline verification check)
        stamp_baseline(dbname)

        # Alembic upgrade 0001 should be a clean no-op
        run_migrations(dbname, "0001")
        verify_baseline_schema(dbname)

        # Upgrade to head (0002) and run 23 schema tests
        run_migrations(dbname, "head")
        run_schema_test_suite(dbname)
    finally:
        drop_database(dbname)


def test_stamp_fails_on_unverified_database() -> None:
    """stamp_baseline must refuse to stamp if database is empty or unverified."""
    dbname = f"brades_verify_unverified_{uuid.uuid4().hex[:12]}"
    create_database(dbname)
    try:
        with pytest.raises(RuntimeError, match="Missing required schemas"):
            stamp_baseline(dbname)
    finally:
        drop_database(dbname)


@pytest.mark.parametrize('mutation', [
    # Keep the policy count and original context substring while bypassing RLS.
    "ALTER POLICY tenant_isolation ON tenants USING ((tenant_id = NULLIF(current_setting('app.current_tenant_id',true),'')) OR TRUE) WITH CHECK (TRUE)",
    "ALTER POLICY tenant_isolation ON tenants WITH CHECK (TRUE)",
    "DROP TRIGGER guard_evidence ON onboarding_responses",
    "ALTER TABLE onboarding_responses DISABLE TRIGGER guard_evidence",
    "ALTER TABLE tenants ALTER COLUMN trade_name TYPE VARCHAR(200)",
    "ALTER TABLE tenants ALTER COLUMN trade_name DROP NOT NULL",
    "ALTER TABLE onboarding_cases ALTER COLUMN case_revision SET DEFAULT 2",
    "ALTER TABLE onboarding_cases DROP CONSTRAINT chk_case_state; ALTER TABLE onboarding_cases ADD CONSTRAINT chk_case_state CHECK (case_state='UnderReview' OR TRUE)",
    "DROP INDEX uq_case_final_signoff",
    "CREATE OR REPLACE FUNCTION app_ctx_user() RETURNS VARCHAR LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$ SELECT 'forged'::varchar $$",
    "GRANT UPDATE (case_state) ON onboarding_cases TO brades_app_user",
    "GRANT USAGE ON SCHEMA auth TO brades_app_user; GRANT SELECT ON auth.user_accounts TO brades_app_user",
    "GRANT EXECUTE ON FUNCTION app_lock_case(VARCHAR) TO brades_app_user",
    "GRANT CREATE ON SCHEMA public TO brades_app_user",
], ids=['rls_or_true','rls_write_bypass','missing_guard','disabled_guard',
        'column_type','column_nullability','column_default','weakened_check',
        'missing_unique_index','function_body','column_grant','credential_grant',
        'helper_execute','schema_grant'])
def test_schema_drift_detection(mutation: str) -> None:
    """Count-preserving and security-sensitive changes must prevent stamping."""
    dbname = f"brades_verify_drift_{uuid.uuid4().hex[:12]}"
    create_database(dbname)
    try:
        run_migrations(dbname, '0001')
        verify_baseline_schema(dbname)
        with psycopg2.connect(get_bootstrap_dsn(dbname)) as conn:
            with conn.cursor() as cur:
                cur.execute(mutation)
        with pytest.raises(RuntimeError, match='Baseline schema drift'):
            stamp_baseline(dbname)
        with psycopg2.connect(get_bootstrap_dsn(dbname)) as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT count(*) FROM alembic.alembic_version')
                assert cur.fetchone()[0] == 1
                cur.execute('SELECT version_num FROM alembic.alembic_version')
                assert cur.fetchone()[0] == '0001'
    finally:
        drop_database(dbname)


def test_baseline_verification_ignores_data_and_alembic_metadata() -> None:
    dbname = f"brades_verify_data_{uuid.uuid4().hex[:12]}"
    create_database(dbname)
    try:
        run_migrations(dbname, '0001')
        with psycopg2.connect(get_bootstrap_dsn(dbname)) as conn:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES('synthetic','Demo','Demo','GBR')")
        verify_baseline_schema(dbname)
    finally:
        drop_database(dbname)


def test_frozen_baseline_checksum_fails_closed(tmp_path, monkeypatch) -> None:
    from backend.scripts import schema_baseline
    damaged = tmp_path / 'baseline.sql'
    damaged.write_text(schema_baseline.BASELINE.read_text() + '\n-- modified\n')
    monkeypatch.setattr(schema_baseline, 'BASELINE', damaged)
    with pytest.raises(RuntimeError, match='checksum mismatch'):
        schema_baseline.verify_schema('unused-dsn')


def test_alembic_migration_rollback_on_failure() -> None:
    """Inject a failure into an actual Alembic migration and verify rollback.

    Verifies:
    1. Schema objects created during the failed migration are rolled back.
    2. The Alembic version table is not updated to the failed revision.
    """
    dbname = f"brades_verify_alembic_rb_{uuid.uuid4().hex[:12]}"
    bootstrap_roles()
    create_database(dbname)
    failing_migration_file = ALEMBIC_VERSIONS_DIR / "9999_failing_migration_test.py"

    try:
        # Step 1: Migrate cleanly to current head (0018)
        run_migrations(dbname, "0018")

        # Step 2: Inject a failing migration
        failing_migration_content = """\"\"\"Failing migration for rollback test.\"\"\"
from alembic import op

revision = '9999'
down_revision = '0018'
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.execute("CREATE TABLE public.canary_alembic_rollback_table (id INT PRIMARY KEY);")
    op.execute("SELECT * FROM public.syntax_error_table_that_does_not_exist %%%;")

def downgrade() -> None:
    pass
"""
        failing_migration_file.write_text(failing_migration_content, encoding="utf-8")

        # Step 3: Run migration to head - must fail
        with pytest.raises(Exception):
            run_migrations(dbname, "head")

        # Step 4: Verify that canary table does NOT exist (DDL rolled back)
        dsn = get_bootstrap_dsn(dbname)
        conn = psycopg2.connect(dsn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                     WHERE table_schema = 'public' AND table_name = 'canary_alembic_rollback_table'
                );
                """
            )
            table_exists = cur.fetchone()[0]
            assert not table_exists, "canary_alembic_rollback_table should have been rolled back!"

            # Step 5: Verify revision marker in alembic.alembic_version is still '0018'
            cur.execute("SELECT version_num FROM alembic.alembic_version;")
            current_version = cur.fetchone()[0]
            assert current_version == "0018", f"Alembic version should remain '0018', got '{current_version}'"
        conn.close()

    finally:
        # Cleanup injected migration file
        if failing_migration_file.exists():
            failing_migration_file.unlink()
        drop_database(dbname)


def test_baseline_accepts_reordered_policy_roles() -> None:
    """Role order is immaterial; expressions and role membership remain exact."""
    dbname = f"brades_verify_role_order_{uuid.uuid4().hex[:12]}"
    create_database(dbname)
    try:
        run_migrations(dbname, "0001")
        for roles in (
            "brades_command_owner, brades_app_user",
            "brades_app_user, brades_command_owner",
        ):
            with psycopg2.connect(get_bootstrap_dsn(dbname)) as conn:
                with conn.cursor() as cur:
                    cur.execute(f"ALTER POLICY tenant_isolation ON tenants TO {roles}")
            verify_baseline_schema(dbname)
        with psycopg2.connect(get_bootstrap_dsn(dbname)) as conn:
            conn.cursor().execute("ALTER POLICY tenant_isolation ON tenants WITH CHECK (TRUE)")
        with pytest.raises(RuntimeError, match="Baseline schema drift"):
            verify_baseline_schema(dbname)
    finally:
        drop_database(dbname)


def test_formal_review_upgrade_preserves_existing_cases_and_reverses_cleanly():
    """An existing 0009 database retains pinned case data across 0010 and rollback."""
    from backend.app.cases.service import create_onboarding_case
    from backend.scripts.db import get_alembic_config
    from alembic import command
    import psycopg
    name=f'brades_verify_review_upgrade_{uuid.uuid4().hex[:10]}'
    bootstrap_roles();create_database(name)
    try:
        run_migrations(name,'0009')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            conn.execute("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES('t_upgrade','Upgrade Test','Upgrade','GBR')")
            conn.execute("SELECT set_config('app.current_tenant_id','t_upgrade',true)")
            case=create_onboarding_case(conn,'Existing Intake','Existing','Client','existing@example.test')
            cid=case['case_id']
        run_migrations(name,'0010')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            assert conn.execute('SELECT case_state,workflow_id,workflow_version,compliance_assignee_id FROM onboarding_cases WHERE case_id=%s',(cid,)).fetchone()==('Draft','wf_wealth',2,None)
            assert not conn.execute("SELECT has_function_privilege('brades_app_user','cmd_approve_case_v9(character varying,integer,character varying,text)','EXECUTE')").fetchone()[0]
        cfg=get_alembic_config(name)
        command.downgrade(cfg,'0009')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            assert conn.execute('SELECT case_state FROM onboarding_cases WHERE case_id=%s',(cid,)).fetchone()[0]=='Draft'
            assert conn.execute("SELECT to_regclass('auth.case_review_events')").fetchone()[0] is None
        run_migrations(name,'head')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            assert conn.execute('SELECT version_num FROM alembic.alembic_version').fetchone()[0]=='0018'
    finally:
        drop_database(name)


def test_azure_storage_upgrade_preserves_legacy_files_and_blocks_unsafe_downgrade():
    from backend.app.cases.service import create_onboarding_case
    from backend.scripts.db import get_alembic_config
    from alembic import command
    import hashlib
    import psycopg
    name=f'brades_verify_blob_upgrade_{uuid.uuid4().hex[:10]}'
    bootstrap_roles();create_database(name)
    payload=b'%PDF-1.4\nLegacy synthetic upgrade evidence\n%%EOF'
    digest=hashlib.sha256(payload).hexdigest()
    try:
        run_migrations(name,'0010')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            conn.execute("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES('t_blob_upgrade','Synthetic Upgrade','Upgrade','GBR')")
            conn.execute("SELECT set_config('app.current_tenant_id','t_blob_upgrade',true)")
            case=create_onboarding_case(conn,'Existing Blob Intake','Existing','Client','blob-upgrade@example.test')
            cid=case['case_id']
            conn.execute("INSERT INTO case_documents(tenant_id,document_id,case_id,document_family_id,doc_category,blob_storage_key,file_name,file_bytes,mime_type,sha256_hash,uploaded_by_user_id) VALUES('t_blob_upgrade','doc_legacy',%s,'doc_legacy','PROOF_OF_IDENTITY','postgres:doc_legacy','legacy.pdf',%s,'application/pdf',%s,'synthetic-upgrade-user')",(cid,len(payload),digest))
            conn.execute("INSERT INTO auth.case_document_content VALUES('t_blob_upgrade','doc_legacy',%s)",(payload,))
        run_migrations(name,'head')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            assert conn.execute("SELECT d.blob_storage_key,b.content,d.sha256_hash FROM case_documents d JOIN auth.case_document_content b USING(tenant_id,document_id) WHERE d.document_id='doc_legacy'").fetchone()==('postgres:doc_legacy',payload,digest)
            assert not conn.execute("SELECT has_table_privilege('brades_app_user','auth.case_document_content','SELECT')").fetchone()[0]
            assert not conn.execute("SELECT has_column_privilege('brades_app_user','case_documents','blob_storage_key','UPDATE')").fetchone()[0]
            conn.execute("SELECT set_config('app.current_tenant_id','t_blob_upgrade',true)")
            conn.execute("UPDATE case_documents SET blob_storage_key='azure:v1/synthetic-downgrade-test' WHERE document_id='doc_legacy'")
        cfg=get_alembic_config(name)
        with pytest.raises(Exception,match='AZURE_DOCUMENTS_EXIST'):
            command.downgrade(cfg,'0010')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            assert conn.execute('SELECT version_num FROM alembic.alembic_version').fetchone()[0]=='0013'
            conn.execute("SELECT set_config('app.current_tenant_id','t_blob_upgrade',true)")
            conn.execute("UPDATE case_documents SET blob_storage_key='postgres:doc_legacy' WHERE document_id='doc_legacy'")
        command.downgrade(cfg,'0010')
        with psycopg.connect(get_bootstrap_dsn(name)) as conn:
            assert conn.execute("SELECT content FROM auth.case_document_content WHERE document_id='doc_legacy'").fetchone()[0]==payload
            assert conn.execute("SELECT to_regprocedure('public.app_get_case_document_storage(varchar,varchar)')").fetchone()[0] is None
        run_migrations(name,'head')
    finally:
        drop_database(name)


def test_workspace_activities_upgrade_from_0013_and_downgrade():
    from backend.scripts.db import get_alembic_config
    from alembic import command
    name='brades_verify_activities_upgrade_'+uuid.uuid4().hex[:10]
    bootstrap_roles(); create_database(name)
    try:
        run_migrations(name,'0013')
        run_migrations(name,'head')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic.alembic_version")
                assert cur.fetchone()[0]=='0018'
                cur.execute("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='auth.workspace_activities'::regclass")
                assert cur.fetchone()==(True,True)
                cur.execute("SELECT has_table_privilege('brades_app_user','auth.workspace_activities','UPDATE')")
                assert not cur.fetchone()[0]
        command.downgrade(get_alembic_config(name),'0013')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('auth.workspace_activities')")
                assert cur.fetchone()[0] is None
        run_migrations(name,'head')
    finally:
        drop_database(name)


def test_appointment_management_upgrade_existing_0014_and_downgrade():
    """Forward migration preserves old activity rows and restores previous commands."""
    from backend.scripts.db import get_alembic_config
    from alembic import command
    name='brades_verify_appointments_upgrade_'+uuid.uuid4().hex[:10]
    bootstrap_roles();create_database(name)
    try:
        run_migrations(name,'0014')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES('t_appt_upgrade','Upgrade','Upgrade','GBR')")
                # A minimal old-schema fixture isolates activity DDL preservation from case setup.
                cur.execute('ALTER TABLE auth.workspace_activities DISABLE TRIGGER ALL')
                cur.execute("INSERT INTO auth.workspace_activities(tenant_id,activity_id,case_id,kind,title,recipient_user_id,created_by,due_date,status) VALUES('t_appt_upgrade','legacy_task','legacy_case','Task','Preserved task','legacy_user','legacy_creator',current_date,'Open')")
                cur.execute('ALTER TABLE auth.workspace_activities ENABLE TRIGGER ALL')
        run_migrations(name,'head')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT title,revision,meeting_data,source_meeting_id FROM auth.workspace_activities WHERE activity_id='legacy_task'")
                assert cur.fetchone()==('Preserved task',1,{},None)
                cur.execute("SELECT has_function_privilege('brades_app_user','public.cmd_save_meeting_notes(varchar,integer,text,text)','EXECUTE'),has_table_privilege('brades_app_user','auth.workspace_activities','UPDATE')")
                assert cur.fetchone()==(True,False)
        command.downgrade(get_alembic_config(name),'0014')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT title,revision FROM auth.workspace_activities WHERE activity_id='legacy_task'")
                assert cur.fetchone()==('Preserved task',1)
                cur.execute("SELECT to_regprocedure('public.cmd_save_meeting_notes(varchar,integer,text,text)')")
                assert cur.fetchone()[0] is None
        run_migrations(name,'head')
    finally:drop_database(name)


def test_investment_proposals_upgrade_from_0015_and_reverse():
    from backend.scripts.db import get_alembic_config
    from alembic import command
    name='brades_verify_planning_upgrade_'+uuid.uuid4().hex[:10]
    bootstrap_roles();create_database(name)
    try:
        run_migrations(name,'0015')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO tenants(tenant_id,legal_name,trade_name,jurisdiction_code) VALUES('t_plan_upgrade','Existing firm','Existing firm','GBR')")
        run_migrations(name,'head')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic.alembic_version")
                assert cur.fetchone()[0]=='0018'
                for table in ['investment_proposals','investment_proposal_events']:
                    cur.execute('SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid=%s::regclass',('auth.'+table,))
                    assert cur.fetchone()==(True,True)
                    cur.execute("SELECT has_table_privilege('brades_app_user',%s,'SELECT')",('auth.'+table,))
                    assert not cur.fetchone()[0]
        command.downgrade(get_alembic_config(name),'0015')
        with psycopg2.connect(get_bootstrap_dsn(name)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('auth.investment_proposals'),to_regclass('auth.workspace_activities')")
                first,second=cur.fetchone();assert first is None and second
                cur.execute("SELECT trade_name FROM tenants WHERE tenant_id='t_plan_upgrade'")
                assert cur.fetchone()[0]=='Existing firm'
        run_migrations(name,'head')
    finally:drop_database(name)
