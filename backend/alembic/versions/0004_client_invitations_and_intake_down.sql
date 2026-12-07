-- ============================================================================
-- Downgrade 0004 -> 0003: Reverse Phase 3 additions
-- ============================================================================

-- Drop functions added in 0004
DROP FUNCTION IF EXISTS public.cmd_save_intake_responses(VARCHAR, INT, JSONB);
DROP FUNCTION IF EXISTS public.cmd_revoke_invitation(VARCHAR);
DROP FUNCTION IF EXISTS public.cmd_accept_invitation(VARCHAR);
DROP FUNCTION IF EXISTS public.resolve_invitation_by_token(VARCHAR);
DROP FUNCTION IF EXISTS auth.resolve_invitation_by_token(VARCHAR);
DROP FUNCTION IF EXISTS auth.get_context_user_email();

-- Drop resolver policies
DROP POLICY IF EXISTS resolver_invitation_lookup ON public.case_invitations;
DROP POLICY IF EXISTS resolver_invitation_case_lookup ON public.onboarding_cases;
DROP POLICY IF EXISTS resolver_invitation_tenant_lookup ON public.tenants;

-- Restore app_list_authorized_cases to 0003 signature
DROP FUNCTION IF EXISTS public.app_list_authorized_cases();

CREATE FUNCTION public.app_list_authorized_cases()
RETURNS TABLE (
    case_id VARCHAR,
    party_id VARCHAR,
    party_display_name VARCHAR,
    party_type VARCHAR,
    engagement_id VARCHAR,
    engagement_name VARCHAR,
    industry_module VARCHAR,
    engagement_status VARCHAR,
    workflow_id VARCHAR,
    workflow_version INT,
    case_state VARCHAR,
    case_revision INT,
    is_assisted BOOLEAN,
    assigned_operator_id VARCHAR,
    review_started_by VARCHAR,
    submitted_at TIMESTAMPTZ,
    under_review_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ,
    access_actor_type VARCHAR
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_tenant_status VARCHAR;
    v_member staff_memberships;
    v_has_staff BOOLEAN := FALSE;
    v_is_tenant_wide_staff BOOLEAN := FALSE;
    v_has_any_grant BOOLEAN := FALSE;
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    IF NOT auth.is_context_user_active() THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: user % is suspended or does not exist', v_user
            USING ERRCODE = '42501';
    END IF;

    SELECT status INTO v_tenant_status
      FROM tenants
     WHERE tenant_id = v_tenant;
    IF NOT FOUND OR v_tenant_status <> 'ACTIVE' THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: tenant % is not active', v_tenant
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_member
      FROM staff_memberships
     WHERE tenant_id = v_tenant
       AND user_id = v_user
       AND is_active = TRUE
       AND roles && ARRAY['AdviserOperator', 'CaseManager', 'ComplianceOfficer', 'TenantAdmin', 'Auditor'];
    v_has_staff := FOUND;

    IF v_has_staff THEN
        v_is_tenant_wide_staff := (
            v_member.roles && ARRAY['ComplianceOfficer', 'TenantAdmin', 'Auditor']
            OR v_member.team_scope IN ('ALL', 'TENANT_WIDE', 'ALL_CASES')
        );
    END IF;

    SELECT EXISTS (
        SELECT 1
          FROM portal_access_grants g
         WHERE g.tenant_id = v_tenant
           AND g.user_id = v_user
           AND g.is_revoked = FALSE
           AND cardinality(g.scope_permissions) > 0
    ) INTO v_has_any_grant;

    IF NOT v_has_staff AND NOT v_has_any_grant THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: user % has no active membership or portal grant in tenant %', v_user, v_tenant
            USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    SELECT
        c.case_id,
        c.party_id,
        cp.display_name AS party_display_name,
        cp.party_type,
        c.engagement_id,
        se.engagement_name,
        se.industry_module,
        se.status AS engagement_status,
        c.workflow_id,
        c.workflow_version,
        c.case_state,
        c.case_revision,
        c.is_assisted,
        c.assigned_operator_id,
        c.review_started_by,
        c.submitted_at,
        c.under_review_at,
        c.decided_at,
        c.created_at,
        c.updated_at,
        (CASE
            WHEN v_has_staff AND (
                v_is_tenant_wide_staff
                OR v_member.membership_id IS NOT DISTINCT FROM c.assigned_operator_id
                OR v_member.membership_id IS NOT DISTINCT FROM c.review_started_by
                OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_adviser_id
                OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_paraplanner_id
            ) THEN 'STAFF'
            ELSE 'CLIENT'
        END)::varchar AS access_actor_type
      FROM onboarding_cases c
      JOIN service_engagements se
        ON se.tenant_id = c.tenant_id
       AND se.engagement_id = c.engagement_id
      JOIN client_parties cp
        ON cp.tenant_id = c.tenant_id
       AND cp.party_id = c.party_id
     WHERE c.tenant_id = v_tenant
       AND (
           (v_has_staff AND (
               v_is_tenant_wide_staff
               OR v_member.membership_id IS NOT DISTINCT FROM c.assigned_operator_id
               OR v_member.membership_id IS NOT DISTINCT FROM c.review_started_by
               OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_adviser_id
               OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_paraplanner_id
           ))
           OR EXISTS (
               SELECT 1
                 FROM portal_access_grants g
                WHERE g.tenant_id = c.tenant_id
                  AND g.user_id = v_user
                  AND g.party_id = c.party_id
                  AND g.engagement_id = c.engagement_id
                  AND g.is_revoked = FALSE
                  AND se.status IN ('PENDING_ONBOARDING', 'ACTIVE')
                  AND g.scope_permissions && ARRAY['VIEW', 'SUBMIT_ONBOARDING', 'EDIT_ONBOARDING']
           )
       )
     ORDER BY c.created_at DESC, c.case_id;
END $$;

ALTER FUNCTION public.app_list_authorized_cases() OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_list_authorized_cases() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_list_authorized_cases() TO brades_app_user;

-- Restore cmd_approve_case to 0003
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

-- Drop index
DROP INDEX IF EXISTS public.idx_case_invitations_token_hash;

-- Drop workflow intake-only enforcement trigger & function
DROP TRIGGER IF EXISTS trg_enforce_workflow_intake_only ON public.onboarding_cases;
DROP FUNCTION IF EXISTS public.enforce_workflow_intake_only_policy();

-- Drop durable outbox table and revoke schema usage from app user
DROP TABLE IF EXISTS auth.invitation_outbox;
REVOKE USAGE ON SCHEMA auth FROM brades_app_user;

-- Drop is_intake_only column
ALTER TABLE public.onboarding_cases DROP COLUMN IF EXISTS is_intake_only;

-- Revoke command owner grants
REVOKE UPDATE ON public.case_invitations FROM brades_command_owner;
REVOKE INSERT ON public.portal_access_grants FROM brades_command_owner;
REVOKE INSERT, UPDATE ON public.onboarding_responses FROM brades_command_owner;
