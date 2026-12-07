-- Illustrative onboarding investment proposals; no trading or approval authority.
CREATE TABLE auth.investment_proposals (
 tenant_id VARCHAR(36) NOT NULL, proposal_id VARCHAR(36) NOT NULL,
 case_id VARCHAR(36) NOT NULL, created_by VARCHAR(36) NOT NULL,
 status TEXT NOT NULL DEFAULT 'Draft' CHECK(status IN ('Draft','Shared','Withdrawn')),
 revision INT NOT NULL DEFAULT 1 CHECK(revision>0), source_case_revision INT NOT NULL,
 plan JSONB NOT NULL CHECK(jsonb_typeof(plan)='object'),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), shared_at TIMESTAMPTZ,
 PRIMARY KEY(tenant_id,proposal_id), FOREIGN KEY(tenant_id,case_id) REFERENCES public.onboarding_cases(tenant_id,case_id)
);
CREATE TABLE auth.investment_proposal_events (
 tenant_id VARCHAR(36) NOT NULL, event_id UUID NOT NULL DEFAULT gen_random_uuid(),
 proposal_id VARCHAR(36) NOT NULL, actor_user_id VARCHAR(36) NOT NULL,
 revision INT NOT NULL, event_type TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,event_id), FOREIGN KEY(tenant_id,proposal_id) REFERENCES auth.investment_proposals(tenant_id,proposal_id)
);
ALTER TABLE auth.investment_proposals OWNER TO brades_schema_owner;
ALTER TABLE auth.investment_proposal_events OWNER TO brades_schema_owner;
ALTER TABLE auth.investment_proposals ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.investment_proposals FORCE ROW LEVEL SECURITY;
ALTER TABLE auth.investment_proposal_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth.investment_proposal_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth.investment_proposals TO brades_command_owner USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
CREATE POLICY tenant_isolation ON auth.investment_proposal_events TO brades_command_owner USING(tenant_id=public.app_ctx_tenant()) WITH CHECK(tenant_id=public.app_ctx_tenant());
REVOKE ALL ON auth.investment_proposals,auth.investment_proposal_events FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT SELECT,INSERT,UPDATE ON auth.investment_proposals TO brades_command_owner;
GRANT SELECT,INSERT ON auth.investment_proposal_events TO brades_command_owner;

CREATE FUNCTION public.app_investment_proposals(p_case VARCHAR) RETURNS JSONB
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE a JSONB; result JSONB;
BEGIN
 a:=app_authorize_case_access(p_case,'VIEW');
 SELECT COALESCE(jsonb_agg(to_jsonb(p) - 'tenant_id' ORDER BY p.created_at DESC,p.proposal_id),'[]'::jsonb) INTO result
 FROM auth.investment_proposals p WHERE p.tenant_id=app_ctx_tenant() AND p.case_id=p_case
 AND (a->>'actor_type'='STAFF' OR p.status IN ('Shared','Withdrawn'));
 RETURN result;
END $$;

CREATE FUNCTION public.cmd_save_investment_proposal(p_case VARCHAR,p_id VARCHAR,p_revision INT,p_case_revision INT,p_plan JSONB) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; p auth.investment_proposals; id VARCHAR; rev INT; n NUMERIC;
BEGIN
 PERFORM app_authorize_case_access(p_case,'VIEW');
 IF NOT app_meeting_adviser(p_case) THEN RAISE EXCEPTION 'NOT_AUTHORIZED: assigned adviser required' USING ERRCODE='42501'; END IF;
 SELECT * INTO c FROM onboarding_cases WHERE tenant_id=app_ctx_tenant() AND case_id=p_case FOR UPDATE;
 IF p_case_revision IS NULL OR p_case_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF c.case_state IN ('Rejected','Withdrawn','Closed') THEN RAISE EXCEPTION 'INVALID_INPUT: closed cases cannot be planned'; END IF;
 IF jsonb_typeof(p_plan) IS DISTINCT FROM 'object' OR p_plan->>'title' IS NULL OR length(btrim(p_plan->>'title')) NOT BETWEEN 1 AND 180
 OR p_plan->>'goal' IS NULL OR length(btrim(p_plan->>'goal')) NOT BETWEEN 1 AND 2000
 OR p_plan->>'risk_profile' IS NULL OR p_plan->>'risk_profile' NOT IN ('Conservative','Moderate','Growth','Aggressive')
 OR p_plan->>'horizon_years' IS NULL OR (p_plan->>'horizon_years')::int NOT BETWEEN 1 AND 100
 OR p_plan->>'investment_amount' IS NULL OR (p_plan->>'investment_amount')::numeric NOT BETWEEN 1 AND 1000000000
 OR p_plan->>'monthly_contribution' IS NULL OR (p_plan->>'monthly_contribution')::numeric NOT BETWEEN 0 AND 1000000
 OR p_plan->>'liquidity_reserve' IS NULL OR (p_plan->>'liquidity_reserve')::numeric NOT BETWEEN 0 AND 1000000000
 OR p_plan->>'rationale' IS NULL OR length(btrim(p_plan->>'rationale')) NOT BETWEEN 1 AND 4000
 OR jsonb_typeof(p_plan->'allocation') IS DISTINCT FROM 'object'
 OR NOT (p_plan->'allocation' ?& ARRAY['equities','bonds','cash','alternatives'])
 THEN RAISE EXCEPTION 'INVALID_INPUT: complete the illustrative plan and rationale'; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_each_text(p_plan->'allocation') x WHERE x.key NOT IN ('equities','bonds','cash','alternatives') OR x.value IS NULL OR x.value::numeric NOT BETWEEN 0 AND 100)
 THEN RAISE EXCEPTION 'INVALID_INPUT: invalid allocation'; END IF;
 SELECT sum(value::numeric) INTO n FROM jsonb_each_text(p_plan->'allocation');
 IF n IS DISTINCT FROM 100 THEN RAISE EXCEPTION 'INVALID_INPUT: allocation must total 100 percent'; END IF;
 IF p_id IS NULL THEN
  IF p_revision<>0 OR p_revision IS NULL THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
  id:='ipl_'||replace(gen_random_uuid()::text,'-','');rev:=1;
  INSERT INTO auth.investment_proposals(tenant_id,proposal_id,case_id,created_by,source_case_revision,plan)
  VALUES(app_ctx_tenant(),id,p_case,app_ctx_user(),c.case_revision,p_plan||jsonb_build_object('illustrative',true,'currency','GBP'));
 ELSE
  SELECT * INTO p FROM auth.investment_proposals WHERE tenant_id=app_ctx_tenant() AND proposal_id=p_id AND case_id=p_case FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
  IF p_revision IS NULL OR p_revision<>p.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
  IF p.status<>'Draft' THEN RAISE EXCEPTION 'INVALID_INPUT: shared proposals are immutable; create a new draft'; END IF;
  id:=p.proposal_id;rev:=p.revision+1;
  UPDATE auth.investment_proposals SET plan=p_plan||jsonb_build_object('illustrative',true,'currency','GBP'),source_case_revision=c.case_revision,revision=rev,updated_at=now()
  WHERE tenant_id=p.tenant_id AND proposal_id=id;
 END IF;
 INSERT INTO auth.investment_proposal_events(tenant_id,proposal_id,actor_user_id,revision,event_type) VALUES(app_ctx_tenant(),id,app_ctx_user(),rev,'DraftSaved');
 RETURN jsonb_build_object('proposal_id',id,'revision',rev);
END $$;

CREATE FUNCTION public.cmd_publish_investment_proposal(p_case VARCHAR,p_id VARCHAR,p_revision INT,p_action TEXT,p_reviewed BOOLEAN) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; p auth.investment_proposals; user_id VARCHAR; next_status TEXT;
BEGIN
 PERFORM app_authorize_case_access(p_case,'VIEW');
 IF NOT app_meeting_adviser(p_case) THEN RAISE EXCEPTION 'NOT_AUTHORIZED' USING ERRCODE='42501'; END IF;
 SELECT * INTO c FROM onboarding_cases WHERE tenant_id=app_ctx_tenant() AND case_id=p_case FOR UPDATE;
 SELECT * INTO p FROM auth.investment_proposals WHERE tenant_id=app_ctx_tenant() AND proposal_id=p_id AND case_id=p_case FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CASE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
 IF p_revision IS NULL OR p_revision<>p.revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF p_action='Share' AND p.status='Draft' AND p_reviewed IS TRUE AND c.case_state NOT IN ('Rejected','Withdrawn','Closed') THEN
  IF p.source_case_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION: intake changed; review and save the proposal again'; END IF;
  next_status:='Shared';
 ELSIF p_action='Withdraw' AND p.status='Shared' THEN next_status:='Withdrawn';
 ELSE RAISE EXCEPTION 'INVALID_INPUT: review and confirm a valid proposal action'; END IF;
 UPDATE auth.investment_proposals SET status=next_status,revision=revision+1,updated_at=now(),shared_at=CASE WHEN next_status='Shared' THEN now() ELSE shared_at END
 WHERE tenant_id=p.tenant_id AND proposal_id=p.proposal_id;
 INSERT INTO auth.investment_proposal_events(tenant_id,proposal_id,actor_user_id,revision,event_type) VALUES(p.tenant_id,p.proposal_id,app_ctx_user(),p.revision+1,next_status);
 FOR user_id IN SELECT x->>'user_id' FROM jsonb_array_elements(app_activity_recipients(p_case)) x WHERE (x->>'staff')::boolean IS FALSE LOOP
  PERFORM app_activity_notify(p_case,user_id,CASE WHEN next_status='Shared' THEN 'Illustrative investment proposal available' ELSE 'Investment illustration withdrawn' END);
 END LOOP;
 RETURN jsonb_build_object('proposal_id',p.proposal_id,'revision',p.revision+1,'status',next_status);
END $$;

ALTER FUNCTION public.app_investment_proposals(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_investment_proposals(VARCHAR) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.app_investment_proposals(VARCHAR) TO brades_app_user;

ALTER FUNCTION public.cmd_save_investment_proposal(VARCHAR,VARCHAR,INT,INT,JSONB) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_save_investment_proposal(VARCHAR,VARCHAR,INT,INT,JSONB) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_save_investment_proposal(VARCHAR,VARCHAR,INT,INT,JSONB) TO brades_app_user;

ALTER FUNCTION public.cmd_publish_investment_proposal(VARCHAR,VARCHAR,INT,TEXT,BOOLEAN) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_publish_investment_proposal(VARCHAR,VARCHAR,INT,TEXT,BOOLEAN) FROM PUBLIC,brades_app_user,brades_auth_user;
GRANT EXECUTE ON FUNCTION public.cmd_publish_investment_proposal(VARCHAR,VARCHAR,INT,TEXT,BOOLEAN) TO brades_app_user;
