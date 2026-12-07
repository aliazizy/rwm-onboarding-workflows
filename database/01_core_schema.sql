-- ============================================================================
-- Brades.AI core schema: proof-of-architecture onboarding slice
--
-- Apply as a bootstrap superuser to a NEW, EMPTY database, after 00_roles.sql.
-- At the end of this script, tables are owned by brades_schema_owner and all
-- functions by brades_command_owner (NOSUPERUSER, NOBYPASSRLS).
--
-- Trust boundary: the database cannot authenticate end users. The application
-- server authenticates the request, then sets transaction-local
-- app.current_tenant_id and app.current_user_id. Commands derive tenant and
-- actor ONLY from that context, never from caller-supplied parameters.
-- A compromised application server can still act as any user in a tenant.
-- ============================================================================

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA auth;
REVOKE ALL ON SCHEMA auth FROM PUBLIC;

-- ----------------------------------------------------------------------------
-- 1. AUTHENTICATION (minimal auth data; email is personal data)
--    No grants to brades_app_user. Intended for a separate auth service role.
-- ----------------------------------------------------------------------------

CREATE TABLE auth.user_accounts (
    user_id VARCHAR(36) PRIMARY KEY,
    auth_email VARCHAR(255) UNIQUE NOT NULL,
    password_hash VARCHAR(255),
    is_mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    mfa_secret_encrypted VARCHAR(512),
    is_suspended BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ----------------------------------------------------------------------------
-- 2. TENANTS, STAFF, CLIENT PARTIES
-- ----------------------------------------------------------------------------

CREATE TABLE tenants (
    tenant_id VARCHAR(36) PRIMARY KEY,
    legal_name VARCHAR(255) NOT NULL,
    trade_name VARCHAR(255) NOT NULL,
    jurisdiction_code VARCHAR(3) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
    branding_config JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE staff_memberships (
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(tenant_id) ON DELETE RESTRICT,
    membership_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES auth.user_accounts(user_id) ON DELETE RESTRICT,
    staff_email VARCHAR(255) NOT NULL,
    full_name VARCHAR(255) NOT NULL,
    roles TEXT[] NOT NULL,
    team_scope VARCHAR(64) NOT NULL DEFAULT 'ASSIGNED_ONLY',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, membership_id),
    UNIQUE (tenant_id, user_id)
);

CREATE TABLE tenant_person_profiles (
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(tenant_id) ON DELETE RESTRICT,
    person_id VARCHAR(36) NOT NULL,
    first_name VARCHAR(128) NOT NULL,
    last_name VARCHAR(128) NOT NULL,
    date_of_birth DATE,
    contact_email VARCHAR(255),            -- nullable: assisted / non-portal clients
    contact_phone VARCHAR(32),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, person_id)
);

CREATE TABLE client_parties (
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(tenant_id) ON DELETE RESTRICT,
    party_id VARCHAR(36) NOT NULL,
    party_type VARCHAR(32) NOT NULL,       -- INDIVIDUAL, JOINT_RELATIONSHIP, CORPORATE, TRUST
    display_name VARCHAR(255) NOT NULL,
    registration_number VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, party_id)
);

CREATE TABLE party_participants (
    tenant_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    party_id VARCHAR(36) NOT NULL,
    person_id VARCHAR(36),
    corporate_party_id VARCHAR(36),
    role_type VARCHAR(32) NOT NULL,        -- PRIMARY_HOLDER, JOINT_MEMBER, DIRECTOR, UBO, TRUSTEE ...
    ownership_percentage NUMERIC(5,2),
    has_signing_authority BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, participant_id),
    UNIQUE (tenant_id, party_id, participant_id),
    FOREIGN KEY (tenant_id, party_id) REFERENCES client_parties(tenant_id, party_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, person_id) REFERENCES tenant_person_profiles(tenant_id, person_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, corporate_party_id) REFERENCES client_parties(tenant_id, party_id) ON DELETE RESTRICT,
    CHECK ((person_id IS NOT NULL) <> (corporate_party_id IS NOT NULL))
);

CREATE TABLE service_engagements (
    tenant_id VARCHAR(36) NOT NULL,
    engagement_id VARCHAR(36) NOT NULL,
    party_id VARCHAR(36) NOT NULL,
    industry_module VARCHAR(32) NOT NULL,
    engagement_name VARCHAR(128) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING_ONBOARDING',
    assigned_adviser_id VARCHAR(36),
    assigned_paraplanner_id VARCHAR(36),
    activated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, engagement_id),
    UNIQUE (tenant_id, party_id, engagement_id),
    FOREIGN KEY (tenant_id, party_id) REFERENCES client_parties(tenant_id, party_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, assigned_adviser_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, assigned_paraplanner_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_engagement_status CHECK (status IN ('PENDING_ONBOARDING', 'ACTIVE', 'SUSPENDED', 'TERMINATED'))
);

CREATE TABLE portal_access_grants (
    tenant_id VARCHAR(36) NOT NULL,
    grant_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES auth.user_accounts(user_id) ON DELETE RESTRICT,
    party_id VARCHAR(36) NOT NULL,
    engagement_id VARCHAR(36) NOT NULL,
    granted_capacity VARCHAR(32) NOT NULL,
    scope_permissions TEXT[] NOT NULL,     -- e.g. SUBMIT_ONBOARDING, VIEW
    is_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, grant_id),
    FOREIGN KEY (tenant_id, party_id, engagement_id)
        REFERENCES service_engagements(tenant_id, party_id, engagement_id) ON DELETE RESTRICT
);

-- ----------------------------------------------------------------------------
-- 3. WORKFLOWS (published versions are immutable: no UPDATE/DELETE grant)
--
-- JSON contracts read by case_missing_requirements():
--   form_schema.required_fields                   ["step.field", ...]
--   required_checks                               ["CHECK_TYPE", ...] per KYC participant
--   required_documents                            ["DOC_CATEGORY", ...]
--   approval_policy.kyc_participant_roles         party roles that must be on the case
--   approval_policy.signature_document_categories categories each required signer signs
--   approval_policy.approver_roles                default ["ComplianceOfficer"]
--   approval_policy.override_approver_roles       default ["ComplianceOfficer"]
-- ----------------------------------------------------------------------------

CREATE TABLE workflow_definitions (
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(tenant_id) ON DELETE RESTRICT,
    workflow_id VARCHAR(64) NOT NULL,
    name VARCHAR(128) NOT NULL,
    industry_module VARCHAR(32) NOT NULL,
    target_party_type VARCHAR(32) NOT NULL,
    jurisdiction_code VARCHAR(3) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, workflow_id)
);

CREATE TABLE workflow_versions (
    tenant_id VARCHAR(36) NOT NULL,
    workflow_id VARCHAR(64) NOT NULL,
    version_number INT NOT NULL,
    form_schema JSONB NOT NULL,
    required_checks JSONB NOT NULL,
    required_documents JSONB NOT NULL,
    approval_policy JSONB NOT NULL,
    published_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, workflow_id, version_number),
    FOREIGN KEY (tenant_id, workflow_id) REFERENCES workflow_definitions(tenant_id, workflow_id) ON DELETE RESTRICT
);

-- Global reference data: which check types may ever be resolved by override.
CREATE TABLE verification_check_types (
    check_type VARCHAR(64) PRIMARY KEY,
    override_allowed BOOLEAN NOT NULL,
    description TEXT NOT NULL
);

INSERT INTO verification_check_types (check_type, override_allowed, description) VALUES
    ('BIOMETRIC_IDENTITY',    TRUE,  'Document and liveness identity verification; alternative evidence permitted with dual authorisation.'),
    ('ADDRESS_VERIFICATION',  TRUE,  'Proof of address; alternative evidence permitted with dual authorisation.'),
    ('REGISTRY_UBO',          TRUE,  'Registry beneficial-ownership lookup; certified register permitted with dual authorisation.'),
    ('SANCTIONS_SCREENING',   FALSE, 'Sanctions screening. Potential matches must be resolved by the screening process, never by generic override.'),
    ('DOCUMENT_AUTHENTICITY', FALSE, 'Forgery/tamper detection. Never overridable.'),
    ('PEP_ASSESSMENT',        FALSE, 'Risk-based PEP assessment and EDD. Requires a dedicated PEP decision workflow (not yet implemented); PEP status alone is not grounds for rejection.');

-- ----------------------------------------------------------------------------
-- 4. ONBOARDING CASES
-- ----------------------------------------------------------------------------

CREATE TABLE onboarding_cases (
    tenant_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    party_id VARCHAR(36) NOT NULL,
    engagement_id VARCHAR(36) NOT NULL,
    workflow_id VARCHAR(64) NOT NULL,
    workflow_version INT NOT NULL,
    case_state VARCHAR(32) NOT NULL DEFAULT 'Draft',
    case_revision INT NOT NULL DEFAULT 1,
    snapshot_hash VARCHAR(64),              -- set by cmd_begin_review
    is_assisted BOOLEAN NOT NULL DEFAULT FALSE,
    assigned_operator_id VARCHAR(36),
    review_started_by VARCHAR(36),
    submitted_at TIMESTAMPTZ,
    under_review_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, case_id),
    UNIQUE (tenant_id, case_id, party_id),
    -- The case's party must be the engagement's party.
    FOREIGN KEY (tenant_id, party_id, engagement_id)
        REFERENCES service_engagements(tenant_id, party_id, engagement_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, workflow_id, workflow_version)
        REFERENCES workflow_versions(tenant_id, workflow_id, version_number) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, assigned_operator_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, review_started_by) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_case_state CHECK (case_state IN
        ('Draft', 'InProgress', 'Submitted', 'ChangesRequested', 'UnderReview', 'Approved', 'Rejected', 'Withdrawn', 'Closed'))
);

-- Full chain enforced: case -> (case party = engagement party) -> participant of that party.
CREATE TABLE case_participants (
    tenant_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    party_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    is_required_kyc BOOLEAN NOT NULL DEFAULT TRUE,
    is_required_signer BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, case_id, participant_id),
    FOREIGN KEY (tenant_id, case_id, party_id)
        REFERENCES onboarding_cases(tenant_id, case_id, party_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, party_id, participant_id)
        REFERENCES party_participants(tenant_id, party_id, participant_id) ON DELETE RESTRICT
);

CREATE TABLE case_invitations (
    tenant_id VARCHAR(36) NOT NULL,
    invitation_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    recipient_email VARCHAR(255) NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'Issued',
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, invitation_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE RESTRICT,
    CONSTRAINT chk_invitation_status CHECK (status IN ('Issued', 'Accepted', 'Expired', 'Revoked'))
);

CREATE TABLE onboarding_responses (
    tenant_id VARCHAR(36) NOT NULL,
    response_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    step_key VARCHAR(64) NOT NULL,
    field_key VARCHAR(64) NOT NULL,
    field_value JSONB NOT NULL,
    is_invalidated_by_migration BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by_user_id VARCHAR(36) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, response_id),
    UNIQUE (tenant_id, case_id, step_key, field_key),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE RESTRICT
);

CREATE TABLE case_documents (
    tenant_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    document_family_id VARCHAR(36) NOT NULL,
    predecessor_document_id VARCHAR(36),
    doc_category VARCHAR(64) NOT NULL,
    blob_storage_key VARCHAR(512) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_bytes BIGINT NOT NULL,
    mime_type VARCHAR(128) NOT NULL,
    sha256_hash VARCHAR(64) NOT NULL,
    deficiency_reason TEXT,
    is_superseded BOOLEAN NOT NULL DEFAULT FALSE,
    uploaded_by_user_id VARCHAR(36) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, document_id),
    UNIQUE (tenant_id, case_id, document_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE RESTRICT,
    -- Predecessor must be in the same case.
    FOREIGN KEY (tenant_id, case_id, predecessor_document_id)
        REFERENCES case_documents(tenant_id, case_id, document_id) ON DELETE RESTRICT
);

CREATE TABLE case_signatures (
    tenant_id VARCHAR(36) NOT NULL,
    signature_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    document_sha256 VARCHAR(64) NOT NULL,   -- exact document version signed
    signer_user_id VARCHAR(36) NOT NULL REFERENCES auth.user_accounts(user_id) ON DELETE RESTRICT,
    signer_capacity VARCHAR(64) NOT NULL,
    signature_type VARCHAR(32) NOT NULL,
    signature_evidence JSONB NOT NULL,
    signed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, signature_id),
    FOREIGN KEY (tenant_id, case_id, participant_id)
        REFERENCES case_participants(tenant_id, case_id, participant_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, case_id, document_id)
        REFERENCES case_documents(tenant_id, case_id, document_id) ON DELETE RESTRICT
);

CREATE TABLE verification_checks (
    tenant_id VARCHAR(36) NOT NULL,
    check_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    check_type VARCHAR(64) NOT NULL REFERENCES verification_check_types(check_type),
    status VARCHAR(32) NOT NULL DEFAULT 'NotStarted',
    provider_name VARCHAR(64),
    provider_reference_id VARCHAR(128),
    result_payload JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, check_id),
    UNIQUE (tenant_id, case_id, participant_id, check_type),
    UNIQUE (tenant_id, check_id, case_id),
    FOREIGN KEY (tenant_id, case_id, participant_id)
        REFERENCES case_participants(tenant_id, case_id, participant_id) ON DELETE RESTRICT,
    CONSTRAINT chk_verification_status CHECK (status IN ('NotStarted', 'Pending', 'Passed', 'NeedsReview', 'Failed', 'ProviderError'))
);

CREATE TABLE verification_attempts (
    tenant_id VARCHAR(36) NOT NULL,
    attempt_id VARCHAR(36) NOT NULL,
    check_id VARCHAR(36) NOT NULL,
    attempt_number INT NOT NULL,
    provider_name VARCHAR(64) NOT NULL,
    outbound_idempotency_key VARCHAR(128) NOT NULL,
    status VARCHAR(32) NOT NULL,
    raw_response JSONB NOT NULL DEFAULT '{}',
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, attempt_id),
    UNIQUE (tenant_id, check_id, attempt_number),
    UNIQUE (tenant_id, provider_name, outbound_idempotency_key),
    FOREIGN KEY (tenant_id, check_id) REFERENCES verification_checks(tenant_id, check_id) ON DELETE RESTRICT
);

CREATE TABLE inbound_webhook_events (
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(tenant_id) ON DELETE RESTRICT,
    event_id VARCHAR(36) NOT NULL,
    provider_name VARCHAR(64) NOT NULL,
    provider_event_id VARCHAR(128) NOT NULL,
    payload JSONB NOT NULL,
    processed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, event_id),
    UNIQUE (tenant_id, provider_name, provider_event_id)
);

CREATE TABLE compliance_overrides (
    tenant_id VARCHAR(36) NOT NULL,
    override_id VARCHAR(36) NOT NULL,
    check_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    override_status VARCHAR(32) NOT NULL DEFAULT 'PendingApproval',
    override_category VARCHAR(64) NOT NULL,          -- descriptive only; never used for eligibility
    alternative_evidence_document_id VARCHAR(36) NOT NULL,
    justification_rationale TEXT NOT NULL,
    requester_membership_id VARCHAR(36) NOT NULL,
    approver_membership_id VARCHAR(36),
    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at TIMESTAMPTZ,
    decision_notes TEXT,
    PRIMARY KEY (tenant_id, override_id),
    FOREIGN KEY (tenant_id, check_id, case_id) REFERENCES verification_checks(tenant_id, check_id, case_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, case_id, alternative_evidence_document_id)
        REFERENCES case_documents(tenant_id, case_id, document_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, requester_membership_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, approver_membership_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_override_status CHECK (override_status IN ('PendingApproval', 'Approved', 'Rejected')),
    CONSTRAINT chk_override_decision_integrity CHECK (
        (override_status = 'PendingApproval' AND approver_membership_id IS NULL AND decided_at IS NULL)
        OR (override_status IN ('Approved', 'Rejected')
            AND approver_membership_id IS NOT NULL
            AND decided_at IS NOT NULL
            AND approver_membership_id <> requester_membership_id)
    )
);

CREATE TABLE case_approvals (
    tenant_id VARCHAR(36) NOT NULL,
    approval_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    case_revision INT NOT NULL,             -- revision that was reviewed
    snapshot_hash VARCHAR(64) NOT NULL,     -- evidence snapshot that was reviewed
    workflow_version INT NOT NULL,
    signoff_type VARCHAR(64) NOT NULL,
    decision VARCHAR(32) NOT NULL,
    signoff_membership_id VARCHAR(36) NOT NULL,
    formal_notes TEXT,
    signed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, approval_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, signoff_membership_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_approval_decision CHECK (decision IN ('APPROVED', 'REJECTED'))
);

-- At most one final compliance sign-off per case.
CREATE UNIQUE INDEX uq_case_final_signoff ON case_approvals (tenant_id, case_id)
    WHERE signoff_type = 'COMPLIANCE_FINAL_SIGNOFF';

-- Per-case hash chain. UNIQUE on previous hash prevents forks.
CREATE TABLE case_transition_audits (
    tenant_id VARCHAR(36) NOT NULL,
    audit_index BIGSERIAL,
    case_id VARCHAR(36) NOT NULL,
    from_state VARCHAR(32) NOT NULL,
    to_state VARCHAR(32) NOT NULL,
    trigger_action VARCHAR(64) NOT NULL,
    actor_id VARCHAR(64) NOT NULL,
    is_impersonated BOOLEAN NOT NULL DEFAULT FALSE,
    real_operator_id VARCHAR(36),
    event_payload JSONB NOT NULL DEFAULT '{}',
    previous_record_hash VARCHAR(64) NOT NULL,
    current_record_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, audit_index),
    UNIQUE (tenant_id, case_id, previous_record_hash),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE RESTRICT
);

CREATE TABLE tenant_audit_events (
    tenant_id VARCHAR(36) NOT NULL,
    event_index BIGSERIAL,
    event_type VARCHAR(64) NOT NULL,
    actor_id VARCHAR(64) NOT NULL,
    target_resource VARCHAR(128) NOT NULL,
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, event_index)
);

-- ----------------------------------------------------------------------------
-- 5. REQUEST CONTEXT AND INTERNAL HELPERS
--    All functions: fixed search_path, owned by brades_command_owner,
--    EXECUTE revoked from PUBLIC (section 9).
-- ----------------------------------------------------------------------------

CREATE FUNCTION app_ctx_tenant() RETURNS VARCHAR
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$ SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::varchar $$;

CREATE FUNCTION app_ctx_user() RETURNS VARCHAR
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$ SELECT NULLIF(current_setting('app.current_user_id', true), '')::varchar $$;

-- Resolves the calling staff member from trusted request context only.
CREATE FUNCTION app_require_staff(p_allowed_roles TEXT[]) RETURNS staff_memberships
LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_member staff_memberships;
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;
    SELECT * INTO v_member FROM staff_memberships
     WHERE tenant_id = v_tenant AND user_id = v_user AND is_active;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ACTOR_NOT_ACTIVE_MEMBER: user % is not active staff in tenant %', v_user, v_tenant
            USING ERRCODE = '42501';
    END IF;
    IF p_allowed_roles IS NOT NULL AND NOT (v_member.roles && p_allowed_roles) THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: membership % lacks any of %', v_member.membership_id, p_allowed_roles
            USING ERRCODE = '42501';
    END IF;
    RETURN v_member;
END $$;

-- Locks the case row in the context tenant. RLS makes other tenants' cases invisible.
CREATE FUNCTION app_lock_case(p_case_id VARCHAR) RETURNS onboarding_cases
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_case onboarding_cases;
BEGIN
    IF p_case_id IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id is required';
    END IF;
    SELECT * INTO v_case FROM onboarding_cases
     WHERE tenant_id = app_ctx_tenant() AND case_id = p_case_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', p_case_id;
    END IF;
    RETURN v_case;
END $$;

-- Deterministic hash of everything an approver relies on.
CREATE FUNCTION compute_case_snapshot(p_tenant_id VARCHAR, p_case_id VARCHAR) RETURNS VARCHAR
LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
SELECT encode(sha256(convert_to(jsonb_build_object(
    'case', (SELECT jsonb_build_array(c.workflow_id, c.workflow_version, c.party_id, c.engagement_id)
               FROM onboarding_cases c WHERE c.tenant_id = p_tenant_id AND c.case_id = p_case_id),
    'participants', (SELECT COALESCE(jsonb_agg(jsonb_build_array(participant_id, is_required_kyc, is_required_signer)
                                     ORDER BY participant_id), '[]'::jsonb)
                       FROM case_participants WHERE tenant_id = p_tenant_id AND case_id = p_case_id),
    'responses', (SELECT COALESCE(jsonb_agg(jsonb_build_array(step_key, field_key, field_value, is_invalidated_by_migration)
                                  ORDER BY step_key, field_key), '[]'::jsonb)
                    FROM onboarding_responses WHERE tenant_id = p_tenant_id AND case_id = p_case_id),
    'documents', (SELECT COALESCE(jsonb_agg(jsonb_build_array(document_id, doc_category, sha256_hash, is_superseded)
                                  ORDER BY document_id), '[]'::jsonb)
                    FROM case_documents WHERE tenant_id = p_tenant_id AND case_id = p_case_id),
    'signatures', (SELECT COALESCE(jsonb_agg(jsonb_build_array(signature_id, participant_id, document_id, document_sha256, signer_user_id)
                                   ORDER BY signature_id), '[]'::jsonb)
                     FROM case_signatures WHERE tenant_id = p_tenant_id AND case_id = p_case_id),
    'checks', (SELECT COALESCE(jsonb_agg(jsonb_build_array(check_id, participant_id, check_type, status)
                               ORDER BY check_id), '[]'::jsonb)
                 FROM verification_checks WHERE tenant_id = p_tenant_id AND case_id = p_case_id),
    'approved_overrides', (SELECT COALESCE(jsonb_agg(jsonb_build_array(override_id, check_id, approver_membership_id)
                                           ORDER BY override_id), '[]'::jsonb)
                             FROM compliance_overrides
                            WHERE tenant_id = p_tenant_id AND case_id = p_case_id AND override_status = 'Approved')
)::text, 'UTF8')), 'hex')
$$;

-- Evaluates the case against its PINNED workflow version.
-- p_stage = 'SUBMIT': checks may be Passed or NeedsReview.
-- p_stage = 'APPROVE': checks must be Passed, or NeedsReview with an approved,
--                      policy-eligible override.
CREATE FUNCTION case_missing_requirements(p_tenant_id VARCHAR, p_case_id VARCHAR, p_stage VARCHAR) RETURNS TEXT[]
LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_case onboarding_cases;
    v_wv workflow_versions;
    v_missing TEXT[] := ARRAY[]::TEXT[];
    r RECORD;
BEGIN
    IF p_stage IS NULL OR p_stage NOT IN ('SUBMIT', 'APPROVE') THEN
        RAISE EXCEPTION 'INVALID_INPUT: unknown stage %', p_stage;
    END IF;

    SELECT * INTO v_case FROM onboarding_cases WHERE tenant_id = p_tenant_id AND case_id = p_case_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', p_case_id;
    END IF;

    SELECT * INTO v_wv FROM workflow_versions
     WHERE tenant_id = p_tenant_id AND workflow_id = v_case.workflow_id AND version_number = v_case.workflow_version;

    -- 1. Every party participant whose role requires KYC must be on the case.
    FOR r IN
        SELECT pp.participant_id
          FROM party_participants pp
         WHERE pp.tenant_id = p_tenant_id
           AND pp.party_id = v_case.party_id
           AND pp.role_type IN (SELECT jsonb_array_elements_text(
                   COALESCE(v_wv.approval_policy -> 'kyc_participant_roles', '[]'::jsonb)))
           AND NOT EXISTS (SELECT 1 FROM case_participants cp
                            WHERE cp.tenant_id = p_tenant_id AND cp.case_id = p_case_id
                              AND cp.participant_id = pp.participant_id AND cp.is_required_kyc)
         ORDER BY pp.participant_id
    LOOP
        v_missing := array_append(v_missing, 'PARTICIPANT_NOT_ON_CASE:' || r.participant_id);
    END LOOP;

    IF NOT EXISTS (SELECT 1 FROM case_participants
                    WHERE tenant_id = p_tenant_id AND case_id = p_case_id AND is_required_kyc) THEN
        v_missing := array_append(v_missing, 'NO_KYC_PARTICIPANTS');
    END IF;

    -- 2. Every required check must exist for every KYC participant and be satisfied.
    FOR r IN
        SELECT cp.participant_id, req.check_type, vc.check_id, vc.status,
               COALESCE(t.override_allowed, FALSE) AS override_allowed,
               EXISTS (SELECT 1 FROM compliance_overrides o
                        WHERE o.tenant_id = p_tenant_id AND o.check_id = vc.check_id
                          AND o.override_status = 'Approved') AS has_approved_override
          FROM case_participants cp
          CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE(v_wv.required_checks, '[]'::jsonb)) AS req(check_type)
          LEFT JOIN verification_checks vc
                 ON vc.tenant_id = cp.tenant_id AND vc.case_id = cp.case_id
                AND vc.participant_id = cp.participant_id AND vc.check_type = req.check_type
          LEFT JOIN verification_check_types t ON t.check_type = req.check_type
         WHERE cp.tenant_id = p_tenant_id AND cp.case_id = p_case_id AND cp.is_required_kyc
         ORDER BY cp.participant_id, req.check_type
    LOOP
        IF r.check_id IS NULL THEN
            v_missing := array_append(v_missing, 'CHECK_MISSING:' || r.participant_id || ':' || r.check_type);
        ELSIF r.status = 'Passed' THEN
            NULL;
        ELSIF p_stage = 'SUBMIT' AND r.status = 'NeedsReview' THEN
            NULL;
        ELSIF p_stage = 'APPROVE' AND r.status = 'NeedsReview' AND r.override_allowed AND r.has_approved_override THEN
            NULL;
        ELSE
            v_missing := array_append(v_missing,
                'CHECK_NOT_SATISFIED:' || r.participant_id || ':' || r.check_type || ':' || r.status);
        END IF;
    END LOOP;

    -- 3. Required documents: a current (non-superseded) document per category.
    FOR r IN
        SELECT req.category
          FROM jsonb_array_elements_text(COALESCE(v_wv.required_documents, '[]'::jsonb)) AS req(category)
         WHERE NOT EXISTS (SELECT 1 FROM case_documents d
                            WHERE d.tenant_id = p_tenant_id AND d.case_id = p_case_id
                              AND d.doc_category = req.category AND NOT d.is_superseded)
         ORDER BY 1
    LOOP
        v_missing := array_append(v_missing, 'DOCUMENT_MISSING:' || r.category);
    END LOOP;

    -- 4. Each required signer must have signed the CURRENT version (matching hash).
    FOR r IN
        SELECT cp.participant_id, req.category
          FROM case_participants cp
          CROSS JOIN LATERAL jsonb_array_elements_text(
                COALESCE(v_wv.approval_policy -> 'signature_document_categories', '[]'::jsonb)) AS req(category)
         WHERE cp.tenant_id = p_tenant_id AND cp.case_id = p_case_id AND cp.is_required_signer
           AND NOT EXISTS (
               SELECT 1
                 FROM case_signatures s
                 JOIN case_documents d
                   ON d.tenant_id = s.tenant_id AND d.case_id = s.case_id AND d.document_id = s.document_id
                WHERE s.tenant_id = p_tenant_id AND s.case_id = p_case_id
                  AND s.participant_id = cp.participant_id
                  AND d.doc_category = req.category
                  AND NOT d.is_superseded
                  AND s.document_sha256 = d.sha256_hash)
         ORDER BY 1, 2
    LOOP
        v_missing := array_append(v_missing, 'SIGNATURE_MISSING:' || r.participant_id || ':' || r.category);
    END LOOP;

    -- 5. Required form fields, ignoring answers invalidated by a workflow migration.
    FOR r IN
        SELECT f.field_ref
          FROM jsonb_array_elements_text(COALESCE(v_wv.form_schema -> 'required_fields', '[]'::jsonb)) AS f(field_ref)
         WHERE NOT EXISTS (SELECT 1 FROM onboarding_responses o
                            WHERE o.tenant_id = p_tenant_id AND o.case_id = p_case_id
                              AND o.step_key || '.' || o.field_key = f.field_ref
                              AND NOT o.is_invalidated_by_migration)
         ORDER BY 1
    LOOP
        v_missing := array_append(v_missing, 'FIELD_MISSING:' || r.field_ref);
    END LOOP;

    RETURN v_missing;
END $$;

-- Override eligibility is derived from the referenced check, never from the caller's category label.
CREATE FUNCTION assert_override_eligible(p_tenant_id VARCHAR, p_check_id VARCHAR) RETURNS VOID
LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_status VARCHAR;
    v_type VARCHAR;
    v_allowed BOOLEAN;
BEGIN
    SELECT vc.status, vc.check_type, t.override_allowed
      INTO v_status, v_type, v_allowed
      FROM verification_checks vc
      JOIN verification_check_types t ON t.check_type = vc.check_type
     WHERE vc.tenant_id = p_tenant_id AND vc.check_id = p_check_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CHECK_NOT_FOUND: %', p_check_id;
    END IF;
    IF NOT v_allowed THEN
        RAISE EXCEPTION 'OVERRIDE_NOT_PERMITTED: check type % cannot be overridden', v_type;
    END IF;
    IF v_status <> 'NeedsReview' THEN
        RAISE EXCEPTION 'OVERRIDE_NOT_PERMITTED: check % has status %, only NeedsReview may be overridden', p_check_id, v_status;
    END IF;
END $$;

-- ----------------------------------------------------------------------------
-- 6. PER-CASE AUDIT HASH CHAIN
--    Callers must hold the case row lock (all commands do), which serialises
--    appends per case. The UNIQUE previous hash constraint rejects forks.
--    Limitation: a database superuser can rewrite a whole chain consistently;
--    external anchoring of chain heads (e.g. WORM storage) is not yet implemented.
-- ----------------------------------------------------------------------------

CREATE FUNCTION audit_record_hash(
    p_prev VARCHAR, p_tenant VARCHAR, p_case VARCHAR, p_from VARCHAR, p_to VARCHAR,
    p_action VARCHAR, p_actor VARCHAR, p_payload JSONB, p_ts TIMESTAMPTZ
) RETURNS VARCHAR
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$
SELECT encode(sha256(convert_to(jsonb_build_array(
    p_prev, p_tenant, p_case, p_from, p_to, p_action, p_actor, p_payload,
    to_char(p_ts AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')
)::text, 'UTF8')), 'hex')
$$;

CREATE FUNCTION append_case_audit(
    p_tenant VARCHAR, p_case VARCHAR, p_from VARCHAR, p_to VARCHAR,
    p_action VARCHAR, p_actor VARCHAR, p_payload JSONB
) RETURNS VARCHAR
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_prev VARCHAR;
    v_ts TIMESTAMPTZ := clock_timestamp();
    v_hash VARCHAR;
BEGIN
    SELECT current_record_hash INTO v_prev
      FROM case_transition_audits
     WHERE tenant_id = p_tenant AND case_id = p_case
     ORDER BY audit_index DESC
     LIMIT 1;
    v_prev := COALESCE(v_prev, repeat('0', 64));
    v_hash := audit_record_hash(v_prev, p_tenant, p_case, p_from, p_to, p_action, p_actor, p_payload, v_ts);
    INSERT INTO case_transition_audits (
        tenant_id, case_id, from_state, to_state, trigger_action, actor_id,
        event_payload, previous_record_hash, current_record_hash, created_at
    ) VALUES (
        p_tenant, p_case, p_from, p_to, p_action, p_actor,
        p_payload, v_prev, v_hash, v_ts
    );
    RETURN v_hash;
END $$;

CREATE FUNCTION verify_case_audit_chain(p_case_id VARCHAR) RETURNS BOOLEAN
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    r RECORD;
    v_prev VARCHAR := repeat('0', 64);
BEGIN
    IF app_ctx_tenant() IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE = '42501';
    END IF;
    FOR r IN
        SELECT * FROM case_transition_audits
         WHERE tenant_id = app_ctx_tenant() AND case_id = p_case_id
         ORDER BY audit_index
    LOOP
        IF r.previous_record_hash <> v_prev THEN
            RETURN FALSE;
        END IF;
        IF r.current_record_hash <> audit_record_hash(
               r.previous_record_hash, r.tenant_id, r.case_id, r.from_state, r.to_state,
               r.trigger_action, r.actor_id, r.event_payload, r.created_at) THEN
            RETURN FALSE;
        END IF;
        v_prev := r.current_record_hash;
    END LOOP;
    RETURN TRUE;
END $$;

-- ----------------------------------------------------------------------------
-- 7. TRIGGERS
-- ----------------------------------------------------------------------------

-- Evidence may change only while the case is editable. FOR SHARE on the case
-- row serialises evidence writes against commands holding FOR UPDATE.
CREATE FUNCTION trg_guard_case_evidence() RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR;
    v_case VARCHAR;
    v_state VARCHAR;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_tenant := OLD.tenant_id;
        v_case := OLD.case_id;
    ELSE
        v_tenant := NEW.tenant_id;
        v_case := NEW.case_id;
        IF TG_OP = 'UPDATE' AND (NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
                                 OR NEW.case_id IS DISTINCT FROM OLD.case_id) THEN
            RAISE EXCEPTION 'EVIDENCE_CASE_IMMUTABLE';
        END IF;
    END IF;

    SELECT case_state INTO v_state FROM onboarding_cases
     WHERE tenant_id = v_tenant AND case_id = v_case
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', v_case;
    END IF;
    IF v_state NOT IN ('Draft', 'InProgress', 'ChangesRequested') THEN
        RAISE EXCEPTION 'CASE_NOT_EDITABLE: case % is in state %', v_case, v_state;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER guard_evidence BEFORE INSERT OR UPDATE OR DELETE ON case_participants
    FOR EACH ROW EXECUTE FUNCTION trg_guard_case_evidence();
CREATE TRIGGER guard_evidence BEFORE INSERT OR UPDATE OR DELETE ON onboarding_responses
    FOR EACH ROW EXECUTE FUNCTION trg_guard_case_evidence();
CREATE TRIGGER guard_evidence BEFORE INSERT OR UPDATE OR DELETE ON case_documents
    FOR EACH ROW EXECUTE FUNCTION trg_guard_case_evidence();
CREATE TRIGGER guard_evidence BEFORE INSERT OR UPDATE OR DELETE ON case_signatures
    FOR EACH ROW EXECUTE FUNCTION trg_guard_case_evidence();
CREATE TRIGGER guard_evidence BEFORE INSERT OR UPDATE OR DELETE ON verification_checks
    FOR EACH ROW EXECUTE FUNCTION trg_guard_case_evidence();

-- Defence in depth: applies to every write path, not only the commands.
CREATE FUNCTION trg_override_eligibility() RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.override_status = 'Approved' THEN
        PERFORM assert_override_eligible(NEW.tenant_id, NEW.check_id);
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER override_eligibility BEFORE INSERT OR UPDATE ON compliance_overrides
    FOR EACH ROW EXECUTE FUNCTION trg_override_eligibility();

-- ----------------------------------------------------------------------------
-- 8. GUARDED COMMANDS (SECURITY DEFINER, owned by brades_command_owner)
--    Each command is one statement: any RAISE rolls back every change it made.
-- ----------------------------------------------------------------------------

CREATE FUNCTION cmd_submit_case(p_case_id VARCHAR, p_expected_revision INT) RETURNS JSONB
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

CREATE FUNCTION cmd_begin_review(p_case_id VARCHAR, p_expected_revision INT) RETURNS JSONB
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

CREATE FUNCTION cmd_request_override(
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

CREATE FUNCTION cmd_decide_override(p_override_id VARCHAR, p_decision VARCHAR, p_notes TEXT) RETURNS JSONB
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

CREATE FUNCTION cmd_approve_case(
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

-- ----------------------------------------------------------------------------
-- 9. ROW LEVEL SECURITY: ENABLE + FORCE + policy on every tenant-owned table
-- ----------------------------------------------------------------------------

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'tenants', 'staff_memberships', 'tenant_person_profiles', 'client_parties',
        'party_participants', 'service_engagements', 'portal_access_grants',
        'workflow_definitions', 'workflow_versions', 'onboarding_cases', 'case_participants',
        'case_invitations', 'onboarding_responses', 'case_documents', 'case_signatures',
        'verification_checks', 'verification_attempts', 'inbound_webhook_events',
        'compliance_overrides', 'case_approvals', 'case_transition_audits', 'tenant_audit_events'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I FOR ALL TO brades_app_user, brades_command_owner '
            'USING (tenant_id = NULLIF(current_setting(''app.current_tenant_id'', true), '''')) '
            'WITH CHECK (tenant_id = NULLIF(current_setting(''app.current_tenant_id'', true), ''''))',
            tbl);
    END LOOP;
END $$;

-- ----------------------------------------------------------------------------
-- 10. OWNERSHIP (before grants)
-- ----------------------------------------------------------------------------

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT n.nspname, c.relname
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname IN ('public', 'auth') AND c.relkind = 'r'
    LOOP
        EXECUTE format('ALTER TABLE %I.%I OWNER TO brades_schema_owner', r.nspname, r.relname);
    END LOOP;

    FOR r IN
        SELECT p.oid::regprocedure AS sig
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'public'
    LOOP
        EXECUTE format('ALTER FUNCTION %s OWNER TO brades_command_owner', r.sig);
    END LOOP;
END $$;

ALTER SCHEMA auth OWNER TO brades_schema_owner;

-- ----------------------------------------------------------------------------
-- 11. EXPLICIT GRANTS (no blanket grants)
-- ----------------------------------------------------------------------------

GRANT USAGE ON SCHEMA public TO brades_app_user, brades_command_owner;

-- Command owner: reads what it validates; writes only what commands change.
GRANT SELECT ON ALL TABLES IN SCHEMA public TO brades_command_owner;
GRANT UPDATE ON onboarding_cases, service_engagements, compliance_overrides TO brades_command_owner;
GRANT INSERT ON case_approvals, case_transition_audits, compliance_overrides TO brades_command_owner;
GRANT USAGE ON SEQUENCE case_transition_audits_audit_index_seq TO brades_command_owner;

-- Application: governance tables are read-only; state changes go through commands.
GRANT SELECT ON tenants, staff_memberships, verification_check_types, service_engagements,
                onboarding_cases, compliance_overrides, case_approvals, case_transition_audits,
                workflow_definitions, workflow_versions, verification_checks
       TO brades_app_user;

GRANT INSERT ON workflow_definitions, workflow_versions TO brades_app_user;   -- publish only; no UPDATE/DELETE

GRANT SELECT, INSERT, UPDATE ON tenant_person_profiles, client_parties, case_invitations TO brades_app_user;

GRANT SELECT, INSERT ON party_participants, portal_access_grants, inbound_webhook_events,
                       tenant_audit_events, verification_attempts
       TO brades_app_user;
GRANT UPDATE (ownership_percentage, has_signing_authority) ON party_participants TO brades_app_user;
GRANT UPDATE (is_revoked, revoked_at, scope_permissions) ON portal_access_grants TO brades_app_user;
GRANT UPDATE (processed_at) ON inbound_webhook_events TO brades_app_user;
GRANT UPDATE (status, raw_response, completed_at) ON verification_attempts TO brades_app_user;

GRANT INSERT (tenant_id, engagement_id, party_id, industry_module, engagement_name,
              assigned_adviser_id, assigned_paraplanner_id) ON service_engagements TO brades_app_user;
GRANT UPDATE (engagement_name, assigned_adviser_id, assigned_paraplanner_id) ON service_engagements TO brades_app_user;

GRANT INSERT (tenant_id, case_id, party_id, engagement_id, workflow_id, workflow_version,
              is_assisted, assigned_operator_id) ON onboarding_cases TO brades_app_user;
GRANT UPDATE (assigned_operator_id) ON onboarding_cases TO brades_app_user;

-- Evidence: writable only while the case is editable (trigger-enforced).
GRANT SELECT, INSERT, UPDATE, DELETE ON case_participants, onboarding_responses TO brades_app_user;
GRANT SELECT, INSERT ON case_documents, case_signatures TO brades_app_user;
GRANT UPDATE (is_superseded, deficiency_reason) ON case_documents TO brades_app_user;
-- Check STATUS is not writable by the application (default NotStarted).
GRANT INSERT (tenant_id, check_id, case_id, participant_id, check_type, provider_name, provider_reference_id)
      ON verification_checks TO brades_app_user;

GRANT USAGE ON SEQUENCE tenant_audit_events_event_index_seq TO brades_app_user;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
    cmd_submit_case(VARCHAR, INT),
    cmd_begin_review(VARCHAR, INT),
    cmd_request_override(VARCHAR, VARCHAR, TEXT, VARCHAR),
    cmd_decide_override(VARCHAR, VARCHAR, TEXT),
    cmd_approve_case(VARCHAR, INT, VARCHAR, TEXT),
    verify_case_audit_chain(VARCHAR)
TO brades_app_user;
