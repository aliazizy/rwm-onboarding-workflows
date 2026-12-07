-- Refuse before restoring weaker legacy permissions, including multi-step
-- downgrades whose individual revisions may commit separately.
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM public.case_documents WHERE blob_storage_key LIKE 'azure:%') THEN
  RAISE EXCEPTION 'AZURE_DOCUMENTS_EXIST: restore blob payloads to PostgreSQL before downgrading 0012';
 END IF;
END $$;
CREATE OR REPLACE FUNCTION public.app_get_case_document_storage(p_case_id VARCHAR,p_document_id VARCHAR)
RETURNS TABLE(file_name VARCHAR,mime_type VARCHAR,file_bytes BIGINT,sha256_hash VARCHAR,storage_key VARCHAR,legacy_content BYTEA)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 PERFORM app_authorize_case_access(p_case_id,'VIEW');
 RETURN QUERY SELECT d.file_name,d.mime_type,d.file_bytes::bigint,d.sha256_hash,d.blob_storage_key,b.content
 FROM case_documents d LEFT JOIN auth.case_document_content b USING(tenant_id,document_id)
 WHERE d.tenant_id=app_ctx_tenant() AND d.case_id=p_case_id AND d.document_id=p_document_id;
END $$;

GRANT INSERT ON public.case_documents TO brades_app_user;
