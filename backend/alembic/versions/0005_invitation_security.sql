-- Revoke duplicate issued links deterministically before enforcing uniqueness.
WITH ranked AS (
    SELECT tenant_id, invitation_id,
           row_number() OVER (
               PARTITION BY tenant_id, case_id, lower(btrim(recipient_email))
               ORDER BY created_at DESC, invitation_id DESC
           ) AS position
      FROM public.case_invitations WHERE status = 'Issued'
)
UPDATE public.case_invitations i SET status = 'Revoked'
  FROM ranked r
 WHERE i.tenant_id = r.tenant_id AND i.invitation_id = r.invitation_id
   AND r.position > 1;

CREATE UNIQUE INDEX uq_case_invitation_issued_recipient
    ON public.case_invitations (tenant_id, case_id, lower(btrim(recipient_email)))
    WHERE status = 'Issued';

CREATE OR REPLACE FUNCTION public.cmd_accept_invitation(
    p_invitation_id VARCHAR
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_tenant VARCHAR := app_ctx_tenant();
    v_user VARCHAR := app_ctx_user();
    v_inv case_invitations;
    v_case onboarding_cases;
    v_user_email VARCHAR;
    v_grant_id VARCHAR := 'grnt_' || substr(replace(gen_random_uuid()::text, '-', ''), 1, 30);
BEGIN
    IF v_tenant IS NULL OR v_user IS NULL THEN
        RAISE EXCEPTION 'NO_REQUEST_CONTEXT: app.current_tenant_id and app.current_user_id must be set'
            USING ERRCODE = '42501';
    END IF;

    -- Concurrency-safe lock on invitation
    SELECT * INTO v_inv
      FROM case_invitations
     WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'INVITATION_NOT_FOUND: %', p_invitation_id
            USING ERRCODE = 'P0002';
    END IF;

    IF v_inv.status = 'Accepted' THEN
        RAISE EXCEPTION 'INVITATION_ALREADY_ACCEPTED: %', p_invitation_id
            USING ERRCODE = '42501';
    END IF;
    IF v_inv.status = 'Revoked' THEN
        RAISE EXCEPTION 'INVITATION_REVOKED: %', p_invitation_id
            USING ERRCODE = '42501';
    END IF;
    IF v_inv.status <> 'Issued' OR v_inv.expires_at <= clock_timestamp() THEN
        UPDATE case_invitations SET status = 'Expired' WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id;
        -- Returning an error result lets the caller commit this status change.
        -- HTTP handlers report 410 only after the transaction has committed.
        RETURN jsonb_build_object('status', 'EXPIRED', 'invitation_id', p_invitation_id);
    END IF;

    -- Verify current user matches recipient_email
    v_user_email := auth.get_context_user_email();
    IF v_user_email IS NULL OR lower(btrim(v_user_email)) <> lower(btrim(v_inv.recipient_email)) THEN
        RAISE EXCEPTION 'NOT_AUTHORIZED: invitation is for % but authenticated user is %',
            v_inv.recipient_email, COALESCE(v_user_email, 'unknown')
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_case
      FROM onboarding_cases
     WHERE tenant_id = v_tenant AND case_id = v_inv.case_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CASE_NOT_FOUND: %', v_inv.case_id
            USING ERRCODE = 'P0002';
    END IF;

    -- Mark accepted
    UPDATE case_invitations
       SET status = 'Accepted'
     WHERE tenant_id = v_tenant AND invitation_id = p_invitation_id;

    -- Establish portal access grant
    INSERT INTO portal_access_grants (
        tenant_id, grant_id, user_id, party_id, engagement_id,
        granted_capacity, scope_permissions, is_revoked, granted_at
    ) VALUES (
        v_tenant, v_grant_id, v_user, v_case.party_id, v_case.engagement_id,
        'PRIMARY_HOLDER', ARRAY['VIEW', 'EDIT_INTAKE', 'SUBMIT_ONBOARDING'], FALSE, now()
    );

    -- Advance Draft case to InProgress
    IF v_case.case_state = 'Draft' THEN
        UPDATE onboarding_cases
           SET case_state = 'InProgress', updated_at = now()
         WHERE tenant_id = v_tenant AND case_id = v_case.case_id;
    END IF;

    PERFORM append_case_audit(
        v_tenant, v_case.case_id, v_case.case_state,
        CASE WHEN v_case.case_state = 'Draft' THEN 'InProgress' ELSE v_case.case_state END,
        'INVITATION_ACCEPTED', 'user:' || v_user,
        jsonb_build_object('invitation_id', p_invitation_id, 'grant_id', v_grant_id)
    );

    RETURN jsonb_build_object(
        'status', 'ACCEPTED',
        'invitation_id', p_invitation_id,
        'case_id', v_case.case_id,
        'grant_id', v_grant_id
    );
END $$;
