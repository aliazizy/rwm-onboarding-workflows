-- Restore the guarded commands as defined in revision 0001.

CREATE OR REPLACE FUNCTION public.cmd_submit_case(p_case_id VARCHAR, p_expected_revision INT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_case onboarding_cases;
    v_actor VARCHAR;
    v_missing TEXT[];
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;
    IF p_case_id IS NULL OR p_expected_revision IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id and expected revision are required';
    END IF;

    v_case := app_lock_case(p_case_id);

    -- Staff on the operator side, or a client holding an explicit, unrevoked grant
    -- for THIS engagement and party.
    SELECT membership_id INTO v_actor FROM staff_memberships
     WHERE tenant_id = v_tenant AND user_id = v_user AND is_active
       AND roles && ARRAY['AdviserOperator', 'CaseManager'];
    IF v_actor IS NULL THEN
        IF EXISTS (SELECT 1 FROM portal_access_grants g
                    WHERE g.tenant_id = v_tenant AND g.user_id = v_user
                      AND g.party_id = v_case.party_id AND g.engagement_id = v_case.engagement_id
                      AND NOT g.is_revoked
                      AND 'SUBMIT_ONBOARDING' = ANY (g.scope_permissions)) THEN
            v_actor := 'user:' || v_user;
        ELSE
            RAISE EXCEPTION 'NOT_AUTHORIZED: user % may not submit case %', v_user, p_case_id
                USING ERRCODE = '42501';
        END IF;
    END IF;

    IF v_case.case_state NOT IN ('InProgress', 'ChangesRequested') THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %, expected InProgress or ChangesRequested', p_case_id, v_case.case_state;
    END IF;
    IF v_case.case_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: expected %, current %', p_expected_revision, v_case.case_revision;
    END IF;

    v_missing := case_missing_requirements(v_tenant, p_case_id, 'SUBMIT');
    IF cardinality(v_missing) > 0 THEN
        RAISE EXCEPTION 'MISSING_REQUIREMENTS: %', array_to_string(v_missing, ', ');
    END IF;

    UPDATE onboarding_cases
       SET case_state = 'Submitted', case_revision = case_revision + 1,
           submitted_at = now(), updated_at = now()
     WHERE tenant_id = v_tenant AND case_id = p_case_id;

    PERFORM append_case_audit(v_tenant, p_case_id, v_case.case_state, 'Submitted', 'SUBMIT', v_actor,
        jsonb_build_object('revision', v_case.case_revision + 1));

    RETURN jsonb_build_object('case_id', p_case_id, 'state', 'Submitted', 'revision', v_case.case_revision + 1);
END $$;

CREATE OR REPLACE FUNCTION public.cmd_begin_review(p_case_id VARCHAR, p_expected_revision INT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_actor staff_memberships;
    v_case onboarding_cases;
    v_hash VARCHAR;
BEGIN
    IF p_case_id IS NULL OR p_expected_revision IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id and expected revision are required';
    END IF;
    v_actor := app_require_staff(ARRAY['AdviserOperator', 'CaseManager']);
    v_case := app_lock_case(p_case_id);

    IF v_case.case_state <> 'Submitted' THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %, expected Submitted', p_case_id, v_case.case_state;
    END IF;
    IF v_case.case_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: expected %, current %', p_expected_revision, v_case.case_revision;
    END IF;

    v_hash := compute_case_snapshot(v_case.tenant_id, p_case_id);

    UPDATE onboarding_cases
       SET case_state = 'UnderReview', case_revision = case_revision + 1,
           snapshot_hash = v_hash, review_started_by = v_actor.membership_id,
           under_review_at = now(), updated_at = now()
     WHERE tenant_id = v_case.tenant_id AND case_id = p_case_id;

    PERFORM append_case_audit(v_case.tenant_id, p_case_id, 'Submitted', 'UnderReview', 'BEGIN_REVIEW',
        v_actor.membership_id, jsonb_build_object('revision', v_case.case_revision + 1, 'snapshot_hash', v_hash));

    RETURN jsonb_build_object('case_id', p_case_id, 'state', 'UnderReview',
                              'revision', v_case.case_revision + 1, 'snapshot_hash', v_hash);
END $$;

CREATE OR REPLACE FUNCTION public.cmd_request_override(
    p_check_id VARCHAR, p_category VARCHAR, p_rationale TEXT, p_evidence_document_id VARCHAR
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_actor staff_memberships;
    v_check verification_checks;
    v_case onboarding_cases;
    v_id VARCHAR := 'ovr_' || replace(gen_random_uuid()::text, '-', '');
BEGIN
    IF p_check_id IS NULL OR p_category IS NULL OR p_rationale IS NULL OR btrim(p_rationale) = ''
       OR p_evidence_document_id IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: check, category, rationale and alternative evidence document are required';
    END IF;
    v_actor := app_require_staff(ARRAY['AdviserOperator', 'CaseManager', 'ComplianceOfficer']);

    SELECT * INTO v_check FROM verification_checks
     WHERE tenant_id = v_actor.tenant_id AND check_id = p_check_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CHECK_NOT_FOUND: %', p_check_id;
    END IF;

    v_case := app_lock_case(v_check.case_id);
    IF v_case.case_state NOT IN ('Submitted', 'UnderReview') THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %', v_case.case_id, v_case.case_state;
    END IF;

    PERFORM assert_override_eligible(v_actor.tenant_id, p_check_id);

    IF NOT EXISTS (SELECT 1 FROM case_documents
                    WHERE tenant_id = v_actor.tenant_id AND case_id = v_check.case_id
                      AND document_id = p_evidence_document_id AND NOT is_superseded) THEN
        RAISE EXCEPTION 'EVIDENCE_NOT_CURRENT: document % is not a current document of case %',
            p_evidence_document_id, v_check.case_id;
    END IF;

    INSERT INTO compliance_overrides (
        tenant_id, override_id, check_id, case_id, override_category,
        alternative_evidence_document_id, justification_rationale, requester_membership_id
    ) VALUES (
        v_actor.tenant_id, v_id, p_check_id, v_check.case_id, p_category,
        p_evidence_document_id, p_rationale, v_actor.membership_id
    );

    PERFORM append_case_audit(v_actor.tenant_id, v_case.case_id, v_case.case_state, v_case.case_state,
        'OVERRIDE_REQUESTED', v_actor.membership_id,
        jsonb_build_object('override_id', v_id, 'check_id', p_check_id));

    RETURN jsonb_build_object('override_id', v_id, 'status', 'PendingApproval');
END $$;

CREATE OR REPLACE FUNCTION public.cmd_decide_override(p_override_id VARCHAR, p_decision VARCHAR, p_notes TEXT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_actor staff_memberships;
    v_override compliance_overrides;
    v_case onboarding_cases;
    v_wv workflow_versions;
    v_roles TEXT[];
    v_hash VARCHAR;
    v_revision INT;
BEGIN
    IF p_override_id IS NULL OR p_decision IS NULL OR p_decision NOT IN ('Approved', 'Rejected') THEN
        RAISE EXCEPTION 'INVALID_INPUT: override_id and a decision of Approved or Rejected are required';
    END IF;
    v_actor := app_require_staff(NULL);

    SELECT * INTO v_override FROM compliance_overrides
     WHERE tenant_id = v_actor.tenant_id AND override_id = p_override_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'OVERRIDE_NOT_FOUND: %', p_override_id;
    END IF;

    v_case := app_lock_case(v_override.case_id);

    SELECT * INTO v_override FROM compliance_overrides
     WHERE tenant_id = v_actor.tenant_id AND override_id = p_override_id
     FOR UPDATE;
    IF v_override.override_status <> 'PendingApproval' THEN
        RAISE EXCEPTION 'OVERRIDE_ALREADY_DECIDED: % is %', p_override_id, v_override.override_status;
    END IF;
    IF v_case.case_state NOT IN ('Submitted', 'UnderReview') THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %', v_case.case_id, v_case.case_state;
    END IF;

    SELECT * INTO v_wv FROM workflow_versions
     WHERE tenant_id = v_case.tenant_id AND workflow_id = v_case.workflow_id AND version_number = v_case.workflow_version;
    v_roles := ARRAY(SELECT jsonb_array_elements_text(
        COALESCE(v_wv.approval_policy -> 'override_approver_roles', '["ComplianceOfficer"]'::jsonb)));
    IF NOT (v_actor.roles && v_roles) THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: membership % lacks any of %', v_actor.membership_id, v_roles
            USING ERRCODE = '42501';
    END IF;
    IF v_actor.membership_id = v_override.requester_membership_id THEN
        RAISE EXCEPTION 'SEPARATION_OF_DUTIES: the requester of override % cannot decide it', p_override_id;
    END IF;

    UPDATE compliance_overrides
       SET override_status = p_decision, approver_membership_id = v_actor.membership_id,
           decided_at = now(), decision_notes = p_notes
     WHERE tenant_id = v_actor.tenant_id AND override_id = p_override_id;

    -- An approved override changes what an approver relies on: refresh the review snapshot.
    v_revision := v_case.case_revision;
    v_hash := v_case.snapshot_hash;
    IF p_decision = 'Approved' AND v_case.case_state = 'UnderReview' THEN
        v_hash := compute_case_snapshot(v_case.tenant_id, v_case.case_id);
        UPDATE onboarding_cases
           SET case_revision = case_revision + 1, snapshot_hash = v_hash, updated_at = now()
         WHERE tenant_id = v_case.tenant_id AND case_id = v_case.case_id;
        v_revision := v_revision + 1;
    END IF;

    PERFORM append_case_audit(v_case.tenant_id, v_case.case_id, v_case.case_state, v_case.case_state,
        'OVERRIDE_' || upper(p_decision), v_actor.membership_id,
        jsonb_build_object('override_id', p_override_id, 'check_id', v_override.check_id, 'revision', v_revision));

    RETURN jsonb_build_object('override_id', p_override_id, 'decision', p_decision,
                              'case_revision', v_revision, 'snapshot_hash', v_hash);
END $$;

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
