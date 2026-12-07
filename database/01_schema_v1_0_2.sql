-- ============================================================================
-- Brades.AI Multi-Tenant Core Schema Migration v1.0.3
-- Comprehensive PostgreSQL 16+ DDL with auth isolation, case participants,
-- atomic snapshot approvals, and strict RLS enforcement
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ----------------------------------------------------------------------------
-- 1. ISOLATED AUTH SCHEMA (SEPARATED FROM APP APPLICATION USER)
-- ----------------------------------------------------------------------------

CREATE SCHEMA IF NOT EXISTS auth;

-- Credentials and authentication state: RESTRICTED TO AUTH SERVICE ONLY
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
-- 2. TENANTS & TENANT-SCOPED ENTITIES
-- ----------------------------------------------------------------------------

CREATE TABLE tenants (
    tenant_id VARCHAR(36) PRIMARY KEY,
    legal_name VARCHAR(255) NOT NULL,
    trade_name VARCHAR(255) NOT NULL,
    jurisdiction_code VARCHAR(3) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
    branding_config JSONB NOT NULL DEFAULT '{}',
    business_hours_config JSONB NOT NULL DEFAULT '{"tz":"Europe/London","work_days":[1,2,3,4,5],"start":"09:00","end":"17:00"}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
    middle_names VARCHAR(128),
    last_name VARCHAR(128) NOT NULL,
    date_of_birth DATE,
    contact_email VARCHAR(255),
    contact_phone VARCHAR(32),
    postal_address JSONB,
    tax_identifiers JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, person_id)
);

CREATE TABLE client_parties (
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(tenant_id) ON DELETE RESTRICT,
    party_id VARCHAR(36) NOT NULL,
    party_type VARCHAR(32) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    registration_number VARCHAR(64),
    jurisdiction_code VARCHAR(3),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, party_id)
);

CREATE TABLE party_participants (
    tenant_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    party_id VARCHAR(36) NOT NULL,
    person_id VARCHAR(36),
    corporate_party_id VARCHAR(36),
    role_type VARCHAR(32) NOT NULL,
    ownership_percentage NUMERIC(5,2),
    has_signing_authority BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, participant_id),
    FOREIGN KEY (tenant_id, party_id) REFERENCES client_parties(tenant_id, party_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, person_id) REFERENCES tenant_person_profiles(tenant_id, person_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, corporate_party_id) REFERENCES client_parties(tenant_id, party_id) ON DELETE RESTRICT,
    CHECK ((person_id IS NOT NULL AND corporate_party_id IS NULL) OR (person_id IS NULL AND corporate_party_id IS NOT NULL)),
    UNIQUE (tenant_id, party_id, participant_id)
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
    FOREIGN KEY (tenant_id, party_id) REFERENCES client_parties(tenant_id, party_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, assigned_adviser_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, assigned_paraplanner_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    UNIQUE (tenant_id, party_id, engagement_id)
);

CREATE TABLE portal_access_grants (
    tenant_id VARCHAR(36) NOT NULL,
    grant_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES auth.user_accounts(user_id) ON DELETE RESTRICT,
    party_id VARCHAR(36) NOT NULL,
    engagement_id VARCHAR(36) NOT NULL,
    granted_capacity VARCHAR(32) NOT NULL,
    scope_permissions TEXT[] NOT NULL,
    is_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, grant_id),
    FOREIGN KEY (tenant_id, party_id, engagement_id) REFERENCES service_engagements(tenant_id, party_id, engagement_id) ON DELETE CASCADE
);

-- ----------------------------------------------------------------------------
-- 3. WORKFLOW DEFINITIONS & VERSION PINNING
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
    effective_from TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    effective_to TIMESTAMPTZ,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (tenant_id, workflow_id, version_number),
    FOREIGN KEY (tenant_id, workflow_id) REFERENCES workflow_definitions(tenant_id, workflow_id) ON DELETE CASCADE
);

-- ----------------------------------------------------------------------------
-- 4. ONBOARDING CASES & CASE PARTICIPANTS
-- ----------------------------------------------------------------------------

CREATE TABLE onboarding_cases (
    tenant_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    engagement_id VARCHAR(36) NOT NULL,
    workflow_id VARCHAR(64) NOT NULL,
    workflow_version INT NOT NULL,
    case_state VARCHAR(32) NOT NULL DEFAULT 'Draft',
    case_revision INT NOT NULL DEFAULT 1,
    snapshot_hash VARCHAR(64) NOT NULL DEFAULT '',
    is_assisted BOOLEAN NOT NULL DEFAULT FALSE,
    assigned_operator_id VARCHAR(36),
    sla_target_business_seconds INT NOT NULL DEFAULT 57600,
    sla_accumulated_business_seconds INT NOT NULL DEFAULT 0,
    sla_timer_paused BOOLEAN NOT NULL DEFAULT FALSE,
    submitted_at TIMESTAMPTZ,
    under_review_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, case_id),
    FOREIGN KEY (tenant_id, engagement_id) REFERENCES service_engagements(tenant_id, engagement_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, workflow_id, workflow_version) REFERENCES workflow_versions(tenant_id, workflow_id, version_number) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, assigned_operator_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_case_state CHECK (case_state IN ('Draft', 'InProgress', 'Submitted', 'ChangesRequested', 'UnderReview', 'Approved', 'Rejected', 'Withdrawn', 'Closed'))
);

-- Explicit Case Participants: Links onboarding case to verified participants of the party
CREATE TABLE case_participants (
    tenant_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    is_required_signer BOOLEAN NOT NULL DEFAULT FALSE,
    is_required_kyc BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, case_id, participant_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, participant_id) REFERENCES party_participants(tenant_id, participant_id) ON DELETE RESTRICT
);

CREATE TABLE case_invitations (
    tenant_id VARCHAR(36) NOT NULL,
    invitation_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    recipient_email VARCHAR(255) NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'Issued',
    expires_at TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, invitation_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE CASCADE,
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
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE CASCADE,
    UNIQUE (tenant_id, case_id, step_key, field_key)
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
    document_version INT NOT NULL DEFAULT 1,
    deficiency_reason TEXT,
    is_superseded BOOLEAN NOT NULL DEFAULT FALSE,
    uploaded_by_user_id VARCHAR(36) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, document_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, predecessor_document_id) REFERENCES case_documents(tenant_id, document_id) ON DELETE RESTRICT,
    UNIQUE (tenant_id, case_id, document_id)
);

CREATE TABLE case_signatures (
    tenant_id VARCHAR(36) NOT NULL,
    signature_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    document_sha256 VARCHAR(64) NOT NULL,
    signer_user_id VARCHAR(36) NOT NULL REFERENCES auth.user_accounts(user_id) ON DELETE RESTRICT,
    signer_capacity VARCHAR(64) NOT NULL,
    signature_type VARCHAR(32) NOT NULL,
    signature_evidence JSONB NOT NULL,
    signed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, signature_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, document_id) REFERENCES case_documents(tenant_id, document_id) ON DELETE RESTRICT
);

-- Verification checks tied strictly to validated case participants
CREATE TABLE verification_checks (
    tenant_id VARCHAR(36) NOT NULL,
    check_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    participant_id VARCHAR(36) NOT NULL,
    check_type VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'NotStarted',
    provider_name VARCHAR(64),
    provider_reference_id VARCHAR(128),
    current_attempt_number INT NOT NULL DEFAULT 0,
    result_payload JSONB DEFAULT '{}',
    is_overridden BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, check_id),
    -- STRICT PARTICIPANT CONSTRAINED REFERENCE:
    FOREIGN KEY (tenant_id, case_id, participant_id) REFERENCES case_participants(tenant_id, case_id, participant_id) ON DELETE CASCADE,
    UNIQUE (tenant_id, case_id, participant_id, check_type),
    UNIQUE (tenant_id, check_id, case_id),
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
    raw_response JSONB DEFAULT '{}',
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, attempt_id),
    FOREIGN KEY (tenant_id, check_id) REFERENCES verification_checks(tenant_id, check_id) ON DELETE CASCADE,
    UNIQUE (tenant_id, check_id, attempt_number),
    UNIQUE (tenant_id, provider_name, outbound_idempotency_key)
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
    override_category VARCHAR(64) NOT NULL,
    alternative_evidence_document_id VARCHAR(36),
    justification_rationale TEXT NOT NULL,
    requester_membership_id VARCHAR(36) NOT NULL,
    approver_membership_id VARCHAR(36),
    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at TIMESTAMPTZ,
    decision_notes TEXT,
    PRIMARY KEY (tenant_id, override_id),
    FOREIGN KEY (tenant_id, check_id, case_id) REFERENCES verification_checks(tenant_id, check_id, case_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, case_id, alternative_evidence_document_id) REFERENCES case_documents(tenant_id, case_id, document_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, requester_membership_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, approver_membership_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_override_status CHECK (override_status IN ('PendingApproval', 'Approved', 'Rejected', 'Revoked')),
    -- Strictly enforce approver and decision timestamp for approved/rejected overrides
    CONSTRAINT chk_override_approval_integrity CHECK (
        (override_status = 'PendingApproval' AND approver_membership_id IS NULL AND decided_at IS NULL) OR
        (override_status IN ('Approved', 'Rejected') AND approver_membership_id IS NOT NULL AND decided_at IS NOT NULL AND approver_membership_id <> requester_membership_id) OR
        (override_status = 'Revoked' AND decided_at IS NOT NULL)
    ),
    -- Sanctions matches are legally prohibited from compliance override
    CONSTRAINT chk_sanctions_never_overridden CHECK (
        override_category <> 'SANCTIONS_MATCH'
    )
);

CREATE TABLE case_approvals (
    tenant_id VARCHAR(36) NOT NULL,
    approval_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    case_revision INT NOT NULL,
    snapshot_hash VARCHAR(64) NOT NULL,
    workflow_version INT NOT NULL,
    signoff_type VARCHAR(64) NOT NULL,
    decision VARCHAR(32) NOT NULL,
    signoff_membership_id VARCHAR(36) NOT NULL,
    formal_notes TEXT,
    signed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, approval_id),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, signoff_membership_id) REFERENCES staff_memberships(tenant_id, membership_id) ON DELETE RESTRICT,
    CONSTRAINT chk_approval_decision CHECK (decision IN ('APPROVED', 'REJECTED'))
);

CREATE TABLE case_transition_audits (
    tenant_id VARCHAR(36) NOT NULL,
    audit_index BIGSERIAL,
    case_id VARCHAR(36) NOT NULL,
    from_state VARCHAR(32) NOT NULL,
    to_state VARCHAR(32) NOT NULL,
    trigger_action VARCHAR(64) NOT NULL,
    actor_id VARCHAR(36) NOT NULL,
    is_impersonated BOOLEAN NOT NULL DEFAULT FALSE,
    real_operator_id VARCHAR(36),
    event_payload JSONB NOT NULL DEFAULT '{}',
    previous_record_hash VARCHAR(64) NOT NULL,
    current_record_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, audit_index),
    FOREIGN KEY (tenant_id, case_id) REFERENCES onboarding_cases(tenant_id, case_id) ON DELETE RESTRICT
);

CREATE TABLE tenant_audit_events (
    tenant_id VARCHAR(36) NOT NULL,
    event_index BIGSERIAL,
    event_type VARCHAR(64) NOT NULL,
    actor_id VARCHAR(36) NOT NULL,
    target_resource VARCHAR(128) NOT NULL,
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, event_index)
);

-- ----------------------------------------------------------------------------
-- 5. ATOMIC SNAPSHOT APPROVAL COMMAND (CONCURRENCY-SAFE PL/PGSQL)
-- ----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION approve_onboarding_case(
    p_tenant_id VARCHAR(36),
    p_case_id VARCHAR(36),
    p_expected_revision INT,
    p_expected_snapshot_hash VARCHAR(64),
    p_approver_membership_id VARCHAR(36),
    p_formal_notes TEXT
) RETURNS JSONB AS $$
DECLARE
    v_approver_roles TEXT[];
    v_case_state VARCHAR(32);
    v_current_revision INT;
    v_current_hash VARCHAR(64);
    v_engagement_id VARCHAR(36);
    v_unpassed_checks_count INT;
    v_workflow_version INT;
    v_approval_id VARCHAR(36);
BEGIN
    -- 1. Validate approver authority
    SELECT roles INTO v_approver_roles
    FROM staff_memberships
    WHERE tenant_id = p_tenant_id AND membership_id = p_approver_membership_id AND is_active = TRUE;

    IF v_approver_roles IS NULL THEN
        RAISE EXCEPTION 'APPROVER_NOT_FOUND: Membership % does not exist or is inactive', p_approver_membership_id;
    END IF;

    IF NOT ('ComplianceOfficer' = ANY(v_approver_roles) OR 'TenantAdmin' = ANY(v_approver_roles)) THEN
        RAISE EXCEPTION 'UNAUTHORIZED: Membership % lacks ComplianceOfficer or TenantAdmin role', p_approver_membership_id;
    END IF;

    -- 2. Fetch case details with lock
    SELECT case_state, case_revision, snapshot_hash, engagement_id, workflow_version
    INTO v_case_state, v_current_revision, v_current_hash, v_engagement_id, v_workflow_version
    FROM onboarding_cases
    WHERE tenant_id = p_tenant_id AND case_id = p_case_id
    FOR UPDATE;

    IF v_case_state IS NULL THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: Case % does not exist in tenant %', p_case_id, p_tenant_id;
    END IF;

    IF v_case_state <> 'UnderReview' THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: Case % must be UnderReview to approve (current: %)', p_case_id, v_case_state;
    END IF;

    -- 3. Optimistic locking / snapshot check
    IF v_current_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: Expected revision % but current is %', p_expected_revision, v_current_revision;
    END IF;

    IF v_current_hash <> p_expected_snapshot_hash THEN
        RAISE EXCEPTION 'SNAPSHOT_MISMATCH: Expected snapshot hash % does not match current %', p_expected_snapshot_hash, v_current_hash;
    END IF;

    -- 4. Verify all verification checks for this case are passed or have an approved override
    SELECT COUNT(*) INTO v_unpassed_checks_count
    FROM verification_checks c
    WHERE c.tenant_id = p_tenant_id 
      AND c.case_id = p_case_id
      AND c.status <> 'Passed'
      AND NOT EXISTS (
          SELECT 1 FROM compliance_overrides o 
          WHERE o.tenant_id = p_tenant_id AND o.check_id = c.check_id AND o.override_status = 'Approved'
      );

    IF v_unpassed_checks_count > 0 THEN
        RAISE EXCEPTION 'UNRESOLVED_CHECKS: Case % has % verification checks that are not Passed or Overridden', p_case_id, v_unpassed_checks_count;
    END IF;

    -- 5. Atomically update case
    UPDATE onboarding_cases
    SET case_state = 'Approved',
        case_revision = case_revision + 1,
        decided_at = NOW(),
        updated_at = NOW()
    WHERE tenant_id = p_tenant_id AND case_id = p_case_id;

    -- 6. Insert approval record
    v_approval_id := 'appr_' || substr(md5(random()::text || clock_timestamp()::text), 1, 16);
    INSERT INTO case_approvals (
        tenant_id, approval_id, case_id, case_revision, snapshot_hash,
        workflow_version, signoff_type, decision, signoff_membership_id, formal_notes, signed_at
    ) VALUES (
        p_tenant_id, v_approval_id, p_case_id, p_expected_revision, p_expected_snapshot_hash,
        v_workflow_version, 'COMPLIANCE_FINAL_SIGNOFF', 'APPROVED', p_approver_membership_id, p_formal_notes, NOW()
    );

    -- 7. Activate the engagement atomically
    UPDATE service_engagements
    SET status = 'ACTIVE',
        activated_at = NOW()
    WHERE tenant_id = p_tenant_id AND engagement_id = v_engagement_id;

    -- 8. Record audit transition
    INSERT INTO case_transition_audits (
        tenant_id, case_id, from_state, to_state, trigger_action, actor_id,
        previous_record_hash, current_record_hash, event_payload
    ) VALUES (
        p_tenant_id, p_case_id, 'UnderReview', 'Approved', 'COMPLIANCE_APPROVE', p_approver_membership_id,
        p_expected_snapshot_hash, 'approved_hash_' || v_approval_id,
        jsonb_build_object('approval_id', v_approval_id, 'revision', p_expected_revision, 'engagement_id', v_engagement_id)
    );

    RETURN jsonb_build_object(
        'status', 'SUCCESS',
        'case_id', p_case_id,
        'approval_id', v_approval_id,
        'new_revision', v_current_revision + 1,
        'engagement_id', v_engagement_id
    );
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- ----------------------------------------------------------------------------
-- 6. ROW LEVEL SECURITY (ENABLE + FORCE ON EVERY TENANT TABLE)
-- ----------------------------------------------------------------------------

DO $$
DECLARE
    tbl text;
    tenant_tables text[] := ARRAY[
        'tenants',
        'staff_memberships',
        'tenant_person_profiles',
        'client_parties',
        'party_participants',
        'service_engagements',
        'portal_access_grants',
        'workflow_definitions',
        'workflow_versions',
        'onboarding_cases',
        'case_participants',
        'case_invitations',
        'onboarding_responses',
        'case_documents',
        'case_signatures',
        'verification_checks',
        'verification_attempts',
        'inbound_webhook_events',
        'compliance_overrides',
        'case_approvals',
        'case_transition_audits',
        'tenant_audit_events'
    ];
BEGIN
    FOREACH tbl IN ARRAY tenant_tables LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY;', tbl);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY;', tbl);
        EXECUTE format(
            'CREATE POLICY tenant_isolation_policy ON %I ' ||
            'FOR ALL TO brades_app_user ' ||
            'USING (tenant_id = NULLIF(current_setting(''app.current_tenant_id'', true), '''')) ' ||
            'WITH CHECK (tenant_id = NULLIF(current_setting(''app.current_tenant_id'', true), ''''));',
            tbl
        );
    END LOOP;
END $$;

-- ----------------------------------------------------------------------------
-- 7. EXPLICIT, LEAST-PRIVILEGE PERMISSION GRANTS
-- ----------------------------------------------------------------------------

-- REVOKE blanket permissions
REVOKE ALL ON SCHEMA public FROM brades_app_user;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM brades_app_user;
REVOKE ALL ON SCHEMA auth FROM brades_app_user;
REVOKE ALL ON ALL TABLES IN SCHEMA auth FROM brades_app_user;

-- Grant usage on schemas
GRANT USAGE ON SCHEMA public TO brades_app_user;

-- Grant permissions ONLY on tenant-scoped tables
DO $$
DECLARE
    tbl text;
    tenant_tables text[] := ARRAY[
        'tenants',
        'staff_memberships',
        'tenant_person_profiles',
        'client_parties',
        'party_participants',
        'service_engagements',
        'portal_access_grants',
        'workflow_definitions',
        'workflow_versions',
        'onboarding_cases',
        'case_participants',
        'case_invitations',
        'onboarding_responses',
        'case_documents',
        'case_signatures',
        'verification_checks',
        'verification_attempts',
        'inbound_webhook_events',
        'compliance_overrides',
        'case_approvals',
        'case_transition_audits',
        'tenant_audit_events'
    ];
BEGIN
    FOREACH tbl IN ARRAY tenant_tables LOOP
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I TO brades_app_user;', tbl);
    END LOOP;
END $$;

-- Strictly REVOKE UPDATE and DELETE on audit logs
REVOKE UPDATE, DELETE ON case_transition_audits FROM brades_app_user;
REVOKE UPDATE, DELETE ON tenant_audit_events FROM brades_app_user;

-- Grant execution on approved functions
GRANT EXECUTE ON FUNCTION approve_onboarding_case(VARCHAR, VARCHAR, INT, VARCHAR, VARCHAR, TEXT) TO brades_app_user;

-- Sequences usage
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO brades_app_user;
