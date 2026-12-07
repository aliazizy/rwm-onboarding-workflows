-- Formal review assignments, immutable client-visible history, and independent sign-off.
ALTER TABLE public.onboarding_cases ADD COLUMN compliance_assignee_id VARCHAR(36);
ALTER TABLE public.onboarding_cases ADD COLUMN prepared_by_membership_id VARCHAR(36);
ALTER TABLE public.onboarding_cases ADD CONSTRAINT case_preparer_fk FOREIGN KEY(tenant_id,prepared_by_membership_id)
 REFERENCES public.staff_memberships(tenant_id,membership_id);
UPDATE public.onboarding_cases SET prepared_by_membership_id=assigned_operator_id;
CREATE FUNCTION public.app_stamp_case_preparer() RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 SELECT membership_id INTO NEW.prepared_by_membership_id FROM staff_memberships
 WHERE tenant_id=NEW.tenant_id AND user_id=app_ctx_user() AND is_active;
 RETURN NEW;
END $$;
ALTER FUNCTION public.app_stamp_case_preparer() OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_stamp_case_preparer() FROM PUBLIC,brades_app_user;
CREATE TRIGGER stamp_case_preparer BEFORE INSERT ON public.onboarding_cases FOR EACH ROW EXECUTE FUNCTION public.app_stamp_case_preparer();

ALTER TABLE public.onboarding_cases ADD CONSTRAINT case_compliance_assignee_fk
 FOREIGN KEY (tenant_id, compliance_assignee_id) REFERENCES public.staff_memberships(tenant_id,membership_id);

CREATE TABLE auth.case_review_events (
 tenant_id VARCHAR(36) NOT NULL, event_id VARCHAR(36) NOT NULL, case_id VARCHAR(36) NOT NULL,
 event_type VARCHAR(32) NOT NULL CHECK(event_type IN ('Submitted','Assigned','ReviewStarted','ChangesRequested','Resubmitted','Approved')),
 actor_id VARCHAR(36) NOT NULL, reviewer_id VARCHAR(36), compliance_id VARCHAR(36),
 reason TEXT NOT NULL DEFAULT '' CHECK(length(reason)<=2000), case_revision INT NOT NULL,
 snapshot_hash VARCHAR(64), created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant_id,event_id),
 FOREIGN KEY(tenant_id,case_id) REFERENCES public.onboarding_cases(tenant_id,case_id),
 FOREIGN KEY(tenant_id,reviewer_id) REFERENCES public.staff_memberships(tenant_id,membership_id),
 FOREIGN KEY(tenant_id,compliance_id) REFERENCES public.staff_memberships(tenant_id,membership_id)
);
ALTER TABLE auth.case_review_events OWNER TO brades_schema_owner;
ALTER TABLE auth.case_review_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.case_review_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth.case_review_events FOR ALL TO brades_command_owner
 USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
REVOKE ALL ON auth.case_review_events FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT SELECT,INSERT ON auth.case_review_events TO brades_command_owner;

ALTER FUNCTION public.app_authorize_case_access(VARCHAR,VARCHAR) RENAME TO app_authorize_case_access_v9;
REVOKE ALL ON FUNCTION public.app_authorize_case_access_v9(VARCHAR,VARCHAR) FROM PUBLIC,brades_app_user;
CREATE FUNCTION public.app_authorize_case_access(p_case_id VARCHAR,p_action VARCHAR DEFAULT 'VIEW')
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE a JSONB; c onboarding_cases; m staff_memberships;
BEGIN
 a:=app_authorize_case_access_v9(p_case_id,CASE WHEN p_action IN ('ASSIGN_REVIEW','REQUEST_CHANGES') THEN 'VIEW' ELSE p_action END);
 SELECT * INTO c FROM onboarding_cases WHERE tenant_id=app_ctx_tenant() AND case_id=p_case_id;
 IF p_action IN ('ASSIGN_REVIEW','REQUEST_CHANGES','BEGIN_REVIEW','APPROVE') THEN
  m:=app_require_staff(NULL);
  IF p_action='ASSIGN_REVIEW' AND NOT(m.roles && ARRAY['CaseManager','TenantAdmin']) THEN
   RAISE EXCEPTION 'NOT_AUTHORIZED: a case manager or administrator must assign review' USING ERRCODE='42501';
  ELSIF p_action='BEGIN_REVIEW' AND m.membership_id IS DISTINCT FROM c.review_started_by THEN
   RAISE EXCEPTION 'NOT_AUTHORIZED: only the assigned reviewer can begin review' USING ERRCODE='42501';
  ELSIF p_action='REQUEST_CHANGES' AND NOT(
    (m.membership_id=c.review_started_by AND m.roles && ARRAY['AdviserOperator','CaseManager']) OR
    (m.membership_id=c.compliance_assignee_id AND m.roles && ARRAY['ComplianceOfficer'])) THEN
   RAISE EXCEPTION 'NOT_AUTHORIZED: only the designated reviewer or compliance officer can request corrections' USING ERRCODE='42501';
  ELSIF p_action='APPROVE' THEN
   IF m.membership_id IS DISTINCT FROM c.compliance_assignee_id THEN
    RAISE EXCEPTION 'NOT_AUTHORIZED: only the designated compliance officer can approve' USING ERRCODE='42501';
   END IF;
   IF m.membership_id IS NOT DISTINCT FROM c.prepared_by_membership_id OR EXISTS(SELECT 1 FROM auth.case_review_events e WHERE e.tenant_id=c.tenant_id AND e.case_id=c.case_id AND e.reviewer_id=m.membership_id)
    OR EXISTS(SELECT 1 FROM auth.case_document_reviews d WHERE d.tenant_id=c.tenant_id AND d.case_id=c.case_id AND d.reviewer_membership_id=m.membership_id)
    OR EXISTS(SELECT 1 FROM case_transition_audits t WHERE t.tenant_id=c.tenant_id AND t.case_id=c.case_id AND t.actor_id=m.membership_id
       AND t.trigger_action IN ('SAVE_INTAKE','ADD_PARTICIPANT','UPLOAD_DOCUMENT','SUBMIT','BEGIN_REVIEW')) THEN
    RAISE EXCEPTION 'SEPARATION_OF_DUTIES: a case preparer or previous reviewer cannot approve' USING ERRCODE='42501';
   END IF;
  END IF;
 END IF;
 RETURN a;
END $$;

CREATE FUNCTION public.app_record_review_event(p_case VARCHAR,p_type VARCHAR,p_actor VARCHAR,p_reason TEXT)
RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases;
BEGIN
 c:=app_lock_case(p_case);
 INSERT INTO auth.case_review_events(tenant_id,event_id,case_id,event_type,actor_id,reviewer_id,compliance_id,reason,case_revision,snapshot_hash)
 VALUES(c.tenant_id,'rve_'||replace(gen_random_uuid()::text,'-',''),p_case,p_type,p_actor,c.review_started_by,c.compliance_assignee_id,COALESCE(p_reason,''),c.case_revision,c.snapshot_hash);
END $$;

CREATE FUNCTION public.cmd_assign_case_review(p_case VARCHAR,p_revision INT,p_reviewer VARCHAR,p_compliance VARCHAR)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; a JSONB; reviewer staff_memberships; compliance staff_memberships;
BEGIN
 c:=app_lock_case(p_case); a:=app_authorize_case_access(p_case,'ASSIGN_REVIEW');
 IF c.case_state NOT IN ('Submitted','UnderReview') THEN RAISE EXCEPTION 'INVALID_CASE_STATE: assign submitted cases only'; END IF;
 IF p_revision IS NULL OR p_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 SELECT * INTO reviewer FROM staff_memberships WHERE tenant_id=c.tenant_id AND membership_id=p_reviewer AND is_active;
 IF NOT FOUND OR NOT(reviewer.roles && ARRAY['AdviserOperator','CaseManager']) THEN RAISE EXCEPTION 'INVALID_INPUT: choose an active reviewer in this tenant'; END IF;
 SELECT * INTO compliance FROM staff_memberships WHERE tenant_id=c.tenant_id AND membership_id=p_compliance AND is_active;
 IF NOT FOUND OR NOT(compliance.roles && ARRAY['ComplianceOfficer']) THEN RAISE EXCEPTION 'INVALID_INPUT: choose an active compliance officer in this tenant'; END IF;
 IF reviewer.membership_id=compliance.membership_id OR compliance.membership_id IS NOT DISTINCT FROM c.assigned_operator_id OR compliance.membership_id IS NOT DISTINCT FROM c.prepared_by_membership_id
  OR EXISTS(SELECT 1 FROM auth.case_review_events e WHERE e.tenant_id=c.tenant_id AND e.case_id=c.case_id AND e.reviewer_id=compliance.membership_id)
  OR EXISTS(SELECT 1 FROM auth.case_document_reviews d WHERE d.tenant_id=c.tenant_id AND d.case_id=c.case_id AND d.reviewer_membership_id=compliance.membership_id) THEN
  RAISE EXCEPTION 'SEPARATION_OF_DUTIES: choose independent review and compliance staff' USING ERRCODE='42501';
 END IF;
 UPDATE onboarding_cases SET review_started_by=p_reviewer,compliance_assignee_id=p_compliance,
  case_state='Submitted',case_revision=case_revision+1,snapshot_hash=NULL,under_review_at=NULL,updated_at=now()
 WHERE tenant_id=c.tenant_id AND case_id=p_case;
 PERFORM app_record_review_event(p_case,'Assigned',a->>'actor_id','Review and compliance responsibilities assigned.');
 PERFORM append_case_audit(c.tenant_id,p_case,c.case_state,'Submitted','ASSIGN_REVIEW',a->>'actor_id',jsonb_build_object('reviewer_id',p_reviewer,'compliance_id',p_compliance));
 RETURN jsonb_build_object('state','Submitted','revision',c.case_revision+1);
END $$;

-- Wrap the mature submission validation rather than duplicate its pinned-schema rules.
ALTER FUNCTION public.cmd_submit_case(VARCHAR,INT) RENAME TO cmd_submit_case_v9;
REVOKE ALL ON FUNCTION public.cmd_submit_case_v9(VARCHAR,INT) FROM PUBLIC,brades_app_user;
CREATE FUNCTION public.cmd_submit_case(p_case_id VARCHAR,p_expected_revision INT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; result JSONB; a JSONB;
BEGIN
 c:=app_lock_case(p_case_id); a:=app_authorize_case_access(p_case_id,'SUBMIT');
 IF c.case_state='ChangesRequested' THEN RAISE EXCEPTION 'INVALID_INPUT: use resubmission with a correction response'; END IF;
 result:=cmd_submit_case_v9(p_case_id,p_expected_revision);
 PERFORM app_record_review_event(p_case_id,'Submitted',a->>'actor_id','Submitted for formal review.');
 RETURN result;
END $$;
CREATE FUNCTION public.cmd_resubmit_case(p_case VARCHAR,p_revision INT,p_response TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; a JSONB; result JSONB;
BEGIN
 c:=app_lock_case(p_case); a:=app_authorize_case_access(p_case,'SUBMIT');
 IF c.case_state<>'ChangesRequested' THEN RAISE EXCEPTION 'INVALID_CASE_STATE: no corrections are awaiting resubmission'; END IF;
 IF p_response IS NULL OR length(regexp_replace(p_response,'[[:space:]]','','g'))=0 OR length(p_response)>2000 THEN RAISE EXCEPTION 'INVALID_INPUT: explain how the corrections were addressed (maximum 2000 characters)'; END IF;
 result:=cmd_submit_case_v9(p_case,p_revision);
 PERFORM app_record_review_event(p_case,'Resubmitted',a->>'actor_id',btrim(p_response));
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION public.cmd_begin_review(p_case_id VARCHAR,p_expected_revision INT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; a JSONB; h VARCHAR;
BEGIN
 PERFORM app_require_staff(NULL);
 c:=app_lock_case(p_case_id); a:=app_authorize_case_access(p_case_id,'BEGIN_REVIEW');
 IF c.case_state<>'Submitted' OR c.compliance_assignee_id IS NULL THEN RAISE EXCEPTION 'INVALID_CASE_STATE: submitted case with review assignments required'; END IF;
 IF p_expected_revision IS NULL OR p_expected_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 h:=compute_case_snapshot(c.tenant_id,p_case_id);
 UPDATE onboarding_cases SET case_state='UnderReview',case_revision=case_revision+1,snapshot_hash=h,under_review_at=now(),updated_at=now()
 WHERE tenant_id=c.tenant_id AND case_id=p_case_id;
 PERFORM app_record_review_event(p_case_id,'ReviewStarted',a->>'actor_id','Formal review started against the current evidence snapshot.');
 PERFORM append_case_audit(c.tenant_id,p_case_id,'Submitted','UnderReview','BEGIN_REVIEW',a->>'actor_id',jsonb_build_object('snapshot_hash',h));
 RETURN jsonb_build_object('state','UnderReview','revision',c.case_revision+1,'snapshot_hash',h);
END $$;
CREATE FUNCTION public.cmd_request_case_changes(p_case VARCHAR,p_revision INT,p_reason TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; a JSONB;
BEGIN
 c:=app_lock_case(p_case); a:=app_authorize_case_access(p_case,'REQUEST_CHANGES');
 IF c.case_state<>'UnderReview' THEN RAISE EXCEPTION 'INVALID_CASE_STATE: corrections require an active formal review'; END IF;
 IF p_revision IS NULL OR p_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF p_reason IS NULL OR length(regexp_replace(p_reason,'[[:space:]]','','g'))=0 OR length(p_reason)>2000 THEN RAISE EXCEPTION 'INVALID_INPUT: provide a client-visible correction reason (maximum 2000 characters)'; END IF;
 UPDATE onboarding_cases SET case_state='ChangesRequested',case_revision=case_revision+1,snapshot_hash=NULL,under_review_at=NULL,updated_at=now()
 WHERE tenant_id=c.tenant_id AND case_id=p_case;
 PERFORM app_record_review_event(p_case,'ChangesRequested',a->>'actor_id',btrim(p_reason));
 PERFORM append_case_audit(c.tenant_id,p_case,'UnderReview','ChangesRequested','REQUEST_CHANGES',a->>'actor_id',jsonb_build_object('reason',p_reason));
 RETURN jsonb_build_object('state','ChangesRequested','revision',c.case_revision+1);
END $$;

ALTER FUNCTION public.cmd_approve_case(VARCHAR,INT,VARCHAR,TEXT) RENAME TO cmd_approve_case_v9;
REVOKE ALL ON FUNCTION public.cmd_approve_case_v9(VARCHAR,INT,VARCHAR,TEXT) FROM PUBLIC,brades_app_user;
CREATE FUNCTION public.cmd_approve_case(p_case_id VARCHAR,p_expected_revision INT,p_expected_snapshot_hash VARCHAR,p_notes TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE a JSONB; result JSONB;
BEGIN
 PERFORM app_lock_case(p_case_id); a:=app_authorize_case_access(p_case_id,'APPROVE');
 IF p_notes IS NULL OR length(regexp_replace(p_notes,'[[:space:]]','','g'))=0 OR length(p_notes)>2000 THEN RAISE EXCEPTION 'INVALID_INPUT: provide client-visible compliance sign-off notes'; END IF;
 result:=cmd_approve_case_v9(p_case_id,p_expected_revision,p_expected_snapshot_hash,p_notes);
 PERFORM app_record_review_event(p_case_id,'Approved',a->>'actor_id',btrim(p_notes));
 RETURN result||jsonb_build_object('state','Approved','engagement_status','ACTIVE');
END $$;

CREATE FUNCTION public.app_case_review_detail(p_case VARCHAR)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; result JSONB; actions TEXT[]:=ARRAY[]::TEXT[]; action TEXT;
BEGIN
 PERFORM app_authorize_case_access(p_case,'VIEW');
 SELECT * INTO c FROM onboarding_cases WHERE tenant_id=app_ctx_tenant() AND case_id=p_case;
 FOREACH action IN ARRAY ARRAY['ASSIGN_REVIEW','BEGIN_REVIEW','REQUEST_CHANGES','APPROVE','SUBMIT'] LOOP
  BEGIN
   PERFORM app_authorize_case_access(p_case,action); actions:=array_append(actions,action);
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
 END LOOP;
 SELECT jsonb_build_object('case_id',p_case,'state',c.case_state,'revision',c.case_revision,'snapshot_hash',c.snapshot_hash,
 'reviewer_id',c.review_started_by,'compliance_id',c.compliance_assignee_id,'is_intake_only',c.is_intake_only,
 'reviewer_name',(SELECT full_name FROM staff_memberships WHERE tenant_id=c.tenant_id AND membership_id=c.review_started_by),'compliance_name',(SELECT full_name FROM staff_memberships WHERE tenant_id=c.tenant_id AND membership_id=c.compliance_assignee_id),'approval_missing',to_jsonb(case_missing_requirements(c.tenant_id,c.case_id,'APPROVE')),'engagement_status',(SELECT status FROM service_engagements WHERE tenant_id=c.tenant_id AND engagement_id=c.engagement_id),
 'allowed_actions',to_jsonb(actions),'history',COALESCE((SELECT jsonb_agg(jsonb_build_object('event_id',e.event_id,'event_type',e.event_type,'reason',e.reason,
 'revision',e.case_revision,'created_at',e.created_at,'actor_name',COALESCE(s.full_name,'Client'),'reviewer_id',e.reviewer_id,'compliance_id',e.compliance_id)
 ORDER BY e.created_at,e.event_id) FROM auth.case_review_events e LEFT JOIN staff_memberships s ON s.tenant_id=e.tenant_id AND s.membership_id=e.actor_id
 WHERE e.tenant_id=c.tenant_id AND e.case_id=p_case),'[]'::JSONB),
 'staff',CASE WHEN 'ASSIGN_REVIEW'=ANY(actions) THEN COALESCE((SELECT jsonb_agg(jsonb_build_object('membership_id',s.membership_id,'name',s.full_name,'roles',s.roles))
 FROM staff_memberships s WHERE s.tenant_id=c.tenant_id AND s.is_active AND s.roles && ARRAY['AdviserOperator','CaseManager','ComplianceOfficer']),'[]'::JSONB) ELSE '[]'::JSONB END) INTO result;
 RETURN result;
END $$;

ALTER FUNCTION public.app_authorize_case_access(VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_authorize_case_access(VARCHAR,VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_authorize_case_access(VARCHAR,VARCHAR) TO brades_app_user;

ALTER FUNCTION public.app_record_review_event(VARCHAR,VARCHAR,VARCHAR,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_record_review_event(VARCHAR,VARCHAR,VARCHAR,TEXT) FROM PUBLIC;

ALTER FUNCTION public.cmd_assign_case_review(VARCHAR,INT,VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_assign_case_review(VARCHAR,INT,VARCHAR,VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_assign_case_review(VARCHAR,INT,VARCHAR,VARCHAR) TO brades_app_user;

ALTER FUNCTION public.cmd_submit_case(VARCHAR,INT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_submit_case(VARCHAR,INT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_submit_case(VARCHAR,INT) TO brades_app_user;

ALTER FUNCTION public.cmd_resubmit_case(VARCHAR,INT,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_resubmit_case(VARCHAR,INT,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_resubmit_case(VARCHAR,INT,TEXT) TO brades_app_user;

ALTER FUNCTION public.cmd_begin_review(VARCHAR,INT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_begin_review(VARCHAR,INT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_begin_review(VARCHAR,INT) TO brades_app_user;

ALTER FUNCTION public.cmd_request_case_changes(VARCHAR,INT,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_request_case_changes(VARCHAR,INT,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_request_case_changes(VARCHAR,INT,TEXT) TO brades_app_user;

ALTER FUNCTION public.cmd_approve_case(VARCHAR,INT,VARCHAR,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_approve_case(VARCHAR,INT,VARCHAR,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_approve_case(VARCHAR,INT,VARCHAR,TEXT) TO brades_app_user;

ALTER FUNCTION public.app_case_review_detail(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_case_review_detail(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_case_review_detail(VARCHAR) TO brades_app_user;
