-- Never strand Azure-backed files by removing the guarded download resolver.
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM public.case_documents WHERE blob_storage_key LIKE 'azure:%') THEN
  RAISE EXCEPTION 'AZURE_DOCUMENTS_EXIST: restore blob payloads to PostgreSQL before downgrading 0011';
 END IF;
END $$;
DROP FUNCTION public.app_get_case_document_storage(VARCHAR,VARCHAR);
DROP FUNCTION public.cmd_prepare_azure_case_document(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,BYTEA,VARCHAR);
REVOKE UPDATE (blob_storage_key) ON public.case_documents FROM brades_command_owner;
REVOKE DELETE ON auth.case_document_content FROM brades_command_owner;
