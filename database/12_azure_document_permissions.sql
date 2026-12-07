-- Close the legacy direct INSERT path: storage locators are command-generated.
REVOKE INSERT ON public.case_documents FROM brades_app_user;
CREATE OR REPLACE FUNCTION public.app_get_case_document_storage(p_case_id VARCHAR,p_document_id VARCHAR)
RETURNS TABLE(file_name VARCHAR,mime_type VARCHAR,file_bytes BIGINT,sha256_hash VARCHAR,storage_key VARCHAR,legacy_content BYTEA)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE d case_documents; expected_key VARCHAR;
BEGIN
 PERFORM app_authorize_case_access(p_case_id,'VIEW');
 SELECT * INTO d FROM case_documents x
 WHERE x.tenant_id=app_ctx_tenant() AND x.case_id=p_case_id AND x.document_id=p_document_id;
 IF NOT FOUND THEN RETURN; END IF;
 IF d.file_bytes NOT BETWEEN 1 AND 5242880 OR d.sha256_hash !~ '^[0-9a-f]{64}$' THEN
  RAISE EXCEPTION 'DOCUMENT_STORAGE_INVALID' USING ERRCODE='58030';
 END IF;
 IF d.blob_storage_key LIKE 'azure:%' THEN
  expected_key:='azure:v1/tenants/' || encode(convert_to(d.tenant_id,'UTF8'),'hex') ||
   '/cases/' || encode(convert_to(d.case_id,'UTF8'),'hex') || '/documents/' || d.document_id || '/' || d.sha256_hash;
  IF d.blob_storage_key<>expected_key THEN
   RAISE EXCEPTION 'DOCUMENT_STORAGE_INVALID' USING ERRCODE='58030';
  END IF;
 END IF;
 RETURN QUERY SELECT x.file_name,x.mime_type,x.file_bytes::bigint,x.sha256_hash,x.blob_storage_key,b.content
 FROM case_documents x LEFT JOIN auth.case_document_content b USING(tenant_id,document_id)
 WHERE x.tenant_id=d.tenant_id AND x.case_id=p_case_id AND x.document_id=p_document_id;
END $$;
