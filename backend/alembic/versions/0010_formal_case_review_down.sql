DROP TRIGGER stamp_case_preparer ON public.onboarding_cases;
DROP FUNCTION public.app_stamp_case_preparer();
ALTER TABLE public.onboarding_cases DROP CONSTRAINT case_preparer_fk;
ALTER TABLE public.onboarding_cases DROP COLUMN prepared_by_membership_id;
DROP FUNCTION public.app_case_review_detail(VARCHAR);
DROP FUNCTION public.cmd_approve_case(VARCHAR,INT,VARCHAR,TEXT);
ALTER FUNCTION public.cmd_approve_case_v9(VARCHAR,INT,VARCHAR,TEXT) RENAME TO cmd_approve_case;
GRANT EXECUTE ON FUNCTION public.cmd_approve_case(VARCHAR,INT,VARCHAR,TEXT) TO brades_app_user;
DROP FUNCTION public.cmd_request_case_changes(VARCHAR,INT,TEXT);
DROP FUNCTION public.cmd_resubmit_case(VARCHAR,INT,TEXT);
DROP FUNCTION public.cmd_submit_case(VARCHAR,INT);
ALTER FUNCTION public.cmd_submit_case_v9(VARCHAR,INT) RENAME TO cmd_submit_case;
GRANT EXECUTE ON FUNCTION public.cmd_submit_case(VARCHAR,INT) TO brades_app_user;
DROP FUNCTION public.cmd_assign_case_review(VARCHAR,INT,VARCHAR,VARCHAR);
DROP FUNCTION public.app_record_review_event(VARCHAR,VARCHAR,VARCHAR,TEXT);
DROP FUNCTION public.app_authorize_case_access(VARCHAR,VARCHAR);
ALTER FUNCTION public.app_authorize_case_access_v9(VARCHAR,VARCHAR) RENAME TO app_authorize_case_access;
GRANT EXECUTE ON FUNCTION public.app_authorize_case_access(VARCHAR,VARCHAR) TO brades_app_user;
DROP TABLE auth.case_review_events;
ALTER TABLE public.onboarding_cases DROP CONSTRAINT case_compliance_assignee_fk;
ALTER TABLE public.onboarding_cases DROP COLUMN compliance_assignee_id;
CREATE OR REPLACE FUNCTION public.cmd_begin_review(p_case_id VARCHAR, p_expected_revision INT) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_actor staff_memberships;
    v_case onboarding_cases;
    v_hash VARCHAR;
BEGIN
    IF p_case_id IS NULL OR p_expected_revision IS NULL THEN
        RAISE EXCEPTION 'INVALID_INPUT: case_id and expected revision are required';
    END IF;
    v_actor := app_require_staff(ARRAY['AdviserOperator', 'CaseManager']);
    v_case := app_lock_case(p_case_id);
    PERFORM public.app_authorize_case_access(p_case_id, 'BEGIN_REVIEW');

    IF v_case.case_state <> 'Submitted' THEN
        RAISE EXCEPTION 'INVALID_CASE_STATE: case % is %, expected Submitted', p_case_id, v_case.case_state;
    END IF;
    IF v_case.case_revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION: expected %, current %', p_expected_revision, v_case.case_revision;
    END IF;

    v_hash := compute_case_snapshot(v_case.tenant_id, p_case_id);

    UPDATE onboarding_cases
       SET case_state = 'UnderReview', case_revision = case_revision + 1,
           snapshot_hash = v_hash, review_started_by = v_actor.membership_id,
           under_review_at = now(), updated_at = now()
     WHERE tenant_id = v_case.tenant_id AND case_id = p_case_id;

    PERFORM append_case_audit(v_case.tenant_id, p_case_id, 'Submitted', 'UnderReview', 'BEGIN_REVIEW',
        v_actor.membership_id, jsonb_build_object('revision', v_case.case_revision + 1, 'snapshot_hash', v_hash));

    RETURN jsonb_build_object('case_id', p_case_id, 'state', 'UnderReview',
                              'revision', v_case.case_revision + 1, 'snapshot_hash', v_hash);
END $$;

