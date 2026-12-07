-- Durable appointment pilot. Models produce drafts; guarded commands execute effects.
CREATE TABLE auth.appointment_workflows (
 tenant_id varchar(36) NOT NULL, workflow_id varchar(36) NOT NULL,
 case_id varchar(36) NOT NULL, owner_user_id varchar(36) NOT NULL,
 revision int NOT NULL DEFAULT 1, state text NOT NULL DEFAULT 'Preparing',
 payload jsonb NOT NULL DEFAULT '{}', activity_id varchar(36),
 approval_expires_at timestamptz NOT NULL DEFAULT now()+interval '30 minutes',
 PRIMARY KEY(tenant_id,workflow_id),
 FOREIGN KEY(tenant_id,case_id) REFERENCES public.onboarding_cases(tenant_id,case_id),
 CHECK(state IN ('Preparing','Ready','WaitingClient','Confirmed','Completed','DraftFollowups','Done','Declined','Cancelled','Expired'))
);
CREATE TABLE auth.appointment_workflow_events (
 tenant_id varchar(36) NOT NULL, workflow_id varchar(36) NOT NULL,
 event_key varchar(100) NOT NULL, actor_user_id varchar(36) NOT NULL,
 action text NOT NULL, request jsonb NOT NULL, result jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,workflow_id,event_key),
 FOREIGN KEY(tenant_id,workflow_id) REFERENCES auth.appointment_workflows(tenant_id,workflow_id)
);
ALTER TABLE auth.appointment_workflows OWNER TO brades_schema_owner;
ALTER TABLE auth.appointment_workflow_events OWNER TO brades_schema_owner;
ALTER TABLE auth.appointment_workflows ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.appointment_workflows FORCE ROW LEVEL SECURITY;
ALTER TABLE auth.appointment_workflow_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.appointment_workflow_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth.appointment_workflows TO brades_command_owner USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
CREATE POLICY tenant_isolation ON auth.appointment_workflow_events TO brades_command_owner USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
REVOKE ALL ON auth.appointment_workflows,auth.appointment_workflow_events FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT SELECT,INSERT,UPDATE ON auth.appointment_workflows TO brades_command_owner;
GRANT SELECT,INSERT ON auth.appointment_workflow_events TO brades_command_owner;

CREATE FUNCTION public.cmd_appointment_workflow(p_id varchar,p_case varchar,p_revision int,p_key varchar,p_action text,p_data jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.appointment_workflows; ev auth.appointment_workflow_events; result jsonb; a auth.workspace_activities;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL OR NOT auth.is_context_user_active() THEN
 RAISE EXCEPTION 'NOT_AUTHORIZED: active context required' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<1 OR jsonb_typeof(p_data)<>'object' OR p_id IS NULL OR length(p_id) NOT BETWEEN 1 AND 36 OR p_key IS NULL OR length(p_key) NOT BETWEEN 1 AND 100 OR p_data IS NULL THEN RAISE EXCEPTION 'INVALID_INPUT: workflow identity required'; END IF;
 -- Serialize even the first request, so concurrent creates cannot fork a workflow.
 PERFORM pg_advisory_xact_lock(hashtextextended(app_ctx_tenant()||':'||p_id,0));
 SELECT * INTO w FROM auth.appointment_workflows WHERE tenant_id=app_ctx_tenant() AND workflow_id=p_id FOR UPDATE;
 IF NOT FOUND THEN
  IF p_action<>'Start' THEN RAISE EXCEPTION 'CASE_NOT_FOUND'; END IF;
  PERFORM app_authorize_case_access(p_case,'VIEW');
  IF NOT app_meeting_adviser(p_case) THEN RAISE EXCEPTION 'NOT_AUTHORIZED: assigned adviser required' USING ERRCODE='42501'; END IF;
  INSERT INTO auth.appointment_workflows(tenant_id,workflow_id,case_id,owner_user_id,payload)
  VALUES(app_ctx_tenant(),p_id,p_case,app_ctx_user(),jsonb_build_object('request',p_data)) RETURNING * INTO w;
 ELSE
  PERFORM app_authorize_case_access(w.case_id,'VIEW');
  IF NOT app_meeting_adviser(w.case_id) OR w.owner_user_id<>app_ctx_user() THEN RAISE EXCEPTION 'NOT_AUTHORIZED: assigned workflow adviser required' USING ERRCODE='42501'; END IF;
 END IF;
 -- Reauthorise before replaying even an already completed operation.
 SELECT * INTO ev FROM auth.appointment_workflow_events WHERE tenant_id=app_ctx_tenant() AND workflow_id=p_id AND event_key=p_key;
 IF FOUND THEN
  IF ev.action<>p_action OR ev.request<>p_data OR ev.actor_user_id<>app_ctx_user() THEN RAISE EXCEPTION 'STALE_REVISION: event key reused with different intent'; END IF;
  RETURN ev.result;
 END IF;
 IF p_action='Read' THEN
  RETURN to_jsonb(w)||jsonb_build_object('events',(SELECT COALESCE(jsonb_agg(jsonb_build_object('action',action,'event_key',event_key,'actor_user_id',actor_user_id,'created_at',created_at) ORDER BY created_at),'[]') FROM auth.appointment_workflow_events WHERE tenant_id=w.tenant_id AND workflow_id=w.workflow_id));
 END IF;
 IF p_action<>'Start' AND w.revision<>p_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF p_action='Start' THEN
  IF EXISTS(SELECT 1 FROM auth.appointment_workflow_events WHERE tenant_id=w.tenant_id AND workflow_id=w.workflow_id) THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 ELSIF p_action='Prepare' AND w.state IN ('Preparing','Ready') THEN
  IF NOT(p_data ? 'participants' AND p_data ? 'agenda') THEN RAISE EXCEPTION 'INVALID_INPUT: both specialists must finish'; END IF;
  w.payload:=w.payload||jsonb_build_object('preparation',p_data); w.state:='Ready'; w.approval_expires_at:=now()+interval '30 minutes';
 ELSIF p_action='ConfirmRequest' AND w.state='Ready' THEN
  IF now()>w.approval_expires_at THEN RAISE EXCEPTION 'STALE_REVISION: approval expired; prepare a new request'; END IF;
  result:=cmd_create_workspace_activity(w.case_id,'Appointment',w.payload->'request'->>'title',w.payload->'request'->>'recipient_user_id',NULL,(w.payload->'request'->>'starts_at')::timestamptz,(w.payload->'request'->>'ends_at')::timestamptz);
  w.activity_id:=result->>'activity_id'; w.state:='WaitingClient';
  UPDATE auth.workspace_activities SET meeting_data=meeting_data||jsonb_build_object('workflow_id',w.workflow_id) WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 ELSIF p_action='Sync' AND w.activity_id IS NOT NULL AND w.state IN ('WaitingClient','Confirmed','Completed','DraftFollowups') THEN
  SELECT * INTO a FROM auth.workspace_activities WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id FOR UPDATE;
  w.payload:=w.payload||jsonb_build_object('meeting_revision',a.revision,'meeting_status',a.status,'meeting_data',a.meeting_data);
  IF a.status='Confirmed' THEN w.state:='Confirmed'; ELSIF a.status='Completed' THEN w.state:='Completed'; ELSIF a.status IN ('Declined','Cancelled') THEN w.state:=a.status; ELSIF a.status='Requested' AND a.ends_at<=now() THEN w.state:='Expired'; ELSE w.state:='WaitingClient'; END IF;
 ELSIF p_action='DraftFollowups' AND w.state IN ('Completed','DraftFollowups') THEN
  SELECT * INTO a FROM auth.workspace_activities WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id FOR UPDATE;
  IF a.status<>'Completed' OR a.revision IS DISTINCT FROM (p_data->>'source_revision')::int THEN RAISE EXCEPTION 'STALE_REVISION: transcript changed'; END IF;
  w.payload:=w.payload||jsonb_build_object('draft',p_data); w.state:='DraftFollowups';
 ELSIF p_action='ConfirmTasks' AND w.state='DraftFollowups' THEN
  IF now()>w.approval_expires_at THEN RAISE EXCEPTION 'STALE_REVISION: task approval expired'; END IF;
  result:=cmd_save_meeting_followups(w.activity_id,(w.payload->'draft'->>'source_revision')::int,p_data->'tasks');
  w.payload:=w.payload||jsonb_build_object('confirmed_tasks',result); w.state:='Done';
 ELSE RAISE EXCEPTION 'INVALID_INPUT: transition not allowed';
 END IF;
 IF p_action<>'Start' THEN w.revision:=w.revision+1; END IF;
 IF p_action='DraftFollowups' THEN w.approval_expires_at:=now()+interval '30 minutes'; END IF;
 UPDATE auth.appointment_workflows SET revision=w.revision,state=w.state,payload=w.payload,activity_id=w.activity_id,approval_expires_at=w.approval_expires_at WHERE tenant_id=w.tenant_id AND workflow_id=w.workflow_id;
 result:=to_jsonb(w);
 INSERT INTO auth.appointment_workflow_events(tenant_id,workflow_id,event_key,actor_user_id,action,request,result) VALUES(w.tenant_id,w.workflow_id,p_key,app_ctx_user(),p_action,p_data,result);
 RETURN result;
END $$;
ALTER FUNCTION public.cmd_appointment_workflow(varchar,varchar,int,varchar,text,jsonb) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_appointment_workflow(varchar,varchar,int,varchar,text,jsonb) FROM PUBLIC,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_appointment_workflow(varchar,varchar,int,varchar,text,jsonb) TO brades_app_user;
