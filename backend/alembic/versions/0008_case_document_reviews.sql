-- Immutable per-version adviser decisions; clients read through case authorization.
CREATE TABLE auth.case_document_reviews (
    tenant_id VARCHAR(36) NOT NULL,
    review_id VARCHAR(36) NOT NULL,
    case_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    document_sha256 VARCHAR(64) NOT NULL,
    reviewer_membership_id VARCHAR(36) NOT NULL,
    reviewer_user_id VARCHAR(36) NOT NULL,
    decision VARCHAR(32) NOT NULL CHECK (decision IN ('Accepted','ChangesRequested')),
    reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 2000),
    case_revision INT NOT NULL,
    reviewed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, review_id),
    UNIQUE (tenant_id, document_id),
    FOREIGN KEY (tenant_id, case_id, document_id)
        REFERENCES public.case_documents(tenant_id, case_id, document_id),
    FOREIGN KEY (tenant_id, reviewer_membership_id)
        REFERENCES public.staff_memberships(tenant_id, membership_id),
    CHECK (decision <> 'ChangesRequested' OR length(regexp_replace(reason, '[[:space:]]', '', 'g')) > 0)
);
ALTER TABLE auth.case_document_reviews OWNER TO brades_schema_owner;
ALTER TABLE auth.case_document_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.case_document_reviews FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth.case_document_reviews
    FOR ALL TO brades_command_owner
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
REVOKE ALL ON auth.case_document_reviews FROM PUBLIC, brades_app_user, brades_auth_user;
GRANT SELECT, INSERT ON auth.case_document_reviews TO brades_command_owner;

CREATE FUNCTION public.app_can_review_case_documents(p_case_id VARCHAR)
RETURNS BOOLEAN LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE v_auth JSONB;
BEGIN
    v_auth := app_authorize_case_access(p_case_id, 'EDIT_INTAKE');
    IF v_auth ->> 'actor_type' IS DISTINCT FROM 'STAFF' THEN
        RETURN FALSE;
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM onboarding_cases c JOIN service_engagements e
          ON e.tenant_id=c.tenant_id AND e.engagement_id=c.engagement_id
        WHERE c.tenant_id=app_ctx_tenant() AND c.case_id=p_case_id
          AND e.assigned_adviser_id = v_auth ->> 'membership_id'
    );
EXCEPTION WHEN insufficient_privilege OR no_data_found THEN
    RETURN FALSE;
END $$;
ALTER FUNCTION public.app_can_review_case_documents(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_can_review_case_documents(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_can_review_case_documents(VARCHAR) TO brades_app_user;

CREATE FUNCTION public.cmd_review_case_document(
    p_case_id VARCHAR, p_document_id VARCHAR, p_revision INT, p_decision VARCHAR, p_reason TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_case onboarding_cases;
    v_doc case_documents;
    v_auth JSONB;
    v_reason TEXT := regexp_replace(COALESCE(p_reason, ''), '^[[:space:]]+|[[:space:]]+$', '', 'g');
    v_id VARCHAR := 'rev_' || replace(gen_random_uuid()::text, '-', '');
BEGIN
    IF app_ctx_tenant() IS NULL OR app_ctx_user() IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: tenant and user are required' USING ERRCODE='42501';
    END IF;
    v_case := app_lock_case(p_case_id);
    IF NOT app_can_review_case_documents(p_case_id) THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: only the assigned adviser may review case documents' USING ERRCODE='42501';
    END IF;
    v_auth := app_authorize_case_access(p_case_id, 'EDIT_INTAKE');
    IF p_revision IS NULL OR p_revision <> v_case.case_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: reload before recording a decision';
    END IF;
    IF v_case.case_state NOT IN ('Draft', 'InProgress', 'ChangesRequested') THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: document decisions are locked after submission';
    END IF;
    IF p_decision IS NULL OR p_decision NOT IN ('Accepted','ChangesRequested')
        OR length(v_reason)>2000 OR (p_decision='ChangesRequested' AND length(v_reason)=0) THEN
        RAISE EXCEPTION 'INVALID_INPUT: select a valid decision and provide a correction reason (maximum 2000 characters)';
    END IF;
    SELECT * INTO v_doc FROM case_documents
     WHERE tenant_id=v_case.tenant_id AND case_id=p_case_id AND document_id=p_document_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'DOCUMENT_NOT_FOUND' USING ERRCODE='P0002';
    END IF;
    IF v_doc.is_superseded THEN
        RAISE EXCEPTION 'STALE_REVISION: review the current document version';
    END IF;
    IF EXISTS (SELECT 1 FROM auth.case_document_reviews
                WHERE tenant_id=v_case.tenant_id AND document_id=p_document_id) THEN
        RAISE EXCEPTION 'STALE_REVISION: this document version already has a decision';
    END IF;
    INSERT INTO auth.case_document_reviews (tenant_id, review_id, case_id, document_id,
        document_sha256, reviewer_membership_id, reviewer_user_id, decision, reason, case_revision)
    VALUES (v_case.tenant_id, v_id, p_case_id, p_document_id, v_doc.sha256_hash,
        v_auth ->> 'membership_id', app_ctx_user(), p_decision, v_reason, v_case.case_revision+1);
    UPDATE onboarding_cases SET case_revision=case_revision+1, updated_at=now()
     WHERE tenant_id=v_case.tenant_id AND case_id=p_case_id;
    PERFORM append_case_audit(v_case.tenant_id,p_case_id,v_case.case_state,v_case.case_state,
        'REVIEW_DOCUMENT',v_auth ->> 'actor_id',jsonb_build_object('review_id',v_id,
            'document_id',p_document_id,'sha256',v_doc.sha256_hash,'decision',p_decision,
            'reason',v_reason,'revision',v_case.case_revision+1));
    RETURN jsonb_build_object('review_id',v_id,'document_id',p_document_id,
        'decision',p_decision,'reason',v_reason,'revision',v_case.case_revision+1);
END $$;
ALTER FUNCTION public.cmd_review_case_document(VARCHAR,VARCHAR,INT,VARCHAR,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_review_case_document(VARCHAR,VARCHAR,INT,VARCHAR,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_review_case_document(VARCHAR,VARCHAR,INT,VARCHAR,TEXT) TO brades_app_user;

CREATE FUNCTION public.app_list_case_document_reviews(p_case_id VARCHAR)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE v_result JSONB;
BEGIN
    PERFORM app_authorize_case_access(p_case_id, 'VIEW');
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
        'review_id',r.review_id,'document_id',r.document_id,'document_sha256',r.document_sha256,
        'reviewer_membership_id',r.reviewer_membership_id,'reviewer_name',m.full_name,
        'decision',r.decision,'reason',r.reason,'revision',r.case_revision,'reviewed_at',r.reviewed_at,
        'replacement_document_id',replacement.document_id) ORDER BY r.reviewed_at,r.review_id),'[]'::jsonb)
    INTO v_result
    FROM auth.case_document_reviews r JOIN staff_memberships m
      ON m.tenant_id=r.tenant_id AND m.membership_id=r.reviewer_membership_id
    LEFT JOIN case_documents replacement ON replacement.tenant_id=r.tenant_id
      AND replacement.case_id=r.case_id AND replacement.predecessor_document_id=r.document_id
    WHERE r.tenant_id=app_ctx_tenant() AND r.case_id=p_case_id;
    RETURN v_result;
END $$;
ALTER FUNCTION public.app_list_case_document_reviews(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_list_case_document_reviews(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_list_case_document_reviews(VARCHAR) TO brades_app_user;
