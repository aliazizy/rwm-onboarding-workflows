-- Normalize both legacy string requirements and typed workflow entries.
CREATE FUNCTION public.workflow_required_values(p_items JSONB,p_key TEXT) RETURNS SETOF TEXT
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT CASE jsonb_typeof(item) WHEN 'string' THEN item #>> '{}' ELSE item ->> p_key END
 FROM jsonb_array_elements(COALESCE(p_items,'[]'::jsonb)) item
 WHERE jsonb_typeof(item)='string' OR COALESCE((item ->> 'required')::boolean,TRUE)
$$;
CREATE FUNCTION public.intake_field_issue(p_def JSONB,p_value JSONB) RETURNS TEXT
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE t TEXT:=p_def->>'type'; v TEXT; n NUMERIC; d DATE;
BEGIN
 IF p_value IS NULL OR p_value='null'::jsonb OR (jsonb_typeof(p_value)='string' AND regexp_replace(p_value #>> '{}','[[:space:]]','','g')='') THEN
  IF COALESCE((p_def->>'required')::boolean,FALSE) THEN RETURN 'required'; END IF;
  RETURN NULL;
 END IF;
 v:=p_value #>> '{}';
 IF t IN ('string','email','date') THEN
  IF jsonb_typeof(p_value)<>'string' THEN RETURN 'type'; END IF;
  IF p_def ? 'min_length' AND length(regexp_replace(v,'^[[:space:]]+|[[:space:]]+$','','g'))<(p_def->>'min_length')::int THEN RETURN 'min_length'; END IF;
  IF p_def ? 'max_length' AND length(regexp_replace(v,'^[[:space:]]+|[[:space:]]+$','','g'))>(p_def->>'max_length')::int THEN RETURN 'max_length'; END IF;
  IF t='email' AND v !~ '^[^[:space:]@]+@[^[:space:]@]+\.[^[:space:]@]+$' THEN RETURN 'email'; END IF;
  IF t='date' THEN
   BEGIN d:=v::date; EXCEPTION WHEN OTHERS THEN RETURN 'date'; END;
   IF to_char(d,'YYYY-MM-DD')<>v THEN RETURN 'date'; END IF;
   IF p_def->>'field_key'='date_of_birth' AND age(CURRENT_DATE,d)<INTERVAL '18 years' THEN RETURN 'age'; END IF;
  END IF;
 ELSIF t IN ('number','integer') THEN
  IF jsonb_typeof(p_value)<>'number' THEN RETURN 'type'; END IF;
  n:=v::numeric;
  IF t='integer' AND n<>trunc(n) THEN RETURN 'integer'; END IF;
  IF p_def ? 'min' AND n<(p_def->>'min')::numeric THEN RETURN 'min'; END IF;
  IF p_def ? 'max' AND n>(p_def->>'max')::numeric THEN RETURN 'max'; END IF;
 ELSIF t='boolean' THEN
  IF jsonb_typeof(p_value)<>'boolean' THEN RETURN 'type'; END IF;
 ELSE RETURN 'unsupported_type';
 END IF;
 IF p_def ? 'options' AND NOT ((p_def->'options') @> jsonb_build_array(p_value)) THEN RETURN 'option'; END IF;
 RETURN NULL;
END $$;
CREATE FUNCTION case_requirements_base(p_tenant_id VARCHAR, p_case_id VARCHAR, p_stage VARCHAR) RETURNS TEXT[]
LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_case onboarding_cases;
    v_wv workflow_versions;
    v_missing TEXT[] := ARRAY[]::TEXT[];
    r RECORD;
BEGIN
    IF p_stage IS NULL OR p_stage NOT IN ('SUBMIT', 'APPROVE') THEN
        RAISE EXCEPTION 'INVALID_INPUT: unknown stage %', p_stage;
    END IF;

    SELECT * INTO v_case FROM onboarding_cases WHERE tenant_id = p_tenant_id AND case_id = p_case_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', p_case_id;
    END IF;

    SELECT * INTO v_wv FROM workflow_versions
     WHERE tenant_id = p_tenant_id AND workflow_id = v_case.workflow_id AND version_number = v_case.workflow_version;

    -- 1. Every party participant whose role requires KYC must be on the case.
    FOR r IN
        SELECT pp.participant_id
          FROM party_participants pp
         WHERE pp.tenant_id = p_tenant_id
           AND pp.party_id = v_case.party_id
           AND pp.role_type IN (SELECT jsonb_array_elements_text(
                   COALESCE(v_wv.approval_policy -> 'kyc_participant_roles', '[]'::jsonb)))
           AND NOT EXISTS (SELECT 1 FROM case_participants cp
                            WHERE cp.tenant_id = p_tenant_id AND cp.case_id = p_case_id
                              AND cp.participant_id = pp.participant_id AND cp.is_required_kyc)
         ORDER BY pp.participant_id
    LOOP
        v_missing := array_append(v_missing, 'PARTICIPANT_NOT_ON_CASE:' || r.participant_id);
    END LOOP;

    IF NOT EXISTS (SELECT 1 FROM case_participants
                    WHERE tenant_id = p_tenant_id AND case_id = p_case_id AND is_required_kyc) THEN
        v_missing := array_append(v_missing, 'NO_KYC_PARTICIPANTS');
    END IF;

    -- 2. Every required check must exist for every KYC participant and be satisfied.
    FOR r IN
        SELECT cp.participant_id, req.check_type, vc.check_id, vc.status,
               COALESCE(t.override_allowed, FALSE) AS override_allowed,
               EXISTS (SELECT 1 FROM compliance_overrides o
                        WHERE o.tenant_id = p_tenant_id AND o.check_id = vc.check_id
                          AND o.override_status = 'Approved') AS has_approved_override
          FROM case_participants cp
          CROSS JOIN LATERAL workflow_required_values(v_wv.required_checks, 'check_type') AS req(check_type)
          LEFT JOIN verification_checks vc
                 ON vc.tenant_id = cp.tenant_id AND vc.case_id = cp.case_id
                AND vc.participant_id = cp.participant_id AND vc.check_type = req.check_type
          LEFT JOIN verification_check_types t ON t.check_type = req.check_type
         WHERE cp.tenant_id = p_tenant_id AND cp.case_id = p_case_id AND cp.is_required_kyc
         ORDER BY cp.participant_id, req.check_type
    LOOP
        IF r.check_id IS NULL THEN
            v_missing := array_append(v_missing, 'CHECK_MISSING:' || r.participant_id || ':' || r.check_type);
        ELSIF r.status = 'Passed' THEN
            NULL;
        ELSIF p_stage = 'SUBMIT' AND r.status = 'NeedsReview' THEN
            NULL;
        ELSIF p_stage = 'APPROVE' AND r.status = 'NeedsReview' AND r.override_allowed AND r.has_approved_override THEN
            NULL;
        ELSE
            v_missing := array_append(v_missing,
                'CHECK_NOT_SATISFIED:' || r.participant_id || ':' || r.check_type || ':' || r.status);
        END IF;
    END LOOP;

    -- 3. Required documents: a current (non-superseded) document per category.
    FOR r IN
        SELECT req.category
          FROM workflow_required_values(v_wv.required_documents, 'doc_category') AS req(category)
         WHERE NOT EXISTS (SELECT 1 FROM case_documents d
                            WHERE d.tenant_id = p_tenant_id AND d.case_id = p_case_id
                              AND d.doc_category = req.category AND NOT d.is_superseded)
         ORDER BY 1
    LOOP
        v_missing := array_append(v_missing, 'DOCUMENT_MISSING:' || r.category);
    END LOOP;

    -- 4. Each required signer must have signed the CURRENT version (matching hash).
    FOR r IN
        SELECT cp.participant_id, req.category
          FROM case_participants cp
          CROSS JOIN LATERAL jsonb_array_elements_text(
                COALESCE(v_wv.approval_policy -> 'signature_document_categories', '[]'::jsonb)) AS req(category)
         WHERE cp.tenant_id = p_tenant_id AND cp.case_id = p_case_id AND cp.is_required_signer
           AND NOT EXISTS (
               SELECT 1
                 FROM case_signatures s
                 JOIN case_documents d
                   ON d.tenant_id = s.tenant_id AND d.case_id = s.case_id AND d.document_id = s.document_id
                WHERE s.tenant_id = p_tenant_id AND s.case_id = p_case_id
                  AND s.participant_id = cp.participant_id
                  AND d.doc_category = req.category
                  AND NOT d.is_superseded
                  AND s.document_sha256 = d.sha256_hash)
         ORDER BY 1, 2
    LOOP
        v_missing := array_append(v_missing, 'SIGNATURE_MISSING:' || r.participant_id || ':' || r.category);
    END LOOP;

    -- 5. Required form fields, ignoring answers invalidated by a workflow migration.
    FOR r IN
        SELECT f.field_ref
          FROM jsonb_array_elements_text(COALESCE(v_wv.form_schema -> 'required_fields', '[]'::jsonb)) AS f(field_ref)
         WHERE NOT EXISTS (SELECT 1 FROM onboarding_responses o
                            WHERE o.tenant_id = p_tenant_id AND o.case_id = p_case_id
                              AND o.step_key || '.' || o.field_key = f.field_ref
                              AND NOT o.is_invalidated_by_migration)
         ORDER BY 1
    LOOP
        v_missing := array_append(v_missing, 'FIELD_MISSING:' || r.field_ref);
    END LOOP;

    RETURN v_missing;
END $$;

CREATE OR REPLACE FUNCTION public.case_missing_requirements(p_tenant_id VARCHAR,p_case_id VARCHAR,p_stage VARCHAR) RETURNS TEXT[]
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; w workflow_versions; missing TEXT[]; f RECORD; val JSONB; issue TEXT; x RECORD;
BEGIN
 missing:=case_requirements_base(p_tenant_id,p_case_id,p_stage);
 SELECT * INTO c FROM onboarding_cases WHERE tenant_id=p_tenant_id AND case_id=p_case_id;
 SELECT * INTO w FROM workflow_versions WHERE tenant_id=p_tenant_id AND workflow_id=c.workflow_id AND version_number=c.workflow_version;
 FOR f IN SELECT step->>'step_key' AS step_key, field->>'field_key' AS field_key, field AS def
   FROM jsonb_array_elements(COALESCE(w.form_schema->'steps','[]'::jsonb)) step,
        jsonb_array_elements(COALESCE(step->'fields','[]'::jsonb)) field
 LOOP
  SELECT field_value INTO val FROM onboarding_responses WHERE tenant_id=p_tenant_id AND case_id=p_case_id
    AND step_key=f.step_key AND field_key=f.field_key AND NOT is_invalidated_by_migration;
  issue:=intake_field_issue(f.def,val);
  IF issue IS NOT NULL THEN missing:=array_append(missing,'FIELD_INVALID:'||f.step_key||'.'||f.field_key||':'||issue); END IF;
 END LOOP;
 FOR x IN SELECT o.step_key||'.'||o.field_key AS ref FROM onboarding_responses o
   WHERE o.tenant_id=p_tenant_id AND o.case_id=p_case_id AND NOT o.is_invalidated_by_migration
     AND w.form_schema ? 'steps' AND NOT EXISTS (
      SELECT 1 FROM jsonb_array_elements(w.form_schema->'steps') step,
      jsonb_array_elements(COALESCE(step->'fields','[]'::jsonb)) field
      WHERE step->>'step_key'=o.step_key AND field->>'field_key'=o.field_key)
 LOOP missing:=array_append(missing,'FIELD_INVALID:'||x.ref||':unknown'); END LOOP;
 -- Legacy required_fields must contain a real, nonblank value, not just a row.
 FOR x IN SELECT req.ref FROM jsonb_array_elements_text(COALESCE(w.form_schema->'required_fields','[]'::jsonb)) req(ref)
   WHERE NOT EXISTS (SELECT 1 FROM onboarding_responses o WHERE o.tenant_id=p_tenant_id AND o.case_id=p_case_id
     AND o.step_key||'.'||o.field_key=req.ref AND NOT o.is_invalidated_by_migration
     AND o.field_value<>'null'::jsonb AND NOT (jsonb_typeof(o.field_value)='string' AND regexp_replace(o.field_value #>> '{}','[[:space:]]','','g')=''))
 LOOP missing:=array_append(missing,'FIELD_MISSING:'||x.ref); END LOOP;
 FOR x IN SELECT pp.participant_id FROM party_participants pp
  WHERE pp.tenant_id=p_tenant_id AND pp.party_id=c.party_id
   AND pp.role_type IN (SELECT jsonb_array_elements_text(COALESCE(w.approval_policy->'required_signer_roles','[]'::jsonb)))
   AND NOT EXISTS (SELECT 1 FROM case_participants cp WHERE cp.tenant_id=p_tenant_id AND cp.case_id=p_case_id
     AND cp.participant_id=pp.participant_id AND cp.is_required_signer)
 LOOP missing:=array_append(missing,'SIGNER_NOT_ON_CASE:'||x.participant_id); END LOOP;
 FOR x IN SELECT cp.participant_id FROM case_participants cp JOIN party_participants pp USING (tenant_id,party_id,participant_id)
   WHERE cp.tenant_id=p_tenant_id AND cp.case_id=p_case_id AND cp.is_required_signer AND NOT pp.has_signing_authority
 LOOP missing:=array_append(missing,'SIGNER_NOT_AUTHORIZED:'||x.participant_id); END LOOP;
 IF COALESCE((w.approval_policy->>'require_document_review')::boolean,FALSE) THEN
  FOR x IN SELECT d.document_id FROM case_documents d
   WHERE d.tenant_id=p_tenant_id AND d.case_id=p_case_id AND NOT d.is_superseded
    AND d.doc_category IN (SELECT workflow_required_values(w.required_documents,'doc_category'))
    AND NOT EXISTS (SELECT 1 FROM auth.case_document_reviews rv WHERE rv.tenant_id=p_tenant_id AND rv.document_id=d.document_id
     AND rv.document_sha256=d.sha256_hash AND rv.decision='Accepted')
  LOOP missing:=array_append(missing,'DOCUMENT_NOT_ACCEPTED:'||x.document_id); END LOOP;
 END IF;
 RETURN ARRAY(SELECT DISTINCT m FROM unnest(missing) m ORDER BY m);
END $$;

CREATE FUNCTION public.cmd_add_case_participant(p_case_id VARCHAR,p_revision INT,p_first VARCHAR,p_last VARCHAR,p_email VARCHAR,p_role VARCHAR)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; a JSONB; policy JSONB; pid VARCHAR:='ptp_'||replace(gen_random_uuid()::text,'-','');
 person VARCHAR:='psn_'||replace(gen_random_uuid()::text,'-',''); signer BOOLEAN;
BEGIN
 c:=app_lock_case(p_case_id); a:=app_authorize_case_access(p_case_id,'EDIT_INTAKE');
 IF a->>'actor_type'<>'STAFF' THEN RAISE EXCEPTION 'NOT_AUTHORIZED: only operators manage participants' USING ERRCODE='42501'; END IF;
 IF p_revision IS NULL OR p_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF c.case_state NOT IN ('Draft','InProgress','ChangesRequested') THEN RAISE EXCEPTION 'INVALID_CASE_STATE'; END IF;
 IF p_first IS NULL OR length(btrim(p_first)) NOT BETWEEN 1 AND 128 OR p_last IS NULL OR length(btrim(p_last)) NOT BETWEEN 1 AND 128
  OR p_email IS NULL OR length(p_email)>255 OR p_email !~ '^[^[:space:]@]+@[^[:space:]@]+\.[^[:space:]@]+$'
  OR p_role IS NULL OR p_role NOT IN ('JOINT_MEMBER','REPRESENTATIVE') THEN RAISE EXCEPTION 'INVALID_INPUT: invalid participant details'; END IF;
 IF EXISTS (SELECT 1 FROM party_participants pp JOIN tenant_person_profiles tp USING(tenant_id,person_id)
   WHERE pp.tenant_id=c.tenant_id AND pp.party_id=c.party_id AND lower(tp.contact_email)=lower(btrim(p_email))) THEN
  RAISE EXCEPTION 'INVALID_INPUT: participant email already exists on this party'; END IF;
 SELECT approval_policy INTO policy FROM workflow_versions WHERE tenant_id=c.tenant_id AND workflow_id=c.workflow_id AND version_number=c.workflow_version;
 signer:=p_role IN (SELECT jsonb_array_elements_text(COALESCE(policy->'required_signer_roles','[]'::jsonb)));
 INSERT INTO tenant_person_profiles(tenant_id,person_id,first_name,last_name,contact_email)
  VALUES(c.tenant_id,person,btrim(p_first),btrim(p_last),lower(btrim(p_email)));
 INSERT INTO party_participants(tenant_id,participant_id,party_id,person_id,role_type,has_signing_authority)
  VALUES(c.tenant_id,pid,c.party_id,person,p_role,TRUE);
 INSERT INTO case_participants(tenant_id,case_id,party_id,participant_id,is_required_kyc,is_required_signer)
  VALUES(c.tenant_id,p_case_id,c.party_id,pid,TRUE,signer);
 UPDATE onboarding_cases SET case_revision=case_revision+1,updated_at=now() WHERE tenant_id=c.tenant_id AND case_id=p_case_id;
 PERFORM append_case_audit(c.tenant_id,p_case_id,c.case_state,c.case_state,'ADD_PARTICIPANT',a->>'actor_id',jsonb_build_object('participant_id',pid,'role',p_role,'revision',c.case_revision+1));
 RETURN jsonb_build_object('participant_id',pid,'revision',c.case_revision+1);
END $$;

CREATE UNIQUE INDEX uq_local_case_acknowledgement ON public.case_signatures(tenant_id,case_id,participant_id,document_id)
 WHERE signature_type='LOCAL_ACKNOWLEDGEMENT';
REVOKE INSERT ON public.case_signatures FROM brades_app_user;
GRANT INSERT ON public.case_signatures,public.case_participants,public.party_participants,public.tenant_person_profiles TO brades_command_owner;
CREATE FUNCTION public.cmd_acknowledge_case_document(p_case_id VARCHAR,p_participant VARCHAR,p_document VARCHAR,p_revision INT,p_name TEXT,p_ack BOOLEAN)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; d case_documents; p RECORD; sid VARCHAR:='sig_'||replace(gen_random_uuid()::text,'-',''); policy JSONB;
BEGIN
 c:=app_lock_case(p_case_id); PERFORM app_authorize_case_access(p_case_id,'EDIT_INTAKE');
 IF p_revision IS NULL OR p_revision<>c.case_revision THEN RAISE EXCEPTION 'STALE_REVISION'; END IF;
 IF c.case_state NOT IN ('Draft','InProgress','ChangesRequested') THEN RAISE EXCEPTION 'INVALID_CASE_STATE'; END IF;
 SELECT pp.participant_id,pp.role_type,tp.first_name,tp.last_name,tp.contact_email,pp.has_signing_authority INTO p
  FROM case_participants cp JOIN party_participants pp USING(tenant_id,party_id,participant_id)
  JOIN tenant_person_profiles tp USING(tenant_id,person_id)
  WHERE cp.tenant_id=c.tenant_id AND cp.case_id=p_case_id AND cp.participant_id=p_participant AND cp.is_required_signer;
 IF NOT FOUND OR NOT p.has_signing_authority OR lower(p.contact_email) IS DISTINCT FROM lower(auth.get_context_user_email())
  OR NOT EXISTS(SELECT 1 FROM portal_access_grants g WHERE g.tenant_id=c.tenant_id AND g.engagement_id=c.engagement_id
   AND g.user_id=app_ctx_user() AND NOT g.is_revoked AND g.scope_permissions && ARRAY['EDIT_ONBOARDING','SUBMIT_ONBOARDING']) THEN
  RAISE EXCEPTION 'NOT_AUTHORIZED: acknowledge only your own participant documents' USING ERRCODE='42501'; END IF;
 IF p_ack IS DISTINCT FROM TRUE OR p_name IS NULL OR lower(btrim(p_name))<>lower(p.first_name||' '||p.last_name) THEN
  RAISE EXCEPTION 'INVALID_INPUT: confirm the acknowledgement and enter your full name'; END IF;
 SELECT approval_policy INTO policy FROM workflow_versions WHERE tenant_id=c.tenant_id AND workflow_id=c.workflow_id AND version_number=c.workflow_version;
 SELECT * INTO d FROM case_documents WHERE tenant_id=c.tenant_id AND case_id=p_case_id AND document_id=p_document AND NOT is_superseded FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'STALE_REVISION: document is missing or replaced'; END IF;
 IF NOT (COALESCE(policy->'signature_document_categories','[]'::jsonb) ? d.doc_category) THEN RAISE EXCEPTION 'INVALID_INPUT: this category does not require an acknowledgement'; END IF;
 IF EXISTS(SELECT 1 FROM case_signatures WHERE tenant_id=c.tenant_id AND case_id=p_case_id AND participant_id=p_participant
  AND document_id=p_document AND signature_type='LOCAL_ACKNOWLEDGEMENT') THEN RAISE EXCEPTION 'STALE_REVISION: document already acknowledged'; END IF;
 INSERT INTO case_signatures(tenant_id,signature_id,case_id,participant_id,document_id,document_sha256,signer_user_id,signer_capacity,signature_type,signature_evidence)
 VALUES(c.tenant_id,sid,p_case_id,p_participant,p_document,d.sha256_hash,app_ctx_user(),p.role_type,'LOCAL_ACKNOWLEDGEMENT',
 jsonb_build_object('typed_name',btrim(p_name),'statement_version','local-demo-1','notice','Local demo acknowledgement; not a legal e-signature.'));
 UPDATE onboarding_cases SET case_revision=case_revision+1,updated_at=now() WHERE tenant_id=c.tenant_id AND case_id=p_case_id;
 PERFORM append_case_audit(c.tenant_id,p_case_id,c.case_state,c.case_state,'ACKNOWLEDGE_DOCUMENT','user:'||app_ctx_user(),jsonb_build_object('signature_id',sid,'document_id',p_document,'sha256',d.sha256_hash,'revision',c.case_revision+1));
 RETURN jsonb_build_object('signature_id',sid,'revision',c.case_revision+1);
END $$;

CREATE FUNCTION public.app_submission_requirements(p_case_id VARCHAR) RETURNS JSONB
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE c onboarding_cases; missing TEXT[];
BEGIN
 PERFORM app_authorize_case_access(p_case_id,'VIEW');
 SELECT * INTO c FROM onboarding_cases WHERE tenant_id=app_ctx_tenant() AND case_id=p_case_id;
 missing:=case_missing_requirements(c.tenant_id,p_case_id,'SUBMIT');
 RETURN jsonb_build_object('case_id',p_case_id,'state',c.case_state,'revision',c.case_revision,
  'missing',to_jsonb(missing),'ready',cardinality(missing)=0);
END $$;
-- Enforce case assignment and portal scope inside every guarded command.

CREATE OR REPLACE FUNCTION public.cmd_submit_case(p_case_id VARCHAR, p_expected_revision INT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_case onboarding_cases;
    v_actor VARCHAR;
    v_missing TEXT[];
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;
    IF p_case_id IS NULL OR p_expected_revision IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id and expected revision are required';
    END IF;

    v_case := app_lock_case(p_case_id);

    v_actor := public.app_authorize_case_access(p_case_id, 'SUBMIT') ->> 'actor_id';

    IF v_case.case_state NOT IN ('InProgress', 'ChangesRequested') THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %, expected InProgress or ChangesRequested', p_case_id, v_case.case_state;
    END IF;
    IF v_case.case_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: expected %, current %', p_expected_revision, v_case.case_revision;
    END IF;

    v_missing := case_missing_requirements(v_tenant, p_case_id, 'SUBMIT');
    IF cardinality(v_missing) > 0 THEN
        RAISE EXCEPTION 'MISSING_REQUIREMENTS: %', array_to_string(v_missing, ', ');
    END IF;

    UPDATE onboarding_cases
       SET case_state = 'Submitted', case_revision = case_revision + 1,
           submitted_at = now(), snapshot_hash=compute_case_snapshot(v_tenant,p_case_id), updated_at = now()
     WHERE tenant_id = v_tenant AND case_id = p_case_id;

    PERFORM append_case_audit(v_tenant, p_case_id, v_case.case_state, 'Submitted', 'SUBMIT', v_actor,
        jsonb_build_object('revision', v_case.case_revision + 1));

    RETURN jsonb_build_object('case_id', p_case_id, 'state', 'Submitted', 'revision', v_case.case_revision + 1);
END $$;

ALTER FUNCTION public.workflow_required_values(JSONB,TEXT) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.workflow_required_values(JSONB,TEXT) FROM PUBLIC;
ALTER FUNCTION public.intake_field_issue(JSONB,JSONB) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.intake_field_issue(JSONB,JSONB) FROM PUBLIC;
ALTER FUNCTION public.case_requirements_base(VARCHAR,VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.case_requirements_base(VARCHAR,VARCHAR,VARCHAR) FROM PUBLIC;
ALTER FUNCTION public.case_missing_requirements(VARCHAR,VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.case_missing_requirements(VARCHAR,VARCHAR,VARCHAR) FROM PUBLIC;
ALTER FUNCTION public.cmd_add_case_participant(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_add_case_participant(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_add_case_participant(VARCHAR,INT,VARCHAR,VARCHAR,VARCHAR,VARCHAR) TO brades_app_user;
ALTER FUNCTION public.cmd_acknowledge_case_document(VARCHAR,VARCHAR,VARCHAR,INT,TEXT,BOOLEAN) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.cmd_acknowledge_case_document(VARCHAR,VARCHAR,VARCHAR,INT,TEXT,BOOLEAN) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.cmd_acknowledge_case_document(VARCHAR,VARCHAR,VARCHAR,INT,TEXT,BOOLEAN) TO brades_app_user;
ALTER FUNCTION public.app_submission_requirements(VARCHAR) OWNER TO brades_command_owner;
REVOKE ALL ON FUNCTION public.app_submission_requirements(VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_submission_requirements(VARCHAR) TO brades_app_user;
ALTER FUNCTION public.cmd_submit_case(VARCHAR,INT) OWNER TO brades_command_owner;
