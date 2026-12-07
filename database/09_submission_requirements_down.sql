CREATE OR REPLACE FUNCTION case_missing_requirements(p_tenant_id VARCHAR, p_case_id VARCHAR, p_stage VARCHAR) RETURNS TEXT[]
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
-- Enforce case assignment and portal scope inside every guarded command.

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

    v_actor := public.app_authorize_case_access(p_case_id, 'SUBMIT') ->> 'actor_id';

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

DROP FUNCTION public.app_submission_requirements(VARCHAR);
DROP FUNCTION public.cmd_acknowledge_case_document(VARCHAR,VARCHAR,VARCHAR,INT,TEXT,BOOLEAN);
DROP FUNCTION public.cmd_add_case_participant(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,VARCHAR);
DROP FUNCTION public.case_requirements_base(VARCHAR,VARCHAR,VARCHAR);
DROP FUNCTION public.intake_field_issue(JSONB,JSONB);
DROP FUNCTION public.workflow_required_values(JSONB,TEXT);
DROP INDEX public.uq_local_case_acknowledgement;
GRANT INSERT ON public.case_signatures TO brades_app_user;
REVOKE INSERT ON public.case_signatures,public.case_participants,public.party_participants,public.tenant_person_profiles FROM brades_command_owner;
