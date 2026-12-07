-- Blob payloads live in Azure; PostgreSQL remains authoritative for access,
-- hashes, versions, replacement chains and the case transaction.
GRANT UPDATE (blob_storage_key) ON public.case_documents TO brades_command_owner;
GRANT DELETE ON auth.case_document_content TO brades_command_owner;

CREATE FUNCTION public.cmd_prepare_azure_case_document(
 p_case_id VARCHAR,p_revision INT,p_category VARCHAR,p_file_name VARCHAR,
 p_mime VARCHAR,p_content BYTEA,p_predecessor VARCHAR DEFAULT NULL
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE result JSONB; storage_key VARCHAR;
BEGIN
 -- Reuse all pinned-category, size, content-signature, revision, replacement,
 -- tenant, state and permission checks. Bytea exists only inside this transaction.
 result:=cmd_upload_case_document(p_case_id,p_revision,p_category,p_file_name,p_mime,p_content,p_predecessor);
 storage_key:='azure:v1/tenants/' || encode(convert_to(app_ctx_tenant(),'UTF8'),'hex') ||
  '/cases/' || encode(convert_to(p_case_id,'UTF8'),'hex') || '/documents/' ||
  (result->>'document_id') || '/' || (result->>'sha256');
 UPDATE case_documents SET blob_storage_key=storage_key
 WHERE tenant_id=app_ctx_tenant() AND case_id=p_case_id AND document_id=result->>'document_id';
 DELETE FROM auth.case_document_content WHERE tenant_id=app_ctx_tenant() AND document_id=result->>'document_id';
 RETURN result || jsonb_build_object('storage_key',storage_key);
END $$;
ALTER FUNCTION public.cmd_prepare_azure_case_document(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,BYTEA,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_prepare_azure_case_document(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,BYTEA,VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_prepare_azure_case_document(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,BYTEA,VARCHAR) TO brades_app_user;

CREATE FUNCTION public.app_get_case_document_storage(p_case_id VARCHAR,p_document_id VARCHAR)
RETURNS TABLE(file_name VARCHAR,mime_type VARCHAR,file_bytes BIGINT,sha256_hash VARCHAR,storage_key VARCHAR,legacy_content BYTEA)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 PERFORM app_authorize_case_access(p_case_id,'VIEW');
 RETURN QUERY SELECT d.file_name,d.mime_type,d.file_bytes::bigint,d.sha256_hash,d.blob_storage_key,b.content
 FROM case_documents d LEFT JOIN auth.case_document_content b USING(tenant_id,document_id)
 WHERE d.tenant_id=app_ctx_tenant() AND d.case_id=p_case_id AND d.document_id=p_document_id;
END $$;
ALTER FUNCTION public.app_get_case_document_storage(VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_get_case_document_storage(VARCHAR,VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_get_case_document_storage(VARCHAR,VARCHAR) TO brades_app_user;
