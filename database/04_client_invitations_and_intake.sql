-- ============================================================================
-- Brades.AI Phase 3 Migration (0004):
--   1. is_intake_only column on public.onboarding_cases
--   2. public.tenant_email_outbox table with RLS for transactional local outbox
--   3. auth.get_context_user_email() helper for secure email matching
--   4. public.resolve_invitation_by_token() for pre-auth invitation resolution
--   5. public.cmd_accept_invitation() for concurrency-safe invitation acceptance
--   6. public.cmd_revoke_invitation() for staff invitation cancellation
--   7. public.cmd_save_intake_responses() for revision-protected intake draft saves
--   8. Updated cmd_approve_case() rejecting intake-only engagement activation
--   9. Updated app_list_authorized_cases() including is_intake_only
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 1. INTAKE-ONLY COLUMN ON ONBOARDING CASES
-- ----------------------------------------------------------------------------

ALTER TABLE public.onboarding_cases
    ADD COLUMN is_intake_only BOOLEAN NOT NULL DEFAULT FALSE;

GRANT INSERT (is_intake_only) ON public.onboarding_cases TO brades_app_user;

CREATE INDEX idx_case_invitations_token_hash
    ON public.case_invitations (token_hash);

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

CREATE TRIGGER trg_enforce_workflow_intake_only
    BEFORE INSERT OR UPDATE ON public.onboarding_cases
    FOR EACH ROW
    EXECUTE FUNCTION public.enforce_workflow_intake_only_policy();

-- ----------------------------------------------------------------------------
-- 2. TRANSACTIONAL & DURABLE INVITATION OUTBOX (in auth schema)
-- ----------------------------------------------------------------------------

CREATE TABLE auth.invitation_outbox (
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

CREATE INDEX idx_auth_invitation_outbox_tenant_case
    ON auth.invitation_outbox(tenant_id, case_id, created_at DESC);
CREATE INDEX idx_auth_invitation_outbox_tenant_recipient
    ON auth.invitation_outbox(tenant_id, lower(btrim(recipient_email)), created_at DESC);
CREATE INDEX idx_auth_invitation_outbox_invitation
    ON auth.invitation_outbox(tenant_id, invitation_id);

ALTER TABLE auth.invitation_outbox OWNER TO brades_schema_owner;
ALTER TABLE auth.invitation_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.invitation_outbox FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON auth.invitation_outbox
    FOR ALL TO brades_app_user, brades_command_owner
    USING (
        tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')
    )
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));

REVOKE ALL ON TABLE auth.invitation_outbox FROM PUBLIC, brades_auth_user;
GRANT USAGE ON SCHEMA auth TO brades_app_user;
GRANT SELECT, INSERT, DELETE ON TABLE auth.invitation_outbox TO brades_app_user, brades_command_owner;

-- ----------------------------------------------------------------------------
-- 3. NARROW AUTH HELPER FOR CONTEXT USER EMAIL (owned by brades_schema_owner)
-- ----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION auth.get_context_user_email() RETURNS VARCHAR
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, auth, pg_temp
AS $$
SELECT auth_email
  FROM auth.user_accounts
 WHERE user_id = NULLIF(current_setting('app.current_user_id', true), '')
   AND NOT is_suspended;
$$;

ALTER FUNCTION auth.get_context_user_email() OWNER TO brades_schema_owner;
REVOKE ALL ON FUNCTION auth.get_context_user_email() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth.get_context_user_email() TO brades_command_owner;

-- ----------------------------------------------------------------------------
-- 4. PRE-AUTH INVITATION RESOLVER & POLICIES
--    Allows brades_schema_owner to resolve active token metadata before tenant context
-- ----------------------------------------------------------------------------

CREATE POLICY resolver_invitation_lookup ON public.case_invitations
    FOR SELECT TO brades_schema_owner
    USING (status = 'Issued' AND expires_at > clock_timestamp());

CREATE POLICY resolver_invitation_case_lookup ON public.onboarding_cases
    FOR SELECT TO brades_schema_owner
    USING (TRUE);

CREATE POLICY resolver_invitation_tenant_lookup ON public.tenants
    FOR SELECT TO brades_schema_owner
    USING (status = 'ACTIVE');

CREATE OR REPLACE FUNCTION auth.resolve_invitation_by_token(p_token_hash VARCHAR)
RETURNS TABLE (
    tenant_id VARCHAR,
    invitation_id VARCHAR,
    case_id VARCHAR,
    recipient_email VARCHAR,
    status VARCHAR,
    expires_at TIMESTAMPTZ,
    is_expired BOOLEAN,
    tenant_trade_name VARCHAR,
    tenant_legal_name VARCHAR,
    branding_config JSONB,
    case_state VARCHAR,
    is_intake_only BOOLEAN
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, auth, pg_temp
AS $$
BEGIN
    RETURN QUERY
    SELECT
        i.tenant_id,
        i.invitation_id,
        i.case_id,
        i.recipient_email,
        i.status,
        i.expires_at,
        (i.expires_at <= clock_timestamp()) AS is_expired,
        t.trade_name AS tenant_trade_name,
        t.legal_name AS tenant_legal_name,
        t.branding_config,
        c.case_state,
        c.is_intake_only
      FROM public.case_invitations i
      JOIN public.tenants t ON t.tenant_id = i.tenant_id
      JOIN public.onboarding_cases c ON c.tenant_id = i.tenant_id AND c.case_id = i.case_id
     WHERE i.token_hash = p_token_hash
       AND t.status = 'ACTIVE';
END $$;

ALTER FUNCTION auth.resolve_invitation_by_token(VARCHAR) OWNER TO brades_schema_owner;
REVOKE ALL ON FUNCTION auth.resolve_invitation_by_token(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth.resolve_invitation_by_token(VARCHAR) TO brades_command_owner, brades_app_user;

CREATE OR REPLACE FUNCTION public.resolve_invitation_by_token(p_token_hash VARCHAR)
RETURNS TABLE (
    tenant_id VARCHAR,
    invitation_id VARCHAR,
    case_id VARCHAR,
    recipient_email VARCHAR,
    status VARCHAR,
    expires_at TIMESTAMPTZ,
    is_expired BOOLEAN,
    tenant_trade_name VARCHAR,
    tenant_legal_name VARCHAR,
    branding_config JSONB,
    case_state VARCHAR,
    is_intake_only BOOLEAN
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    RETURN QUERY
    SELECT * FROM auth.resolve_invitation_by_token(p_token_hash);
END $$;

ALTER FUNCTION public.resolve_invitation_by_token(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.resolve_invitation_by_token(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.resolve_invitation_by_token(VARCHAR) TO brades_app_user;

-- ----------------------------------------------------------------------------
-- 5. CONCURRENCY-SAFE INVITATION ACCEPTANCE COMMAND
-- ----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.cmd_accept_invitation(
    p_invitation_id VARCHAR
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_inv case_invitations;
    v_case onboarding_cases;
    v_user_email VARCHAR;
    v_grant_id VARCHAR := 'grnt_' || substr(replace(gen_random_uuid()::text, '-', ''), 1, 30);
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    -- Concurrency-safe lock on invitation
    SELECT * INTO v_inv
      FROM case_invitations
     WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVITATION_NOT_FOUND: %', p_invitation_id
            USING ERRCODE = 'P0002';
    END IF;

    IF v_inv.status = 'Accepted' THEN
        RAISE EXCEPTION 'INVITATION_ALREADY_ACCEPTED: %', p_invitation_id
            USING ERRCODE = '42501';
    END IF;
    IF v_inv.status = 'Revoked' THEN
        RAISE EXCEPTION 'INVITATION_REVOKED: %', p_invitation_id
            USING ERRCODE = '42501';
    END IF;
    IF v_inv.status <> 'Issued' OR v_inv.expires_at <= clock_timestamp() THEN
        UPDATE case_invitations SET status = 'Expired' WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id;
        RAISE EXCEPTION 'INVITATION_EXPIRED: %', p_invitation_id
            USING ERRCODE = '42501';
    END IF;

    -- Verify current user matches recipient_email
    v_user_email := auth.get_context_user_email();
    IF v_user_email IS NULL OR lower(btrim(v_user_email)) <> lower(btrim(v_inv.recipient_email)) THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: invitation is for % but authenticated user is %',
            v_inv.recipient_email, COALESCE(v_user_email, 'unknown')
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_case
      FROM onboarding_cases
     WHERE tenant_id = v_tenant AND case_id = v_inv.case_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', v_inv.case_id
            USING ERRCODE = 'P0002';
    END IF;

    -- Mark accepted
    UPDATE case_invitations
       SET status = 'Accepted'
     WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id;

    -- Establish portal access grant
    INSERT INTO portal_access_grants (
        tenant_id, grant_id, user_id, party_id, engagement_id,
        granted_capacity, scope_permissions, is_revoked, granted_at
    ) VALUES (
        v_tenant, v_grant_id, v_user, v_case.party_id, v_case.engagement_id,
        'PRIMARY_HOLDER', ARRAY['VIEW', 'EDIT_INTAKE', 'SUBMIT_ONBOARDING'], FALSE, now()
    );

    -- Advance Draft case to InProgress
    IF v_case.case_state = 'Draft' THEN
        UPDATE onboarding_cases
           SET case_state = 'InProgress', updated_at = now()
         WHERE tenant_id = v_tenant AND case_id = v_case.case_id;
    END IF;

    PERFORM append_case_audit(
        v_tenant, v_case.case_id, v_case.case_state,
        CASE WHEN v_case.case_state = 'Draft' THEN 'InProgress' ELSE v_case.case_state END,
        'INVITATION_ACCEPTED', 'user:' || v_user,
        jsonb_build_object('invitation_id', p_invitation_id, 'grant_id', v_grant_id)
    );

    RETURN jsonb_build_object(
        'status', 'ACCEPTED',
        'invitation_id', p_invitation_id,
        'case_id', v_case.case_id,
        'grant_id', v_grant_id
    );
END $$;

ALTER FUNCTION public.cmd_accept_invitation(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_accept_invitation(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_accept_invitation(VARCHAR) TO brades_app_user;

-- ----------------------------------------------------------------------------
-- 6. STAFF INVITATION REVOCATION COMMAND
-- ----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.cmd_revoke_invitation(
    p_invitation_id VARCHAR
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_inv case_invitations;
    v_auth JSONB;
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_inv
      FROM case_invitations
     WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVITATION_NOT_FOUND: %', p_invitation_id
            USING ERRCODE = 'P0002';
    END IF;

    -- Verify caller is authorized on the case
    v_auth := public.app_authorize_case_access(v_inv.case_id, 'EDIT_INTAKE');
    IF (v_auth ->> 'actor_type') <> 'STAFF' THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: only staff can revoke invitations'
            USING ERRCODE = '42501';
    END IF;

    IF v_inv.status <> 'Issued' THEN
        RAISE EXCEPTION 'INVITATION_NOT_ACTIVE: invitation status is %', v_inv.status
            USING ERRCODE = '42501';
    END IF;

    UPDATE case_invitations
       SET status = 'Revoked'
     WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id;

    RETURN jsonb_build_object('status', 'REVOKED', 'invitation_id', p_invitation_id);
END $$;

ALTER FUNCTION public.cmd_revoke_invitation(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_revoke_invitation(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_revoke_invitation(VARCHAR) TO brades_app_user;

-- ----------------------------------------------------------------------------
-- 7. REVISION-PROTECTED INTAKE SAVE COMMAND
-- ----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.cmd_save_intake_responses(
    p_case_id VARCHAR,
    p_expected_revision INT,
    p_responses JSONB
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_case onboarding_cases;
    v_auth JSONB;
    v_actor VARCHAR;
    v_item JSONB;
    v_step VARCHAR;
    v_field VARCHAR;
    v_val JSONB;
    v_new_revision INT;
    v_saved_count INT := 0;
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;
    IF p_case_id IS NULL OR p_expected_revision IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id and expected revision are required';
    END IF;

    v_case := app_lock_case(p_case_id);

    v_auth := public.app_authorize_case_access(p_case_id, 'EDIT_INTAKE');
    v_actor := v_auth ->> 'actor_id';

    IF v_case.case_state NOT IN ('Draft', 'InProgress', 'ChangesRequested') THEN
        RAISE EXCEPTION 'CASE_NOT_EDITABLE: case % is in state %', p_case_id, v_case.case_state;
    END IF;

    IF v_case.case_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: expected %, current %', p_expected_revision, v_case.case_revision;
    END IF;

    -- Upsert responses
    IF p_responses IS NOT NULL AND jsonb_typeof(p_responses) = 'array' THEN
        FOR v_item IN SELECT * FROM jsonb_array_elements(p_responses) LOOP
            v_step := v_item ->> 'step_key';
            v_field := v_item ->> 'field_key';
            v_val := v_item -> 'field_value';
            IF v_step IS NOT NULL AND v_field IS NOT NULL AND v_val IS NOT NULL THEN
                INSERT INTO onboarding_responses (
                    tenant_id, response_id, case_id, step_key, field_key, field_value,
                    is_invalidated_by_migration, updated_by_user_id, updated_at
                ) VALUES (
                    v_tenant, 'rsp_' || replace(gen_random_uuid()::text, '-', ''),
                    p_case_id, v_step, v_field, v_val,
                    FALSE, v_user, clock_timestamp()
                )
                ON CONFLICT (tenant_id, case_id, step_key, field_key)
                DO UPDATE SET
                    field_value = EXCLUDED.field_value,
                    is_invalidated_by_migration = FALSE,
                    updated_by_user_id = EXCLUDED.updated_by_user_id,
                    updated_at = EXCLUDED.updated_at;
                v_saved_count := v_saved_count + 1;
            END IF;
        END LOOP;
    END IF;

    v_new_revision := v_case.case_revision + 1;

    -- If operator is editing and is not the client, mark is_assisted = TRUE
    UPDATE onboarding_cases
       SET case_revision = v_new_revision,
           case_state = CASE WHEN case_state = 'Draft' THEN 'InProgress' ELSE case_state END,
           is_assisted = CASE WHEN (v_auth ->> 'actor_type') = 'STAFF' THEN TRUE ELSE is_assisted END,
           updated_at = now()
     WHERE tenant_id = v_tenant AND case_id = p_case_id;

    PERFORM append_case_audit(
        v_tenant, p_case_id, v_case.case_state,
        CASE WHEN v_case.case_state = 'Draft' THEN 'InProgress' ELSE v_case.case_state END,
        'SAVE_INTAKE', v_actor,
        jsonb_build_object(
            'revision', v_new_revision,
            'saved_fields', v_saved_count,
            'is_assisted', (v_auth ->> 'actor_type') = 'STAFF'
        )
    );

    RETURN jsonb_build_object(
        'case_id', p_case_id,
        'state', CASE WHEN v_case.case_state = 'Draft' THEN 'InProgress' ELSE v_case.case_state END,
        'revision', v_new_revision,
        'saved_count', v_saved_count,
        'is_assisted', CASE WHEN (v_auth ->> 'actor_type') = 'STAFF' THEN TRUE ELSE v_case.is_assisted END
    );
END $$;

ALTER FUNCTION public.cmd_save_intake_responses(VARCHAR, INT, JSONB) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_save_intake_responses(VARCHAR, INT, JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_save_intake_responses(VARCHAR, INT, JSONB) TO brades_app_user;

-- ----------------------------------------------------------------------------
-- 8. UPDATE cmd_approve_case: REJECT INTAKE-ONLY ENGAGEMENT ACTIVATION
-- ----------------------------------------------------------------------------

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

-- ----------------------------------------------------------------------------
-- 9. UPDATE app_list_authorized_cases: INCLUDE is_intake_only
-- ----------------------------------------------------------------------------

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
    is_intake_only BOOLEAN,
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
        c.is_intake_only,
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
                  AND g.scope_permissions && ARRAY['VIEW', 'SUBMIT_ONBOARDING', 'EDIT_ONBOARDING', 'EDIT_INTAKE']
           )
       )
     ORDER BY c.created_at DESC, c.case_id;
END $$;

ALTER FUNCTION public.app_list_authorized_cases() OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_list_authorized_cases() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_list_authorized_cases() TO brades_app_user;

-- ----------------------------------------------------------------------------
-- 10. GRANTS FOR COMMAND OWNER
-- ----------------------------------------------------------------------------

GRANT UPDATE ON public.case_invitations TO brades_command_owner;
GRANT INSERT ON public.portal_access_grants TO brades_command_owner;
GRANT INSERT, UPDATE ON public.onboarding_responses TO brades_command_owner;
