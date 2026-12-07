-- Tenant-scoped relationship work, accessed only through guarded commands.
CREATE TABLE auth.workspace_activities (
 tenant_id VARCHAR(36) NOT NULL, activity_id VARCHAR(36) NOT NULL,
 case_id VARCHAR(36) NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('Task','Appointment','Notification')),
 title TEXT NOT NULL CHECK(length(btrim(title)) BETWEEN 1 AND 180),
 recipient_user_id VARCHAR(36) NOT NULL, created_by VARCHAR(36) NOT NULL,
 due_date DATE, starts_at TIMESTAMPTZ, ends_at TIMESTAMPTZ,
 status TEXT NOT NULL, revision INT NOT NULL DEFAULT 1 CHECK(revision>0),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,activity_id),
 FOREIGN KEY(tenant_id,case_id) REFERENCES public.onboarding_cases(tenant_id,case_id),
 CHECK ((kind='Task' AND due_date IS NOT NULL AND starts_at IS NULL AND ends_at IS NULL AND status IN ('Open','Completed','Cancelled'))
 OR (kind='Appointment' AND due_date IS NULL AND starts_at IS NOT NULL AND ends_at>starts_at AND status IN ('Requested','Confirmed','Completed','Cancelled'))
 OR (kind='Notification' AND due_date IS NULL AND starts_at IS NULL AND ends_at IS NULL AND status IN ('Unread','Read')))
);
CREATE INDEX workspace_recipient ON auth.workspace_activities(tenant_id,recipient_user_id,kind,status,due_date,starts_at);
CREATE TABLE auth.workspace_activity_events (
 tenant_id VARCHAR(36) NOT NULL, event_id UUID NOT NULL DEFAULT gen_random_uuid(),
 activity_id VARCHAR(36) NOT NULL, actor_user_id VARCHAR(36) NOT NULL,
 event_type TEXT NOT NULL, revision INT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,event_id), FOREIGN KEY(tenant_id,activity_id) REFERENCES auth.workspace_activities(tenant_id,activity_id)
);
ALTER TABLE auth.workspace_activities OWNER TO brades_schema_owner;
ALTER TABLE auth.workspace_activity_events OWNER TO brades_schema_owner;
ALTER TABLE auth.workspace_activities ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.workspace_activities FORCE ROW LEVEL SECURITY;
ALTER TABLE auth.workspace_activity_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.workspace_activity_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth.workspace_activities TO brades_command_owner
 USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
CREATE POLICY tenant_isolation ON auth.workspace_activity_events TO brades_command_owner
 USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
REVOKE ALL ON auth.workspace_activities,auth.workspace_activity_events FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT SELECT,INSERT,UPDATE ON auth.workspace_activities TO brades_command_owner;
GRANT SELECT,INSERT ON auth.workspace_activity_events TO brades_command_owner;

CREATE FUNCTION public.app_activity_case_visible(p_case VARCHAR) RETURNS BOOLEAN
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 PERFORM app_authorize_case_access(p_case,'VIEW'); RETURN TRUE;
EXCEPTION WHEN insufficient_privilege OR no_data_found THEN RETURN FALSE;
END $$;

-- Candidate access mirrors case VIEW scope; clients only see themselves and eligible staff.
CREATE FUNCTION public.app_activity_recipients(p_case VARCHAR) RETURNS JSONB
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE a JSONB; result JSONB;
BEGIN
 a:=app_authorize_case_access(p_case,'VIEW');
 SELECT COALESCE(jsonb_agg(jsonb_build_object('user_id',u.user_id,'name',u.name,'staff',u.staff) ORDER BY u.name,u.user_id),'[]'::jsonb) INTO result
 FROM (
 SELECT m.user_id,m.full_name AS name,TRUE AS staff FROM staff_memberships m
 JOIN onboarding_cases c ON c.tenant_id=m.tenant_id AND c.case_id=p_case
 JOIN service_engagements e ON e.tenant_id=c.tenant_id AND e.engagement_id=c.engagement_id
 WHERE m.tenant_id=app_ctx_tenant() AND m.is_active
 AND m.roles && ARRAY['AdviserOperator','CaseManager','ComplianceOfficer','TenantAdmin','Auditor']
 AND (m.roles && ARRAY['ComplianceOfficer','TenantAdmin','Auditor'] OR m.team_scope IN ('ALL','TENANT_WIDE','ALL_CASES')
 OR m.membership_id IN (c.assigned_operator_id,c.review_started_by,e.assigned_adviser_id,e.assigned_paraplanner_id))
 UNION
 SELECT g.user_id,p.display_name,FALSE FROM portal_access_grants g
 JOIN onboarding_cases c ON c.tenant_id=g.tenant_id AND c.case_id=p_case AND c.party_id=g.party_id AND c.engagement_id=g.engagement_id
 JOIN client_parties p ON p.tenant_id=c.tenant_id AND p.party_id=c.party_id
 JOIN service_engagements e ON e.tenant_id=c.tenant_id AND e.engagement_id=c.engagement_id
 WHERE g.tenant_id=app_ctx_tenant() AND NOT g.is_revoked AND e.status IN ('PENDING_ONBOARDING','ACTIVE')
 AND g.scope_permissions && ARRAY['VIEW','SUBMIT_ONBOARDING','EDIT_ONBOARDING']
 AND (a->>'actor_type'='STAFF' OR g.user_id=app_ctx_user())
 ) u;
 RETURN result;
END $$;

CREATE FUNCTION public.app_list_workspace_activities() RETURNS JSONB
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT COALESCE(jsonb_agg(to_jsonb(x) ORDER BY x.created_at DESC,x.activity_id),'[]'::jsonb) FROM (
 SELECT w.activity_id,w.case_id,w.kind,w.title,w.recipient_user_id,w.created_by,w.due_date,w.starts_at,w.ends_at,w.status,w.revision,w.created_at,
 p.display_name AS client_name,
 CASE WHEN w.kind='Appointment' AND w.ends_at<=now() AND w.status='Requested' THEN 'Expired'
 WHEN w.kind='Appointment' AND w.ends_at<=now() AND w.status='Confirmed' THEN 'Past' ELSE w.status END AS display_status
 FROM auth.workspace_activities w JOIN onboarding_cases c ON c.tenant_id=w.tenant_id AND c.case_id=w.case_id
 JOIN client_parties p ON p.tenant_id=c.tenant_id AND p.party_id=c.party_id
 WHERE w.tenant_id=app_ctx_tenant() AND auth.is_context_user_active()
 AND (w.recipient_user_id=app_ctx_user() OR (w.created_by=app_ctx_user() AND w.kind<>'Notification'))
 AND app_activity_case_visible(w.case_id)
 ) x;
$$;

-- Internal notification insertion; caller cannot supply a link or bypass case access.
CREATE FUNCTION public.app_activity_notify(p_case VARCHAR,p_user VARCHAR,p_title TEXT) RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 INSERT INTO auth.workspace_activities(tenant_id,activity_id,case_id,kind,title,recipient_user_id,created_by,status)
 VALUES(app_ctx_tenant(),'act_'||replace(gen_random_uuid()::text,'-',''),p_case,'Notification',left(p_title,180),p_user,app_ctx_user(),'Unread');
END $$;

CREATE FUNCTION public.cmd_create_workspace_activity(p_case VARCHAR,p_kind TEXT,p_title TEXT,p_recipient VARCHAR,p_due DATE,p_start TIMESTAMPTZ,p_end TIMESTAMPTZ) RETURNS JSONB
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
 IF p_recipient<>app_ctx_user() THEN PERFORM app_activity_notify(p_case,p_recipient,p_kind||': '||btrim(p_title)); END IF;
 RETURN jsonb_build_object('activity_id',id,'revision',1);
END $$;

CREATE FUNCTION public.cmd_update_workspace_activity(p_id VARCHAR,p_revision INT,p_action TEXT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE w auth.workspace_activities; next_status TEXT;
BEGIN
 IF app_ctx_user() IS NULL OR app_ctx_tenant() IS NULL THEN RAISE EXCEPTION 'NO_REQUEST_CONTEXT' USING ERRCODE='42501'; END IF;
 SELECT * INTO w FROM auth.workspace_activities WHERE tenant_id=app_ctx_tenant() AND activity_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 PERFORM app_authorize_case_access(w.case_id,'VIEW');
 IF NOT(w.recipient_user_id=app_ctx_user() OR (w.created_by=app_ctx_user() AND w.kind<>'Notification')) THEN
  RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501';
 END IF;
 IF p_revision IS NULL OR p_revision<>w.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF w.kind='Task' AND w.status='Open' THEN
  IF p_action='Complete' AND w.recipient_user_id=app_ctx_user() THEN next_status:='Completed';
  ELSIF p_action='Cancel' AND w.created_by=app_ctx_user() THEN next_status:='Cancelled'; END IF;
 ELSIF w.kind='Notification' AND w.recipient_user_id=app_ctx_user() AND w.status='Unread' AND p_action='Read' THEN next_status:='Read';
 ELSIF w.kind='Appointment' AND w.ends_at>now() AND w.status IN ('Requested','Confirmed') THEN
  IF p_action='Accept' AND w.status='Requested' AND w.recipient_user_id=app_ctx_user() AND w.starts_at>now() THEN next_status:='Confirmed';
  ELSIF p_action='Cancel' AND w.starts_at>now() THEN next_status:='Cancelled'; END IF;
 END IF;
 IF next_status IS NULL THEN RAISE EXCEPTION 'INVALID_INPUT: action is not permitted in the current state'; END IF;
 UPDATE auth.workspace_activities SET status=next_status,revision=revision+1,updated_at=now() WHERE tenant_id=w.tenant_id AND activity_id=w.activity_id;
 INSERT INTO auth.workspace_activity_events(tenant_id,activity_id,actor_user_id,event_type,revision) VALUES(w.tenant_id,w.activity_id,app_ctx_user(),next_status,w.revision+1);
 IF w.kind<>'Notification' THEN
  PERFORM app_activity_notify(w.case_id,CASE WHEN app_ctx_user()=w.created_by THEN w.recipient_user_id ELSE w.created_by END,next_status||': '||w.title);
 END IF;
 RETURN jsonb_build_object('activity_id',w.activity_id,'revision',w.revision+1,'status',next_status);
END $$;

ALTER FUNCTION public.app_activity_case_visible(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_activity_case_visible(VARCHAR) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.app_activity_recipients(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_activity_recipients(VARCHAR) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.app_list_workspace_activities() OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_list_workspace_activities() FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.app_activity_notify(VARCHAR,VARCHAR,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_activity_notify(VARCHAR,VARCHAR,TEXT) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.cmd_create_workspace_activity(VARCHAR,TEXT,TEXT,VARCHAR,DATE,TIMESTAMPTZ,TIMESTAMPTZ) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_create_workspace_activity(VARCHAR,TEXT,TEXT,VARCHAR,DATE,TIMESTAMPTZ,TIMESTAMPTZ) FROM PUBLIC,brades_app_user,brades_auth_user;

ALTER FUNCTION public.cmd_update_workspace_activity(VARCHAR,INT,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_update_workspace_activity(VARCHAR,INT,TEXT) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.app_activity_recipients(VARCHAR) TO brades_app_user;
GRANT EXECUTE ON FUNCTION public.app_list_workspace_activities() TO brades_app_user;
GRANT EXECUTE ON FUNCTION public.cmd_create_workspace_activity(VARCHAR,TEXT,TEXT,VARCHAR,DATE,TIMESTAMPTZ,TIMESTAMPTZ) TO brades_app_user;
GRANT EXECUTE ON FUNCTION public.cmd_update_workspace_activity(VARCHAR,INT,TEXT) TO brades_app_user;
