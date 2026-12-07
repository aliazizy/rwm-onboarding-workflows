DROP FUNCTION public.cmd_update_workspace_activity(VARCHAR,INT,TEXT);
DROP FUNCTION public.cmd_create_workspace_activity(VARCHAR,TEXT,TEXT,VARCHAR,DATE,TIMESTAMPTZ,TIMESTAMPTZ);
DROP FUNCTION public.app_activity_notify(VARCHAR,VARCHAR,TEXT);
DROP FUNCTION public.app_list_workspace_activities();
DROP FUNCTION public.app_activity_recipients(VARCHAR);
DROP FUNCTION public.app_activity_case_visible(VARCHAR);
DROP TABLE auth.workspace_activity_events;
DROP TABLE auth.workspace_activities;
