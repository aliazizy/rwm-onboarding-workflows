-- Private transactional document storage for the local onboarding release.
CREATE TABLE auth.case_document_content (
    tenant_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    content BYTEA NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 5242880),
    PRIMARY KEY (tenant_id, document_id),
    FOREIGN KEY (tenant_id, document_id) REFERENCES public.case_documents(tenant_id, document_id)
);
ALTER TABLE auth.case_document_content OWNER TO brades_schema_owner;
ALTER TABLE auth.case_document_content ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.case_document_content FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth.case_document_content
    FOR ALL TO brades_app_user, brades_command_owner
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
REVOKE ALL ON auth.case_document_content FROM PUBLIC, brades_auth_user, brades_app_user;
GRANT USAGE ON SCHEMA auth TO brades_command_owner;
GRANT SELECT, INSERT ON auth.case_document_content TO brades_command_owner;
GRANT INSERT ON public.case_documents TO brades_command_owner;
GRANT UPDATE (is_superseded) ON public.case_documents TO brades_command_owner;

CREATE FUNCTION public.cmd_upload_case_document(
    p_case_id VARCHAR, p_revision INT, p_category VARCHAR, p_file_name VARCHAR,
    p_mime VARCHAR, p_content BYTEA, p_predecessor VARCHAR DEFAULT NULL
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_case onboarding_cases;
    v_auth JSONB;
    v_id VARCHAR := 'doc_' || replace(gen_random_uuid()::text, '-', '');
    v_family VARCHAR;
    v_old case_documents;
    v_hash VARCHAR;
    v_required JSONB;
BEGIN
    v_case := app_lock_case(p_case_id);
    v_auth := app_authorize_case_access(p_case_id, 'EDIT_INTAKE');
    IF p_revision IS NULL OR v_case.case_revision <> p_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: reload the case before uploading';
    END IF;
    IF v_case.case_state NOT IN ('Draft', 'InProgress', 'ChangesRequested') THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: documents are locked after submission';
    END IF;
    IF p_content IS NULL OR octet_length(p_content) NOT BETWEEN 1 AND 5242880
       OR p_file_name IS NULL OR length(btrim(p_file_name)) NOT BETWEEN 1 AND 255
       OR p_file_name ~ '[\/]' OR position(chr(92) in p_file_name) > 0 OR p_file_name ~ '[[:cntrl:]]'
       OR p_mime IS NULL OR p_mime NOT IN ('application/pdf', 'image/png', 'image/jpeg') THEN
        RAISE EXCEPTION 'INVALID_INPUT: invalid document name, type or size';
    END IF;
    IF (p_mime = 'application/pdf' AND substring(p_content FROM 1 FOR 5) <> decode('255044462d','hex'))
       OR (p_mime = 'image/png' AND substring(p_content FROM 1 FOR 8) <> decode('89504e470d0a1a0a','hex'))
       OR (p_mime = 'image/jpeg' AND substring(p_content FROM 1 FOR 3) <> decode('ffd8ff','hex')) THEN
        RAISE EXCEPTION 'INVALID_INPUT: file content does not match its declared type';
    END IF;
    SELECT required_documents INTO v_required FROM workflow_versions
     WHERE tenant_id=v_case.tenant_id AND workflow_id=v_case.workflow_id AND version_number=v_case.workflow_version;
    IF p_category IS NULL OR NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements(COALESCE(v_required, '[]'::jsonb)) req
        WHERE CASE jsonb_typeof(req)
            WHEN 'string' THEN req #>> '{}'
            WHEN 'object' THEN req ->> 'doc_category'
        END = p_category
    ) THEN
        RAISE EXCEPTION 'INVALID_INPUT: document category is not configured for this workflow';
    END IF;
    IF p_predecessor IS NOT NULL THEN
        SELECT * INTO v_old FROM case_documents
         WHERE tenant_id=v_case.tenant_id AND case_id=p_case_id AND document_id=p_predecessor FOR UPDATE;
        IF NOT FOUND OR v_old.is_superseded OR v_old.doc_category <> p_category THEN
            RAISE EXCEPTION 'INVALID_INPUT: replacement must reference a current document in the same case and category';
        END IF;
        v_family := v_old.document_family_id;
        UPDATE case_documents SET is_superseded=TRUE WHERE tenant_id=v_case.tenant_id AND document_id=p_predecessor;
    ELSE
        IF EXISTS (SELECT 1 FROM case_documents WHERE tenant_id=v_case.tenant_id AND case_id=p_case_id
                   AND doc_category=p_category AND NOT is_superseded) THEN
            RAISE EXCEPTION 'INVALID_INPUT: replace the current document instead of duplicating it';
        END IF;
        v_family := v_id;
    END IF;
    v_hash := encode(sha256(p_content), 'hex');
    INSERT INTO case_documents (tenant_id, document_id, case_id, document_family_id,
        predecessor_document_id, doc_category, blob_storage_key, file_name, file_bytes,
        mime_type, sha256_hash, uploaded_by_user_id)
    VALUES (v_case.tenant_id, v_id, p_case_id, v_family, p_predecessor, p_category,
        'postgres:' || v_id, p_file_name, octet_length(p_content), p_mime, v_hash, app_ctx_user());
    INSERT INTO auth.case_document_content VALUES (v_case.tenant_id, v_id, p_content);
    UPDATE onboarding_cases SET case_revision=case_revision+1, updated_at=now()
     WHERE tenant_id=v_case.tenant_id AND case_id=p_case_id;
    PERFORM append_case_audit(v_case.tenant_id, p_case_id, v_case.case_state, v_case.case_state,
        'UPLOAD_DOCUMENT', v_auth ->> 'actor_id',
        jsonb_build_object('document_id',v_id,'predecessor_document_id',p_predecessor,
            'sha256',v_hash,'revision',v_case.case_revision+1));
    RETURN jsonb_build_object('document_id',v_id,'revision',v_case.case_revision+1,'sha256',v_hash);
END $$;
ALTER FUNCTION public.cmd_upload_case_document(VARCHAR, INT, VARCHAR, VARCHAR, VARCHAR, BYTEA, VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_upload_case_document(VARCHAR, INT, VARCHAR, VARCHAR, VARCHAR, BYTEA, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_upload_case_document(VARCHAR, INT, VARCHAR, VARCHAR, VARCHAR, BYTEA, VARCHAR) TO brades_app_user;

CREATE FUNCTION public.app_read_case_document(p_case_id VARCHAR, p_document_id VARCHAR)
RETURNS TABLE(file_name VARCHAR, mime_type VARCHAR, content BYTEA)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    PERFORM app_authorize_case_access(p_case_id, 'VIEW');
    RETURN QUERY SELECT d.file_name, d.mime_type, b.content
      FROM case_documents d JOIN auth.case_document_content b USING (tenant_id, document_id)
     WHERE d.tenant_id=app_ctx_tenant() AND d.case_id=p_case_id AND d.document_id=p_document_id;
END $$;
ALTER FUNCTION public.app_read_case_document(VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_read_case_document(VARCHAR,VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_read_case_document(VARCHAR,VARCHAR) TO brades_app_user;
