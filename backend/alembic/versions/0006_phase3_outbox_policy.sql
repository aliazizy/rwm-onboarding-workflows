-- Forward repair for databases that already applied the original Phase 3 migrations.
CREATE TABLE IF NOT EXISTS auth.invitation_outbox (
    outbox_id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(36) NOT NULL,
    invitation_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    recipient_email VARCHAR(255) NOT NULL,
    subject VARCHAR(255) NOT NULL,
    body_text TEXT NOT NULL,
    body_html TEXT,
    raw_token VARCHAR(255) NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_auth_invitation_outbox_tenant_case
    ON auth.invitation_outbox(tenant_id, case_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_auth_invitation_outbox_tenant_recipient
    ON auth.invitation_outbox(tenant_id, lower(btrim(recipient_email)), created_at DESC);
CREATE INDEX IF NOT EXISTS idx_auth_invitation_outbox_invitation
    ON auth.invitation_outbox(tenant_id, invitation_id);

ALTER TABLE auth.invitation_outbox OWNER TO brades_schema_owner;
ALTER TABLE auth.invitation_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.invitation_outbox FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation ON auth.invitation_outbox;
CREATE POLICY tenant_isolation ON auth.invitation_outbox
    FOR ALL TO brades_app_user, brades_command_owner
    USING (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')
    )
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));

REVOKE ALL ON TABLE auth.invitation_outbox FROM PUBLIC, brades_auth_user;
GRANT USAGE ON SCHEMA auth TO brades_app_user;
GRANT SELECT, INSERT, DELETE ON TABLE auth.invitation_outbox TO brades_app_user, brades_command_owner;

CREATE OR REPLACE FUNCTION public.enforce_workflow_intake_only_policy()
RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_policy_intake_only BOOLEAN := FALSE;
BEGIN
    SELECT COALESCE((wv.approval_policy ->> 'is_intake_only')::boolean, FALSE)
        OR COALESCE((wv.form_schema ->> 'is_intake_only')::boolean, FALSE)
      INTO v_policy_intake_only
      FROM public.workflow_versions wv
     WHERE wv.tenant_id = NEW.tenant_id
       AND wv.workflow_id = NEW.workflow_id
       AND wv.version_number = NEW.workflow_version;

    IF COALESCE(v_policy_intake_only, FALSE) THEN
        NEW.is_intake_only := TRUE;
    END IF;
    RETURN NEW;
END $$;

ALTER FUNCTION public.enforce_workflow_intake_only_policy() OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.enforce_workflow_intake_only_policy() FROM PUBLIC;

DROP TRIGGER IF EXISTS trg_enforce_workflow_intake_only ON public.onboarding_cases;
CREATE TRIGGER trg_enforce_workflow_intake_only
    BEFORE INSERT OR UPDATE ON public.onboarding_cases
    FOR EACH ROW
    EXECUTE FUNCTION public.enforce_workflow_intake_only_policy();

CREATE OR REPLACE FUNCTION public.cmd_approve_case(
    p_case_id VARCHAR, p_expected_revision INT, p_expected_snapshot_hash VARCHAR, p_notes TEXT
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_actor staff_memberships;
    v_case onboarding_cases;
    v_wv workflow_versions;
    v_roles TEXT[];
    v_missing TEXT[];
    v_engagement_status VARCHAR;
    v_approval_id VARCHAR := 'apr_' || replace(gen_random_uuid()::text, '-', '');
BEGIN
    IF p_case_id IS NULL OR p_expected_revision IS NULL
       OR p_expected_snapshot_hash IS NULL OR btrim(p_expected_snapshot_hash) = '' THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id, expected revision and expected snapshot hash are required';
    END IF;

    v_actor := app_require_staff(NULL);
    v_case := app_lock_case(p_case_id);
    PERFORM public.app_authorize_case_access(p_case_id, 'APPROVE');

    SELECT * INTO v_wv FROM workflow_versions
     WHERE tenant_id = v_case.tenant_id AND workflow_id = v_case.workflow_id AND version_number = v_case.workflow_version;
    v_roles := ARRAY(SELECT jsonb_array_elements_text(
        COALESCE(v_wv.approval_policy -> 'approver_roles', '["ComplianceOfficer"]'::jsonb)));
    IF NOT (v_actor.roles && v_roles) THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: membership % lacks any of %', v_actor.membership_id, v_roles
            USING ERRCODE = '42501';
    END IF;

    IF v_case.case_state <> 'UnderReview' THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %, expected UnderReview', p_case_id, v_case.case_state;
    END IF;
    IF v_case.case_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: expected %, current %', p_expected_revision, v_case.case_revision;
    END IF;
    IF v_case.snapshot_hash IS DISTINCT FROM p_expected_snapshot_hash THEN
        RAISE EXCEPTION 'SNAPSHOT_MISMATCH: approval does not reference the snapshot under review';
    END IF;
    IF compute_case_snapshot(v_case.tenant_id, p_case_id) IS DISTINCT FROM p_expected_snapshot_hash THEN
        RAISE EXCEPTION 'SNAPSHOT_MISMATCH: case evidence changed after review began';
    END IF;
    IF v_actor.membership_id = v_case.review_started_by OR v_actor.membership_id = v_case.assigned_operator_id THEN
        RAISE EXCEPTION 'SEPARATION_OF_DUTIES: the reviewer or assigned operator cannot give final approval';
    END IF;

    -- INTAKE-ONLY ENFORCEMENT: Intake-only cases cannot activate engagements
    IF v_case.is_intake_only
       OR COALESCE((v_wv.approval_policy ->> 'is_intake_only')::boolean, FALSE)
       OR COALESCE((v_wv.form_schema ->> 'is_intake_only')::boolean, FALSE) THEN
        RAISE EXCEPTION 'INTAKE_ONLY_CASE: case % is intake-only and cannot activate engagements', p_case_id
            USING ERRCODE = '42501';
    END IF;

    v_missing := case_missing_requirements(v_case.tenant_id, p_case_id, 'APPROVE');
    IF cardinality(v_missing) > 0 THEN
        RAISE EXCEPTION 'MISSING_REQUIREMENTS: %', array_to_string(v_missing, ', ');
    END IF;

    SELECT status INTO v_engagement_status FROM service_engagements
     WHERE tenant_id = v_case.tenant_id AND engagement_id = v_case.engagement_id
     FOR UPDATE;
    IF v_engagement_status = 'PENDING_ONBOARDING' THEN
        UPDATE service_engagements SET status = 'ACTIVE', activated_at = now()
         WHERE tenant_id = v_case.tenant_id AND engagement_id = v_case.engagement_id;
    ELSIF v_engagement_status IS DISTINCT FROM 'ACTIVE' THEN
        RAISE EXCEPTION 'ENGAGEMENT_NOT_ACTIVATABLE: engagement % is %', v_case.engagement_id, v_engagement_status;
    END IF;

    UPDATE onboarding_cases
       SET case_state = 'Approved', case_revision = case_revision + 1,
           decided_at = now(), updated_at = now()
     WHERE tenant_id = v_case.tenant_id AND case_id = p_case_id;

    INSERT INTO case_approvals (
        tenant_id, approval_id, case_id, case_revision, snapshot_hash, workflow_version,
        signoff_type, decision, signoff_membership_id, formal_notes
    ) VALUES (
        v_case.tenant_id, v_approval_id, p_case_id, p_expected_revision, p_expected_snapshot_hash,
        v_case.workflow_version, 'COMPLIANCE_FINAL_SIGNOFF', 'APPROVED', v_actor.membership_id, p_notes
    );

    PERFORM append_case_audit(v_case.tenant_id, p_case_id, 'UnderReview', 'Approved', 'APPROVE',
        v_actor.membership_id,
        jsonb_build_object('approval_id', v_approval_id, 'reviewed_revision', p_expected_revision,
                           'snapshot_hash', p_expected_snapshot_hash, 'engagement_id', v_case.engagement_id));

    RETURN jsonb_build_object('status', 'APPROVED', 'case_id', p_case_id, 'approval_id', v_approval_id,
                              'revision', v_case.case_revision + 1, 'engagement_id', v_case.engagement_id);
END $$;

ALTER FUNCTION public.cmd_approve_case(VARCHAR, INT, VARCHAR, TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_approve_case(VARCHAR, INT, VARCHAR, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_approve_case(VARCHAR, INT, VARCHAR, TEXT) TO brades_app_user;
