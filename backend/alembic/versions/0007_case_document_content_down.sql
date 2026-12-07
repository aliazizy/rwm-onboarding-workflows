DROP FUNCTION public.app_read_case_document(VARCHAR,VARCHAR);
DROP FUNCTION public.cmd_upload_case_document(VARCHAR, INT, VARCHAR, VARCHAR, VARCHAR, BYTEA, VARCHAR);
DROP TABLE auth.case_document_content;
REVOKE INSERT ON public.case_documents FROM brades_command_owner;
REVOKE UPDATE (is_superseded) ON public.case_documents FROM brades_command_owner;
