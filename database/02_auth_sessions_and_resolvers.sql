-- ============================================================================
-- Brades.AI Phase 2 Migration (0002):
--   1. auth.sessions and auth.login_attempts tables
--   2. Restricted authentication permissions for brades_auth_user
--   3. Narrow resolver functions for signed-in user's tenant memberships & grants
--   4. Case-level and engagement-level authorization functions
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 1. AUTH SESSIONS & LOGIN THROTTLING TABLES
-- ----------------------------------------------------------------------------

CREATE TABLE auth.sessions (
    session_id VARCHAR(64) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES auth.user_accounts(user_id) ON DELETE CASCADE,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    csrf_token VARCHAR(64) NOT NULL,
    active_tenant_id VARCHAR(36) REFERENCES public.tenants(tenant_id) ON DELETE SET NULL,
    ip_address VARCHAR(64),
    user_agent VARCHAR(512),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    revoked_reason VARCHAR(64),
    CONSTRAINT chk_session_expiry CHECK (expires_at > created_at)
);

CREATE INDEX idx_auth_sessions_user_id ON auth.sessions(user_id);
CREATE INDEX idx_auth_sessions_expires_at ON auth.sessions(expires_at);

CREATE TABLE auth.login_attempts (
    attempt_id BIGSERIAL PRIMARY KEY,
    email_normalized VARCHAR(255) NOT NULL,
    ip_address VARCHAR(64) NOT NULL DEFAULT '',
    succeeded BOOLEAN NOT NULL DEFAULT FALSE,
    attempted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_auth_login_attempts_email_time
    ON auth.login_attempts(email_normalized, attempted_at DESC);
CREATE INDEX idx_auth_login_attempts_ip_time
    ON auth.login_attempts(ip_address, attempted_at DESC);

ALTER TABLE auth.sessions OWNER TO brades_schema_owner;
ALTER TABLE auth.login_attempts OWNER TO brades_schema_owner;

-- ----------------------------------------------------------------------------
-- 2. NARROW RLS POLICIES FOR SCHEMA OWNER RESOLVER HELPERS
--    Applies ONLY to brades_schema_owner (NOLOGIN), never to brades_app_user
--    or brades_command_owner, preserving strict single-tenant RLS on all
--    runtime and command queries.
-- ----------------------------------------------------------------------------

CREATE POLICY resolver_tenant_lookup ON public.tenants
    FOR SELECT TO brades_schema_owner
    USING (NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL AND status = 'ACTIVE');

CREATE POLICY resolver_staff_lookup ON public.staff_memberships
    FOR SELECT TO brades_schema_owner
    USING (user_id = NULLIF(current_setting('app.current_user_id', true), '') AND is_active = TRUE);

CREATE POLICY resolver_portal_grant_lookup ON public.portal_access_grants
    FOR SELECT TO brades_schema_owner
    USING (user_id = NULLIF(current_setting('app.current_user_id', true), '') AND is_revoked = FALSE);

CREATE POLICY resolver_engagement_lookup ON public.service_engagements
    FOR SELECT TO brades_schema_owner
    USING (NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL);

CREATE POLICY resolver_party_lookup ON public.client_parties
    FOR SELECT TO brades_schema_owner
    USING (NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL);

-- ----------------------------------------------------------------------------
-- 3. INTERNAL AUTH SCHEMA HELPERS (owned by brades_schema_owner)
-- ----------------------------------------------------------------------------

CREATE FUNCTION auth.is_context_user_active() RETURNS BOOLEAN
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, auth, public, pg_temp
AS $$
DECLARE
    v_user VARCHAR := NULLIF(current_setting('app.current_user_id', true), '');
BEGIN
    IF v_user IS NULL THEN
        RETURN FALSE;
    END IF;
    RETURN EXISTS (
        SELECT 1
          FROM auth.user_accounts u
         WHERE u.user_id = v_user
           AND NOT u.is_suspended
    );
END $$;

CREATE FUNCTION auth.resolve_active_staff_memberships(p_tenant_id VARCHAR DEFAULT NULL)
RETURNS TABLE (
    tenant_id VARCHAR,
    tenant_legal_name VARCHAR,
    tenant_trade_name VARCHAR,
    jurisdiction_code VARCHAR,
    branding_config JSONB,
    membership_id VARCHAR,
    staff_email VARCHAR,
    full_name VARCHAR,
    roles TEXT[],
    team_scope VARCHAR
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, auth, pg_temp
AS $$
DECLARE
    v_user VARCHAR := NULLIF(current_setting('app.current_user_id', true), '');
    v_ctx_tenant VARCHAR := NULLIF(current_setting('app.current_tenant_id', true), '');
BEGIN
    IF v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    IF NOT auth.is_context_user_active() THEN
        RETURN;
    END IF;

    RETURN QUERY
    SELECT
        sm.tenant_id,
        t.legal_name AS tenant_legal_name,
        t.trade_name AS tenant_trade_name,
        t.jurisdiction_code,
        t.branding_config,
        sm.membership_id,
        sm.staff_email,
        sm.full_name,
        sm.roles,
        sm.team_scope
      FROM public.staff_memberships sm
      JOIN public.tenants t ON t.tenant_id = sm.tenant_id
     WHERE sm.user_id = v_user
       AND sm.is_active = TRUE
       AND t.status = 'ACTIVE'
       AND (p_tenant_id IS NULL OR sm.tenant_id = p_tenant_id)
       AND (v_ctx_tenant IS NULL OR sm.tenant_id = v_ctx_tenant)
     ORDER BY t.trade_name, sm.membership_id;
END $$;

CREATE FUNCTION auth.resolve_active_portal_grants(p_tenant_id VARCHAR DEFAULT NULL)
RETURNS TABLE (
    tenant_id VARCHAR,
    tenant_legal_name VARCHAR,
    tenant_trade_name VARCHAR,
    jurisdiction_code VARCHAR,
    branding_config JSONB,
    grant_id VARCHAR,
    party_id VARCHAR,
    party_display_name VARCHAR,
    party_type VARCHAR,
    engagement_id VARCHAR,
    engagement_name VARCHAR,
    industry_module VARCHAR,
    engagement_status VARCHAR,
    granted_capacity VARCHAR,
    scope_permissions TEXT[]
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, auth, pg_temp
AS $$
DECLARE
    v_user VARCHAR := NULLIF(current_setting('app.current_user_id', true), '');
    v_ctx_tenant VARCHAR := NULLIF(current_setting('app.current_tenant_id', true), '');
BEGIN
    IF v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    IF NOT auth.is_context_user_active() THEN
        RETURN;
    END IF;

    RETURN QUERY
    SELECT
        g.tenant_id,
        t.legal_name AS tenant_legal_name,
        t.trade_name AS tenant_trade_name,
        t.jurisdiction_code,
        t.branding_config,
        g.grant_id,
        g.party_id,
        cp.display_name AS party_display_name,
        cp.party_type,
        g.engagement_id,
        se.engagement_name,
        se.industry_module,
        se.status AS engagement_status,
        g.granted_capacity,
        g.scope_permissions
      FROM public.portal_access_grants g
      JOIN public.tenants t
        ON t.tenant_id = g.tenant_id
      JOIN public.service_engagements se
        ON se.tenant_id = g.tenant_id
       AND se.party_id = g.party_id
       AND se.engagement_id = g.engagement_id
      JOIN public.client_parties cp
        ON cp.tenant_id = g.tenant_id
       AND cp.party_id = g.party_id
     WHERE g.user_id = v_user
       AND g.is_revoked = FALSE
       AND t.status = 'ACTIVE'
       AND se.status IN ('PENDING_ONBOARDING', 'ACTIVE')
       AND cardinality(g.scope_permissions) > 0
       AND (p_tenant_id IS NULL OR g.tenant_id = p_tenant_id)
       AND (v_ctx_tenant IS NULL OR g.tenant_id = v_ctx_tenant)
     ORDER BY t.trade_name, g.grant_id;
END $$;

ALTER FUNCTION auth.is_context_user_active() OWNER TO brades_schema_owner;
ALTER FUNCTION auth.resolve_active_staff_memberships(VARCHAR) OWNER TO brades_schema_owner;
ALTER FUNCTION auth.resolve_active_portal_grants(VARCHAR) OWNER TO brades_schema_owner;

-- ----------------------------------------------------------------------------
-- 4. PUBLIC NARROW RESOLVER FUNCTIONS (owned by brades_command_owner)
-- ----------------------------------------------------------------------------

CREATE FUNCTION public.resolve_user_staff_memberships(p_tenant_id VARCHAR DEFAULT NULL)
RETURNS TABLE (
    tenant_id VARCHAR,
    tenant_legal_name VARCHAR,
    tenant_trade_name VARCHAR,
    jurisdiction_code VARCHAR,
    branding_config JSONB,
    membership_id VARCHAR,
    staff_email VARCHAR,
    full_name VARCHAR,
    roles TEXT[],
    team_scope VARCHAR
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    RETURN QUERY
    SELECT * FROM auth.resolve_active_staff_memberships(p_tenant_id);
END $$;

CREATE FUNCTION public.resolve_user_portal_grants(p_tenant_id VARCHAR DEFAULT NULL)
RETURNS TABLE (
    tenant_id VARCHAR,
    tenant_legal_name VARCHAR,
    tenant_trade_name VARCHAR,
    jurisdiction_code VARCHAR,
    branding_config JSONB,
    grant_id VARCHAR,
    party_id VARCHAR,
    party_display_name VARCHAR,
    party_type VARCHAR,
    engagement_id VARCHAR,
    engagement_name VARCHAR,
    industry_module VARCHAR,
    engagement_status VARCHAR,
    granted_capacity VARCHAR,
    scope_permissions TEXT[]
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    RETURN QUERY
    SELECT * FROM auth.resolve_active_portal_grants(p_tenant_id);
END $$;

CREATE FUNCTION public.resolve_user_tenants()
RETURNS TABLE (
    tenant_id VARCHAR,
    legal_name VARCHAR,
    trade_name VARCHAR,
    jurisdiction_code VARCHAR,
    branding_config JSONB,
    has_staff_membership BOOLEAN,
    staff_membership_id VARCHAR,
    staff_roles TEXT[],
    staff_team_scope VARCHAR,
    portal_grant_count INT,
    portal_engagement_ids TEXT[]
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF app_ctx_user() IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    WITH staff AS (
        SELECT * FROM auth.resolve_active_staff_memberships(NULL)
    ),
    portal AS (
        SELECT
            p.tenant_id,
            max(p.tenant_legal_name)::varchar AS tenant_legal_name,
            max(p.tenant_trade_name)::varchar AS tenant_trade_name,
            max(p.jurisdiction_code)::varchar AS jurisdiction_code,
            (array_agg(p.branding_config))[1] AS branding_config,
            count(*)::int AS grant_count,
            array_agg(DISTINCT p.engagement_id::text ORDER BY p.engagement_id::text) AS engagement_ids
          FROM auth.resolve_active_portal_grants(NULL) p
         GROUP BY p.tenant_id
    )
    SELECT
        COALESCE(s.tenant_id, p.tenant_id)::varchar AS tenant_id,
        COALESCE(s.tenant_legal_name, p.tenant_legal_name)::varchar AS legal_name,
        COALESCE(s.tenant_trade_name, p.tenant_trade_name)::varchar AS trade_name,
        COALESCE(s.jurisdiction_code, p.jurisdiction_code)::varchar AS jurisdiction_code,
        COALESCE(s.branding_config, p.branding_config) AS branding_config,
        (s.membership_id IS NOT NULL) AS has_staff_membership,
        s.membership_id::varchar AS staff_membership_id,
        COALESCE(s.roles, ARRAY[]::TEXT[]) AS staff_roles,
        s.team_scope::varchar AS staff_team_scope,
        COALESCE(p.grant_count, 0) AS portal_grant_count,
        COALESCE(p.engagement_ids, ARRAY[]::TEXT[]) AS portal_engagement_ids
      FROM staff s
      FULL OUTER JOIN portal p ON p.tenant_id = s.tenant_id
     ORDER BY COALESCE(s.tenant_trade_name, p.tenant_trade_name), COALESCE(s.tenant_id, p.tenant_id);
END $$;

-- ----------------------------------------------------------------------------
-- 5. CASE-LEVEL & ENGAGEMENT-LEVEL AUTHORIZATION FUNCTIONS
-- ----------------------------------------------------------------------------

CREATE FUNCTION public.app_authorize_case_access(
    p_case_id VARCHAR,
    p_action VARCHAR DEFAULT 'VIEW'
) RETURNS JSONB
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_tenant_status VARCHAR;
    v_member staff_memberships;
    v_has_staff BOOLEAN := FALSE;
    v_has_any_grant BOOLEAN := FALSE;
    v_case onboarding_cases;
    v_eng service_engagements;
    v_grant portal_access_grants;
    v_role_ok BOOLEAN := FALSE;
    v_scope_ok BOOLEAN := FALSE;
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    IF p_case_id IS NULL OR btrim(p_case_id) = '' THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id is required';
    END IF;

    IF p_action IS NULL OR p_action NOT IN (
        'VIEW', 'EDIT_INTAKE', 'SUBMIT', 'BEGIN_REVIEW',
        'REQUEST_OVERRIDE', 'DECIDE_OVERRIDE', 'APPROVE', 'VIEW_AUDIT'
    ) THEN
        RAISE EXCEPTION 'INVALID_INPUT: unsupported case action %', p_action;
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
       AND is_active = TRUE;
    v_has_staff := FOUND;

    SELECT EXISTS (
        SELECT 1
          FROM portal_access_grants g
          JOIN service_engagements se
            ON se.tenant_id = g.tenant_id
           AND se.party_id = g.party_id
           AND se.engagement_id = g.engagement_id
         WHERE g.tenant_id = v_tenant
           AND g.user_id = v_user
           AND g.is_revoked = FALSE
           AND se.status IN ('PENDING_ONBOARDING', 'ACTIVE')
           AND cardinality(g.scope_permissions) > 0
    ) INTO v_has_any_grant;

    IF NOT v_has_staff AND NOT v_has_any_grant THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: user % has no active membership or portal grant in tenant %', v_user, v_tenant
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_case
      FROM onboarding_cases
     WHERE tenant_id = v_tenant
       AND case_id = p_case_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', p_case_id
            USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO v_eng
      FROM service_engagements
     WHERE tenant_id = v_tenant
       AND engagement_id = v_case.engagement_id;

    -- 1. Evaluate active staff membership (role capability + assignment scope)
    IF v_has_staff THEN
        IF p_action = 'VIEW' THEN
            v_role_ok := v_member.roles && ARRAY[
                'AdviserOperator', 'CaseManager', 'ComplianceOfficer', 'TenantAdmin', 'Auditor'
            ];
        ELSIF p_action = 'VIEW_AUDIT' THEN
            v_role_ok := v_member.roles && ARRAY[
                'ComplianceOfficer', 'TenantAdmin', 'Auditor', 'CaseManager'
            ];
        ELSIF p_action IN ('EDIT_INTAKE', 'SUBMIT', 'BEGIN_REVIEW') THEN
            v_role_ok := v_member.roles && ARRAY['AdviserOperator', 'CaseManager'];
        ELSIF p_action = 'REQUEST_OVERRIDE' THEN
            v_role_ok := v_member.roles && ARRAY['AdviserOperator', 'CaseManager', 'ComplianceOfficer'];
        ELSIF p_action IN ('DECIDE_OVERRIDE', 'APPROVE') THEN
            v_role_ok := v_member.roles && ARRAY['ComplianceOfficer'];
        END IF;

        IF v_role_ok THEN
            IF v_member.roles && ARRAY['ComplianceOfficer', 'TenantAdmin', 'Auditor']
               OR v_member.team_scope IN ('ALL', 'TENANT_WIDE', 'ALL_CASES') THEN
                v_scope_ok := TRUE;
            ELSIF v_member.membership_id IS NOT DISTINCT FROM v_case.assigned_operator_id
               OR v_member.membership_id IS NOT DISTINCT FROM v_case.review_started_by
               OR v_member.membership_id IS NOT DISTINCT FROM v_eng.assigned_adviser_id
               OR v_member.membership_id IS NOT DISTINCT FROM v_eng.assigned_paraplanner_id THEN
                v_scope_ok := TRUE;
            END IF;

            IF v_scope_ok AND p_action = 'APPROVE' THEN
                IF v_member.membership_id IS NOT DISTINCT FROM v_case.assigned_operator_id
                   OR v_member.membership_id IS NOT DISTINCT FROM v_case.review_started_by THEN
                    RAISE EXCEPTION 'SEPARATION_OF_DUTIES: the reviewer or assigned operator cannot give final approval'
                        USING ERRCODE = '42501';
                END IF;
            END IF;

            IF v_scope_ok THEN
                RETURN jsonb_build_object(
                    'authorized', TRUE,
                    'actor_type', 'STAFF',
                    'actor_id', v_member.membership_id,
                    'membership_id', v_member.membership_id,
                    'roles', to_jsonb(v_member.roles),
                    'team_scope', v_member.team_scope,
                    'case_id', v_case.case_id,
                    'engagement_id', v_case.engagement_id,
                    'party_id', v_case.party_id,
                    'case_state', v_case.case_state,
                    'case_revision', v_case.case_revision
                );
            END IF;
        END IF;
    END IF;

    -- 2. Evaluate explicit unrevoked portal access grant for this case's party & engagement
    SELECT g.* INTO v_grant
      FROM portal_access_grants g
     WHERE g.tenant_id = v_tenant
       AND g.user_id = v_user
       AND g.party_id = v_case.party_id
       AND g.engagement_id = v_case.engagement_id
       AND g.is_revoked = FALSE
       AND v_eng.status IN ('PENDING_ONBOARDING', 'ACTIVE')
     ORDER BY g.granted_at DESC
     LIMIT 1;

    IF FOUND THEN
        IF p_action = 'VIEW' AND (
            v_grant.scope_permissions && ARRAY['VIEW', 'SUBMIT_ONBOARDING', 'EDIT_ONBOARDING']
        ) THEN
            RETURN jsonb_build_object(
                'authorized', TRUE,
                'actor_type', 'CLIENT',
                'actor_id', 'user:' || v_user,
                'grant_id', v_grant.grant_id,
                'granted_capacity', v_grant.granted_capacity,
                'scope_permissions', to_jsonb(v_grant.scope_permissions),
                'case_id', v_case.case_id,
                'engagement_id', v_case.engagement_id,
                'party_id', v_case.party_id,
                'case_state', v_case.case_state,
                'case_revision', v_case.case_revision
            );
        ELSIF p_action = 'EDIT_INTAKE' AND (
            v_grant.scope_permissions && ARRAY['SUBMIT_ONBOARDING', 'EDIT_ONBOARDING']
        ) THEN
            RETURN jsonb_build_object(
                'authorized', TRUE,
                'actor_type', 'CLIENT',
                'actor_id', 'user:' || v_user,
                'grant_id', v_grant.grant_id,
                'granted_capacity', v_grant.granted_capacity,
                'scope_permissions', to_jsonb(v_grant.scope_permissions),
                'case_id', v_case.case_id,
                'engagement_id', v_case.engagement_id,
                'party_id', v_case.party_id,
                'case_state', v_case.case_state,
                'case_revision', v_case.case_revision
            );
        ELSIF p_action = 'SUBMIT' AND (
            'SUBMIT_ONBOARDING' = ANY(v_grant.scope_permissions)
        ) THEN
            RETURN jsonb_build_object(
                'authorized', TRUE,
                'actor_type', 'CLIENT',
                'actor_id', 'user:' || v_user,
                'grant_id', v_grant.grant_id,
                'granted_capacity', v_grant.granted_capacity,
                'scope_permissions', to_jsonb(v_grant.scope_permissions),
                'case_id', v_case.case_id,
                'engagement_id', v_case.engagement_id,
                'party_id', v_case.party_id,
                'case_state', v_case.case_state,
                'case_revision', v_case.case_revision
            );
        END IF;
    END IF;

    RAISE EXCEPTION 'NOT_AUTHORIZED: user % is not authorized for % on case %', v_user, p_action, p_case_id
        USING ERRCODE = '42501';
END $$;

CREATE FUNCTION public.app_authorize_engagement_access(
    p_engagement_id VARCHAR,
    p_action VARCHAR DEFAULT 'VIEW'
) RETURNS JSONB
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_tenant_status VARCHAR;
    v_member staff_memberships;
    v_has_staff BOOLEAN := FALSE;
    v_has_any_grant BOOLEAN := FALSE;
    v_eng service_engagements;
    v_grant portal_access_grants;
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    IF p_engagement_id IS NULL OR btrim(p_engagement_id) = '' THEN
        RAISE EXCEPTION 'INVALID_INPUT: engagement_id is required';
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
       AND is_active = TRUE;
    v_has_staff := FOUND;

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

    SELECT * INTO v_eng
      FROM service_engagements
     WHERE tenant_id = v_tenant
       AND engagement_id = p_engagement_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ENGAGEMENT_NOT_FOUND: %', p_engagement_id
            USING ERRCODE = 'P0002';
    END IF;

    IF v_has_staff AND (
        v_member.roles && ARRAY['AdviserOperator', 'CaseManager', 'ComplianceOfficer', 'TenantAdmin', 'Auditor']
    ) THEN
        IF v_member.roles && ARRAY['ComplianceOfficer', 'TenantAdmin', 'Auditor']
           OR v_member.team_scope IN ('ALL', 'TENANT_WIDE', 'ALL_CASES')
           OR v_member.membership_id IS NOT DISTINCT FROM v_eng.assigned_adviser_id
           OR v_member.membership_id IS NOT DISTINCT FROM v_eng.assigned_paraplanner_id
           OR EXISTS (
               SELECT 1
                 FROM onboarding_cases c
                WHERE c.tenant_id = v_tenant
                  AND c.engagement_id = v_eng.engagement_id
                  AND (c.assigned_operator_id = v_member.membership_id
                       OR c.review_started_by = v_member.membership_id)
           ) THEN
            RETURN jsonb_build_object(
                'authorized', TRUE,
                'actor_type', 'STAFF',
                'actor_id', v_member.membership_id,
                'engagement_id', v_eng.engagement_id,
                'party_id', v_eng.party_id,
                'status', v_eng.status
            );
        END IF;
    END IF;

    SELECT g.* INTO v_grant
      FROM portal_access_grants g
     WHERE g.tenant_id = v_tenant
       AND g.user_id = v_user
       AND g.party_id = v_eng.party_id
       AND g.engagement_id = v_eng.engagement_id
       AND g.is_revoked = FALSE
       AND v_eng.status IN ('PENDING_ONBOARDING', 'ACTIVE')
       AND g.scope_permissions && ARRAY['VIEW', 'SUBMIT_ONBOARDING', 'EDIT_ONBOARDING']
     ORDER BY g.granted_at DESC
     LIMIT 1;

    IF FOUND THEN
        RETURN jsonb_build_object(
            'authorized', TRUE,
            'actor_type', 'CLIENT',
            'actor_id', 'user:' || v_user,
            'grant_id', v_grant.grant_id,
            'engagement_id', v_eng.engagement_id,
            'party_id', v_eng.party_id,
            'status', v_eng.status
        );
    END IF;

    RAISE EXCEPTION 'NOT_AUTHORIZED: user % is not authorized for % on engagement %', v_user, p_action, p_engagement_id
        USING ERRCODE = '42501';
END $$;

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

CREATE FUNCTION public.app_list_authorized_engagements()
RETURNS TABLE (
    engagement_id VARCHAR,
    party_id VARCHAR,
    party_display_name VARCHAR,
    party_type VARCHAR,
    industry_module VARCHAR,
    engagement_name VARCHAR,
    status VARCHAR,
    assigned_adviser_id VARCHAR,
    assigned_paraplanner_id VARCHAR,
    activated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ,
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

    SELECT t.status INTO v_tenant_status
      FROM tenants t
     WHERE t.tenant_id = v_tenant;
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
        se.engagement_id,
        se.party_id,
        cp.display_name AS party_display_name,
        cp.party_type,
        se.industry_module,
        se.engagement_name,
        se.status,
        se.assigned_adviser_id,
        se.assigned_paraplanner_id,
        se.activated_at,
        se.created_at,
        (CASE
            WHEN v_has_staff AND (
                v_is_tenant_wide_staff
                OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_adviser_id
                OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_paraplanner_id
                OR EXISTS (
                    SELECT 1
                      FROM onboarding_cases c
                     WHERE c.tenant_id = se.tenant_id
                       AND c.engagement_id = se.engagement_id
                       AND (c.assigned_operator_id = v_member.membership_id
                            OR c.review_started_by = v_member.membership_id)
                )
            ) THEN 'STAFF'
            ELSE 'CLIENT'
        END)::varchar AS access_actor_type
      FROM service_engagements se
      JOIN client_parties cp
        ON cp.tenant_id = se.tenant_id
       AND cp.party_id = se.party_id
     WHERE se.tenant_id = v_tenant
       AND (
           (v_has_staff AND (
               v_is_tenant_wide_staff
               OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_adviser_id
               OR v_member.membership_id IS NOT DISTINCT FROM se.assigned_paraplanner_id
               OR EXISTS (
                   SELECT 1
                     FROM onboarding_cases c
                    WHERE c.tenant_id = se.tenant_id
                      AND c.engagement_id = se.engagement_id
                      AND (c.assigned_operator_id = v_member.membership_id
                           OR c.review_started_by = v_member.membership_id)
               )
           ))
           OR EXISTS (
               SELECT 1
                 FROM portal_access_grants g
                WHERE g.tenant_id = se.tenant_id
                  AND g.user_id = v_user
                  AND g.party_id = se.party_id
                  AND g.engagement_id = se.engagement_id
                  AND g.is_revoked = FALSE
                  AND se.status IN ('PENDING_ONBOARDING', 'ACTIVE')
                  AND g.scope_permissions && ARRAY['VIEW', 'SUBMIT_ONBOARDING', 'EDIT_ONBOARDING']
           )
       )
     ORDER BY se.created_at DESC, se.engagement_id;
END $$;

-- ----------------------------------------------------------------------------
-- 6. OWNERSHIP AND RESTRICTED GRANTS
-- ----------------------------------------------------------------------------

ALTER FUNCTION public.resolve_user_staff_memberships(VARCHAR) OWNER TO brades_command_owner;
ALTER FUNCTION public.resolve_user_portal_grants(VARCHAR) OWNER TO brades_command_owner;
ALTER FUNCTION public.resolve_user_tenants() OWNER TO brades_command_owner;
ALTER FUNCTION public.app_authorize_case_access(VARCHAR, VARCHAR) OWNER TO brades_command_owner;
ALTER FUNCTION public.app_authorize_engagement_access(VARCHAR, VARCHAR) OWNER TO brades_command_owner;
ALTER FUNCTION public.app_list_authorized_cases() OWNER TO brades_command_owner;
ALTER FUNCTION public.app_list_authorized_engagements() OWNER TO brades_command_owner;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA auth FROM PUBLIC;
REVOKE ALL ON FUNCTION
    public.resolve_user_staff_memberships(VARCHAR),
    public.resolve_user_portal_grants(VARCHAR),
    public.resolve_user_tenants(),
    public.app_authorize_case_access(VARCHAR, VARCHAR),
    public.app_authorize_engagement_access(VARCHAR, VARCHAR),
    public.app_list_authorized_cases(),
    public.app_list_authorized_engagements()
FROM PUBLIC;

-- Allow brades_schema_owner helpers to call context functions in public
GRANT USAGE ON SCHEMA public TO brades_schema_owner;
GRANT EXECUTE ON FUNCTION public.app_ctx_user(), public.app_ctx_tenant() TO brades_schema_owner;

-- Allow brades_command_owner to execute the narrow auth resolver helpers
GRANT USAGE ON SCHEMA auth TO brades_command_owner;
GRANT EXECUTE ON FUNCTION
    auth.is_context_user_active(),
    auth.resolve_active_staff_memberships(VARCHAR),
    auth.resolve_active_portal_grants(VARCHAR)
TO brades_command_owner;

-- Allow brades_app_user to execute only the public resolver and authorization functions
GRANT EXECUTE ON FUNCTION
    public.resolve_user_staff_memberships(VARCHAR),
    public.resolve_user_portal_grants(VARCHAR),
    public.resolve_user_tenants(),
    public.app_authorize_case_access(VARCHAR, VARCHAR),
    public.app_authorize_engagement_access(VARCHAR, VARCHAR),
    public.app_list_authorized_cases(),
    public.app_list_authorized_engagements()
TO brades_app_user;

-- Restricted authentication permissions for brades_auth_user (and explicit revoke from brades_app_user)
REVOKE ALL ON TABLE auth.user_accounts, auth.sessions, auth.login_attempts FROM PUBLIC, brades_app_user;

GRANT USAGE ON SCHEMA auth TO brades_auth_user;

GRANT SELECT ON auth.user_accounts TO brades_auth_user;
GRANT INSERT (user_id, auth_email, password_hash, is_mfa_enabled, mfa_secret_encrypted)
    ON auth.user_accounts TO brades_auth_user;
GRANT UPDATE (password_hash, is_mfa_enabled, mfa_secret_encrypted)
    ON auth.user_accounts TO brades_auth_user;

GRANT SELECT, INSERT ON auth.sessions TO brades_auth_user;
GRANT UPDATE (active_tenant_id, last_seen_at, revoked_at, revoked_reason)
    ON auth.sessions TO brades_auth_user;

GRANT SELECT, INSERT, DELETE ON auth.login_attempts TO brades_auth_user;
GRANT USAGE, SELECT ON SEQUENCE auth.login_attempts_attempt_id_seq TO brades_auth_user;
