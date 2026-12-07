"""Case and engagement management service."""
from typing import Any, Dict, Optional
import uuid

import psycopg

from backend.app.intake.service import ensure_wealth_workflow_published, ensure_full_onboarding_workflow
from backend.app.intake.schema import WEALTH_INTAKE_WORKFLOW_VERSION
from backend.app.auth.authorization import CaseAuthorizationError


def create_onboarding_case(
    conn: psycopg.Connection,
    party_name: str,
    first_name: str,
    last_name: str,
    email: str,
    party_type: str = "INDIVIDUAL",
    industry_module: str = "WEALTH_MANAGEMENT",
    is_intake_only: Optional[bool] = None,
    assigned_operator_id: Optional[str] = None,
    adviser_id: Optional[str] = None,
    onboarding_mode: str = "intake",
) -> Dict[str, Any]:
    """Create a client party, person profile, participant, engagement, and onboarding case atomically.

    Derives `is_intake_only` from the published workflow version policy (`wf_wealth`, current published version)
    and enforces it server-side so Phase 3 cases cannot bypass intake-only restrictions.
    """
    with conn.cursor() as cur:
        # Get active tenant id from transaction context
        cur.execute("SELECT NULLIF(current_setting('app.current_tenant_id', true), '');")
        tenant_id = cur.fetchone()[0]
        if not tenant_id:
            raise RuntimeError("NO_REQUEST_CONTEXT: app.current_tenant_id must be set")

        # Ensure workflow is published for this tenant
        if onboarding_mode not in ("intake", "full"):
            raise ValueError("Unknown onboarding mode")
        if onboarding_mode == "full":
            if not conn.execute("SELECT 1 FROM staff_memberships WHERE tenant_id=NULLIF(current_setting('app.current_tenant_id',true),'') AND user_id=NULLIF(current_setting('app.current_user_id',true),'') AND is_active AND roles && ARRAY['CaseManager','TenantAdmin']").fetchone():
                raise CaseAuthorizationError("Only a case manager or administrator may create full onboarding cases")
            ensure_full_onboarding_workflow(conn, tenant_id)
        else:
            ensure_wealth_workflow_published(conn, tenant_id)
        workflow_id = 'wf_wealth_full' if onboarding_mode == 'full' else 'wf_wealth'
        workflow_version = 1 if onboarding_mode == 'full' else WEALTH_INTAKE_WORKFLOW_VERSION

        # Derive intake-only policy from the published workflow version
        cur.execute(
            """
            SELECT COALESCE((approval_policy ->> 'is_intake_only')::boolean, FALSE)
                OR COALESCE((form_schema ->> 'is_intake_only')::boolean, FALSE), approval_policy
              FROM public.workflow_versions
             WHERE tenant_id = %s
               AND workflow_id = %s
               AND version_number = %s;
            """,
            (tenant_id, workflow_id, workflow_version),
        )
        policy_row = cur.fetchone()
        policy_intake_only = bool(policy_row[0]) if (policy_row and policy_row[0] is not None) else True

        if is_intake_only is False and policy_intake_only:
            raise ValueError(
                "INTAKE_ONLY_POLICY: Published workflow policy requires intake-only cases"
            )
        effective_intake_only = (
            policy_intake_only if is_intake_only is None else bool(is_intake_only or policy_intake_only)
        )

        party_id = f"pty_{uuid.uuid4().hex[:16]}"
        person_id = f"psn_{uuid.uuid4().hex[:16]}"
        participant_id = f"ptp_{uuid.uuid4().hex[:16]}"
        engagement_id = f"eng_{uuid.uuid4().hex[:16]}"
        case_id = f"cas_{uuid.uuid4().hex[:16]}"

        # 1. Create client party
        cur.execute(
            """
            INSERT INTO public.client_parties (
                tenant_id, party_id, party_type, display_name
            ) VALUES (
                %s, %s, %s, %s
            );
            """,
            (tenant_id, party_id, party_type, party_name),
        )

        # 2. Create person profile
        cur.execute(
            """
            INSERT INTO public.tenant_person_profiles (
                tenant_id, person_id, first_name, last_name, contact_email
            ) VALUES (
                %s, %s, %s, %s, %s
            );
            """,
            (tenant_id, person_id, first_name, last_name, email.strip().lower()),
        )

        # 3. Create party participant
        cur.execute(
            """
            INSERT INTO public.party_participants (
                tenant_id, participant_id, party_id, person_id, role_type, has_signing_authority
            ) VALUES (
                %s, %s, %s, %s, 'PRIMARY_HOLDER', TRUE
            );
            """,
            (tenant_id, participant_id, party_id, person_id),
        )

        # 4. Create service engagement
        cur.execute(
            """
            INSERT INTO public.service_engagements (
                tenant_id, engagement_id, party_id, industry_module,
                engagement_name, assigned_adviser_id
            ) VALUES (
                %s, %s, %s, %s, %s, %s
            );
            """,
            (
                tenant_id,
                engagement_id,
                party_id,
                industry_module,
                f"{party_name} - {industry_module.replace('_', ' ').title()}",
                adviser_id,
            ),
        )

        # 5. Create onboarding case (trigger also enforces workflow intake-only policy)
        cur.execute(
            """
            INSERT INTO public.onboarding_cases (
                tenant_id, case_id, party_id, engagement_id,
                workflow_id, workflow_version,
                is_intake_only, assigned_operator_id
            ) VALUES (
                %s, %s, %s, %s,
                %s, %s,
                %s, %s
            )
            RETURNING is_intake_only;
            """,
            (
                tenant_id,
                case_id,
                party_id,
                engagement_id,
                workflow_id,
                workflow_version,
                effective_intake_only,
                assigned_operator_id,
            ),
        )
        stored_intake_only = bool(cur.fetchone()[0])

        # 6. Create case participant
        cur.execute(
            """
            INSERT INTO public.case_participants (
                tenant_id, case_id, party_id, participant_id,
                is_required_kyc, is_required_signer
            ) VALUES (
                %s, %s, %s, %s,
                TRUE, %s
            );
            """,
            (tenant_id, case_id, party_id, participant_id, "PRIMARY_HOLDER" in (policy_row[1].get("required_signer_roles", []) if policy_row else [])),
        )

        return {
            "tenant_id": tenant_id,
            "party_id": party_id,
            "person_id": person_id,
            "participant_id": participant_id,
            "engagement_id": engagement_id,
            "case_id": case_id,
            "display_name": party_name,
            "email": email.strip().lower(),
            "is_intake_only": stored_intake_only,
            "case_state": "Draft",
            "case_revision": 1,
        }
