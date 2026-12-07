-- Appointment negotiation, adviser session notes and linked follow-up tasks.
ALTER TABLE auth.workspace_activities ADD COLUMN meeting_data JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE auth.workspace_activities ADD COLUMN source_meeting_id VARCHAR(36);
ALTER TABLE auth.workspace_activities ADD CONSTRAINT activity_source_meeting_fk
 FOREIGN KEY(tenant_id,source_meeting_id) REFERENCES auth.workspace_activities(tenant_id,activity_id);
DO $$ DECLARE c RECORD; BEGIN
 FOR c IN SELECT conname FROM pg_constraint WHERE conrelid='auth.workspace_activities'::regclass AND contype='c'
 AND pg_get_constraintdef(oid) LIKE '%Requested%' LOOP
 EXECUTE format('ALTER TABLE auth.workspace_activities DROP CONSTRAINT %I',c.conname);
 END LOOP;
END $$;
ALTER TABLE auth.workspace_activities ADD CONSTRAINT workspace_activity_lifecycle CHECK
 ((kind='Task' AND due_date IS NOT NULL AND starts_at IS NULL AND ends_at IS NULL AND status IN ('Open','Completed','Cancelled'))
 OR (kind='Appointment' AND due_date IS NULL AND starts_at IS NOT NULL AND ends_at>starts_at AND status IN ('Requested','Confirmed','Completed','Cancelled','Declined'))
 OR (kind='Notification' AND due_date IS NULL AND starts_at IS NULL AND ends_at IS NULL AND status IN ('Unread','Read')));

CREATE FUNCTION public.app_meeting_adviser(p_case VARCHAR) RETURNS BOOLEAN
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM onboarding_cases c
 JOIN service_engagements e ON e.tenant_id=c.tenant_id AND e.engagement_id=c.engagement_id
 JOIN staff_memberships m ON m.tenant_id=c.tenant_id AND m.user_id=app_ctx_user()
 WHERE c.tenant_id=app_ctx_tenant() AND c.case_id=p_case AND m.is_active
 AND 'AdviserOperator'=ANY(m.roles)
 AND m.membership_id=COALESCE(e.assigned_adviser_id,c.assigned_operator_id));
$$;

CREATE FUNCTION public.app_activity_notify_link(p_case VARCHAR,p_user VARCHAR,p_title TEXT,p_target VARCHAR) RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 INSERT INTO auth.workspace_activities(tenant_id,activity_id,case_id,kind,title,recipient_user_id,created_by,status,meeting_data)
 VALUES(app_ctx_tenant(),'act_'||replace(gen_random_uuid()::text,'-',''),p_case,'Notification',left(p_title,180),p_user,app_ctx_user(),'Unread',jsonb_build_object('activity_id',p_target));
END $$;

CREATE OR REPLACE FUNCTION public.cmd_create_workspace_activity(p_case VARCHAR,p_kind TEXT,p_title TEXT,p_recipient VARCHAR,p_due DATE,p_start TIMESTAMPTZ,p_end TIMESTAMPTZ) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE a JSONB; candidates JSONB; target JSONB; id VARCHAR; m staff_memberships;
BEGIN
 a:=app_authorize_case_access(p_case,'VIEW');
 candidates:=app_activity_recipients(p_case);
 SELECT value INTO target FROM jsonb_array_elements(candidates) WHERE value->>'user_id'=p_recipient LIMIT 1;
 IF target IS NULL THEN RAISE EXCEPTION 'NOT_AUTHORIZED: recipient must have active case access' USING ERRCODE='42501'; END IF;
 IF a->>'actor_type'='STAFF' THEN
  m:=app_require_staff(NULL);
  IF NOT(m.roles && ARRAY['AdviserOperator','CaseManager','ComplianceOfficer','TenantAdmin']) THEN
   RAISE EXCEPTION 'NOT_AUTHORIZED: audit access is read-only' USING ERRCODE='42501';
  END IF;
 ELSE
  IF NOT((p_kind='Task' AND p_recipient=app_ctx_user()) OR (p_kind='Appointment' AND (target->>'staff')::boolean)) THEN
   RAISE EXCEPTION 'NOT_AUTHORIZED: clients may create their own tasks or request staff appointments' USING ERRCODE='42501';
  END IF;
 END IF;
 IF p_kind IS NULL OR p_kind NOT IN ('Task','Appointment') OR p_title IS NULL OR length(btrim(p_title)) NOT BETWEEN 1 AND 180
 OR (p_kind='Task' AND (p_due IS NULL OR p_start IS NOT NULL OR p_end IS NOT NULL))
 OR (p_kind='Appointment' AND (p_recipient=app_ctx_user() OR p_due IS NOT NULL OR p_start IS NULL OR p_end IS NULL OR p_start<=now() OR p_end<=p_start OR p_end>p_start+interval '1 day')) THEN
  RAISE EXCEPTION 'INVALID_INPUT: valid title, dates and recipient are required';
 END IF;
 id:='act_'||replace(gen_random_uuid()::text,'-','');
 INSERT INTO auth.workspace_activities(tenant_id,activity_id,case_id,kind,title,recipient_user_id,created_by,due_date,starts_at,ends_at,status)
 VALUES(app_ctx_tenant(),id,p_case,p_kind,btrim(p_title),p_recipient,app_ctx_user(),p_due,p_start,p_end,CASE WHEN p_kind='Task' THEN 'Open' ELSE 'Requested' END);
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(app_ctx_tenant(),id,app_ctx_user(),'Created',1);
 IF p_recipient<>app_ctx_user() THEN PERFORM app_activity_notify_link(p_case,p_recipient,p_kind||': '||btrim(p_title),id); END IF;
 RETURN jsonb_build_object('activity_id',id,'revision',1);
END $$;

CREATE FUNCTION public.app_activity_ack_notifications(p_id VARCHAR) RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 WITH changed AS (
 UPDATE auth.workspace_activities SET status='Read',revision=revision+1,updated_at=now()
 WHERE tenant_id=app_ctx_tenant() AND kind='Notification' AND recipient_user_id=app_ctx_user() AND status='Unread'
 AND meeting_data->>'activity_id'=p_id RETURNING tenant_id,activity_id,revision)
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision)
 SELECT tenant_id,activity_id,app_ctx_user(),'Read',revision FROM changed;
END $$;

CREATE OR REPLACE FUNCTION public.app_list_workspace_activities() RETURNS JSONB
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY x.created_at DESC,x.activity_id),'[]'::jsonb) FROM (
 SELECT w.activity_id,w.case_id,w.kind,w.title,w.recipient_user_id,w.created_by,w.due_date,w.starts_at,w.ends_at,w.status,w.revision,w.created_at,
 p.display_name AS client_name,w.source_meeting_id,
 COALESCE((SELECT full_name FROM staff_memberships WHERE tenant_id=w.tenant_id AND user_id=w.recipient_user_id LIMIT 1),p.display_name) AS recipient_name,
 COALESCE((SELECT full_name FROM staff_memberships WHERE tenant_id=w.tenant_id AND user_id=w.created_by LIMIT 1),p.display_name) AS creator_name,
 CASE WHEN w.kind IN ('Appointment','Notification') THEN w.meeting_data ELSE '{}'::jsonb END AS meeting_data,
 CASE WHEN w.kind='Appointment' AND app_ctx_user() IN (w.created_by,w.recipient_user_id) THEN app_meeting_adviser(w.case_id) ELSE FALSE END AS can_manage_session,
 CASE WHEN w.kind='Appointment' AND w.ends_at<=now() AND w.status='Requested' THEN 'Expired'
 WHEN w.kind='Appointment' AND w.ends_at<=now() AND w.status='Confirmed' THEN 'Past' ELSE w.status END AS display_status
 FROM auth.workspace_activities w JOIN onboarding_cases c ON c.tenant_id=w.tenant_id AND c.case_id=w.case_id
 JOIN client_parties p ON p.tenant_id=c.tenant_id AND p.party_id=c.party_id
 WHERE w.tenant_id=app_ctx_tenant() AND auth.is_context_user_active()
 AND (w.recipient_user_id=app_ctx_user() OR (w.created_by=app_ctx_user() AND w.kind<>'Notification'))
 AND app_activity_case_visible(w.case_id)
 ) x;
$$;

-- Preserve the original task/notification behaviour; negotiate appointments through the same action API.
CREATE OR REPLACE FUNCTION public.cmd_update_workspace_activity(p_id VARCHAR,p_revision INT,p_action TEXT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.workspace_activities; next_status TEXT; responder TEXT;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL THEN RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE='42501'; END IF;
 SELECT * INTO w FROM auth.workspace_activities WHERE tenant_id=app_ctx_tenant() AND activity_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 PERFORM app_authorize_case_access(w.case_id,'VIEW');
 IF NOT(w.recipient_user_id=app_ctx_user() OR (w.created_by=app_ctx_user() AND w.kind<>'Notification')) THEN
  RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<>w.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF w.kind='Task' AND w.status='Open' THEN
  IF p_action='Complete' AND w.recipient_user_id=app_ctx_user() THEN next_status:='Completed';
  ELSIF p_action='Cancel' AND w.created_by=app_ctx_user() THEN next_status:='Cancelled'; END IF;
 ELSIF w.kind='Notification' AND w.recipient_user_id=app_ctx_user() AND w.status='Unread' AND p_action='Read' THEN next_status:='Read';
 ELSIF w.kind='Appointment' THEN
  responder:=COALESCE(w.meeting_data->>'response_user_id',w.recipient_user_id);
  IF w.starts_at>now() AND w.status IN ('Requested','Confirmed') AND app_ctx_user() IN (w.created_by,w.recipient_user_id) THEN
   IF p_action='Accept' AND w.status='Requested' AND responder=app_ctx_user() THEN next_status:='Confirmed';
   ELSIF p_action='Decline' AND w.status='Requested' AND responder=app_ctx_user() THEN next_status:='Declined';
   ELSIF p_action='Cancel' THEN next_status:='Cancelled'; END IF;
  ELSIF p_action='Complete' AND w.status='Confirmed' AND w.ends_at<=now() AND app_meeting_adviser(w.case_id) THEN next_status:='Completed';
  END IF;
 END IF;
 IF next_status IS NULL THEN RAISE EXCEPTION 'INVALID_INPUT: action is not permitted in the current state'; END IF;
 IF next_status='Confirmed' THEN
  -- Serialize acceptance by both participants, including concurrent different meetings.
  PERFORM pg_advisory_xact_lock(hashtextextended(w.tenant_id||':appointment:'||least(w.created_by,w.recipient_user_id),0));
  PERFORM pg_advisory_xact_lock(hashtextextended(w.tenant_id||':appointment:'||greatest(w.created_by,w.recipient_user_id),0));
  IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(app_activity_recipients(w.case_id)) x WHERE x->>'user_id'=w.created_by)
  OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(app_activity_recipients(w.case_id)) x WHERE x->>'user_id'=w.recipient_user_id) THEN
   RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
  IF EXISTS(SELECT 1 FROM auth.workspace_activities other WHERE other.tenant_id=w.tenant_id AND other.kind='Appointment'
   AND other.activity_id<>w.activity_id AND other.status='Confirmed' AND other.starts_at<w.ends_at AND other.ends_at>w.starts_at
   AND (other.created_by IN (w.created_by,w.recipient_user_id) OR other.recipient_user_id IN (w.created_by,w.recipient_user_id))) THEN
   RAISE EXCEPTION 'INVALID_INPUT: a participant already has a confirmed appointment at this time'; END IF;
 END IF;

 UPDATE auth.workspace_activities SET status=next_status,revision=revision+1,updated_at=now() WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(w.tenant_id,w.activity_id,app_ctx_user(),next_status,w.revision+1);
 IF w.kind<>'Notification' THEN
  PERFORM app_activity_ack_notifications(w.activity_id);
  PERFORM app_activity_notify_link(w.case_id,CASE WHEN app_ctx_user()=w.created_by THEN w.recipient_user_id ELSE w.created_by END,next_status||': '||w.title,w.activity_id);
 END IF;
 RETURN jsonb_build_object('activity_id',w.activity_id,'revision',w.revision+1,'status',next_status);
END $$;

CREATE FUNCTION public.cmd_propose_meeting_time(p_id VARCHAR,p_revision INT,p_start TIMESTAMPTZ,p_end TIMESTAMPTZ) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.workspace_activities; other_user VARCHAR;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL THEN RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE='42501'; END IF;
 SELECT * INTO w FROM auth.workspace_activities WHERE tenant_id=app_ctx_tenant() AND activity_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 PERFORM app_authorize_case_access(w.case_id,'VIEW');
 IF w.kind<>'Appointment' OR app_ctx_user() NOT IN (w.created_by,w.recipient_user_id) THEN RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<>w.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF w.status NOT IN ('Requested','Confirmed') OR w.starts_at<=now() OR p_start IS NULL OR p_start<=now() OR p_end IS NULL OR p_end<=p_start OR p_end>p_start+interval '1 day' THEN
 RAISE EXCEPTION 'INVALID_INPUT: only future open meetings can be rescheduled, for at most one day'; END IF;
 -- Recheck the other participant still has case access before issuing a fresh proposal.
 other_user:=CASE WHEN app_ctx_user()=w.created_by THEN w.recipient_user_id ELSE w.created_by END;
 IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(app_activity_recipients(w.case_id)) x WHERE x->>'user_id'=other_user) THEN
 RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 UPDATE auth.workspace_activities SET starts_at=p_start,ends_at=p_end,status='Requested',revision=revision+1,updated_at=now(),
 meeting_data=meeting_data||jsonb_build_object('response_user_id',other_user,'proposed_by',app_ctx_user()) WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(w.tenant_id,w.activity_id,app_ctx_user(),'TimeProposed',w.revision+1);
 PERFORM app_activity_ack_notifications(w.activity_id);
 PERFORM app_activity_notify_link(w.case_id,other_user,'New time proposed: '||w.title,w.activity_id);
 RETURN jsonb_build_object('activity_id',w.activity_id,'revision',w.revision+1,'status','Requested');
END $$;

CREATE FUNCTION public.cmd_save_meeting_notes(p_id VARCHAR,p_revision INT,p_transcript TEXT,p_summary TEXT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.workspace_activities;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL THEN RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE='42501'; END IF;
 SELECT * INTO w FROM auth.workspace_activities WHERE tenant_id=app_ctx_tenant() AND activity_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 PERFORM app_authorize_case_access(w.case_id,'VIEW');
 IF NOT app_meeting_adviser(w.case_id) OR app_ctx_user() NOT IN (w.created_by,w.recipient_user_id) THEN RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<>w.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF w.kind<>'Appointment' OR w.status<>'Completed' OR w.ends_at>now() OR p_transcript IS NULL OR length(btrim(p_transcript)) NOT BETWEEN 1 AND 60000 OR p_summary IS NULL OR length(p_summary)>8000 THEN
 RAISE EXCEPTION 'INVALID_INPUT: completed meeting and bounded transcript are required'; END IF;
 UPDATE auth.workspace_activities SET meeting_data=meeting_data||jsonb_build_object('transcript',p_transcript,'summary',p_summary,'notes_by',app_ctx_user(),'notes_at',now()),revision=revision+1,updated_at=now()
 WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(w.tenant_id,w.activity_id,app_ctx_user(),'NotesSaved',w.revision+1);
 PERFORM app_activity_notify_link(w.case_id,CASE WHEN w.created_by=app_ctx_user() THEN w.recipient_user_id ELSE w.created_by END,'Meeting notes available: '||w.title,w.activity_id);
 RETURN jsonb_build_object('activity_id',w.activity_id,'revision',w.revision+1);
END $$;

CREATE FUNCTION public.cmd_save_meeting_followups(p_id VARCHAR,p_revision INT,p_tasks JSONB) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.workspace_activities; task JSONB; made JSONB; ids JSONB:='[]'::jsonb;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL THEN RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE='42501'; END IF;
 SELECT * INTO w FROM auth.workspace_activities WHERE tenant_id=app_ctx_tenant() AND activity_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 PERFORM app_authorize_case_access(w.case_id,'VIEW');
 IF NOT app_meeting_adviser(w.case_id) OR app_ctx_user() NOT IN (w.created_by,w.recipient_user_id) THEN RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<>w.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF w.kind<>'Appointment' OR w.status<>'Completed' OR COALESCE(length(w.meeting_data->>'transcript'),0)=0 OR jsonb_typeof(p_tasks) IS DISTINCT FROM 'array' OR jsonb_array_length(p_tasks) NOT BETWEEN 1 AND 20 THEN
 RAISE EXCEPTION 'INVALID_INPUT: saved transcript and 1 to 20 selected tasks required'; END IF;
 FOR task IN SELECT value FROM jsonb_array_elements(p_tasks) LOOP
  IF EXISTS(SELECT 1 FROM auth.workspace_activities WHERE tenant_id=w.tenant_id AND source_meeting_id=w.activity_id AND lower(btrim(title))=lower(btrim(task->>'title'))) THEN
   RAISE EXCEPTION 'INVALID_INPUT: this follow-up is already saved'; END IF;
  made:=cmd_create_workspace_activity(w.case_id,'Task',task->>'title',task->>'recipient_user_id',(task->>'due_date')::date,NULL,NULL);
  UPDATE auth.workspace_activities SET source_meeting_id=w.activity_id WHERE tenant_id=w.tenant_id AND activity_id=made->>'activity_id';
  ids:=ids||jsonb_build_array(made);
 END LOOP;
 UPDATE auth.workspace_activities SET revision=revision+1,updated_at=now() WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(w.tenant_id,w.activity_id,app_ctx_user(),'FollowupsSaved',w.revision+1);
 RETURN jsonb_build_object('items',ids,'revision',w.revision+1);
END $$;

CREATE FUNCTION public.cmd_edit_workspace_task(p_id VARCHAR,p_revision INT,p_recipient VARCHAR,p_due DATE) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.workspace_activities; a JSONB;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL THEN RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE='42501'; END IF;
 SELECT * INTO w FROM auth.workspace_activities WHERE tenant_id=app_ctx_tenant() AND activity_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 a:=app_authorize_case_access(w.case_id,'VIEW');
 IF w.created_by<>app_ctx_user() OR (a->>'actor_type'='STAFF' AND NOT EXISTS(SELECT 1 FROM staff_memberships WHERE tenant_id=app_ctx_tenant() AND user_id=app_ctx_user() AND is_active AND roles && ARRAY['AdviserOperator','CaseManager','ComplianceOfficer','TenantAdmin']))
 OR (a->>'actor_type'<>'STAFF' AND p_recipient<>app_ctx_user()) THEN RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<>w.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF w.kind<>'Task' OR w.status<>'Open' OR p_due IS NULL THEN RAISE EXCEPTION 'INVALID_INPUT: only open tasks can be changed'; END IF;
 IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(app_activity_recipients(w.case_id)) x WHERE x->>'user_id'=p_recipient) THEN RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 UPDATE auth.workspace_activities SET recipient_user_id=p_recipient,due_date=p_due,revision=revision+1,updated_at=now() WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(w.tenant_id,w.activity_id,app_ctx_user(),'TaskUpdated',w.revision+1);
 PERFORM app_activity_notify_link(w.case_id,p_recipient,'Task updated: '||w.title,w.activity_id);
 IF w.recipient_user_id<>p_recipient THEN PERFORM app_activity_notify_link(w.case_id,w.recipient_user_id,'Task reassigned: '||w.title,w.activity_id); END IF;
 RETURN jsonb_build_object('activity_id',w.activity_id,'revision',w.revision+1);
END $$;

ALTER FUNCTION public.app_activity_ack_notifications(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_activity_ack_notifications(VARCHAR) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.app_activity_notify_link(VARCHAR,VARCHAR,TEXT,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_activity_notify_link(VARCHAR,VARCHAR,TEXT,VARCHAR) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.app_meeting_adviser(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_meeting_adviser(VARCHAR) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.cmd_propose_meeting_time(VARCHAR,INT,TIMESTAMPTZ,TIMESTAMPTZ) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_propose_meeting_time(VARCHAR,INT,TIMESTAMPTZ,TIMESTAMPTZ) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_propose_meeting_time(VARCHAR,INT,TIMESTAMPTZ,TIMESTAMPTZ) TO brades_app_user;

ALTER FUNCTION public.cmd_save_meeting_notes(VARCHAR,INT,TEXT,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_save_meeting_notes(VARCHAR,INT,TEXT,TEXT) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_save_meeting_notes(VARCHAR,INT,TEXT,TEXT) TO brades_app_user;

ALTER FUNCTION public.cmd_save_meeting_followups(VARCHAR,INT,JSONB) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_save_meeting_followups(VARCHAR,INT,JSONB) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_save_meeting_followups(VARCHAR,INT,JSONB) TO brades_app_user;

ALTER FUNCTION public.cmd_edit_workspace_task(VARCHAR,INT,VARCHAR,DATE) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_edit_workspace_task(VARCHAR,INT,VARCHAR,DATE) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_edit_workspace_task(VARCHAR,INT,VARCHAR,DATE) TO brades_app_user;
