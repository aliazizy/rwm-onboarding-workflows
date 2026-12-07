"""Wealth intake service: schema publishing, response validation, and draft saving."""
from datetime import date, datetime
import json
import re
from typing import Any, Dict, List, Optional, Tuple

import psycopg

from backend.app.auth.authorization import authorize_case_access
from backend.app.intake.schema import (
    WEALTH_INTAKE_FORM_SCHEMA,
    WEALTH_INTAKE_WORKFLOW_ID,
    WEALTH_INTAKE_WORKFLOW_VERSION,
)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def ensure_wealth_workflow_published(conn: psycopg.Connection, tenant_id: str) -> None:
    """Ensure the wealth management workflow definition and current version are published for the tenant."""
    with conn.cursor() as cur:
        # Check workflow definition
        cur.execute(
            """
            SELECT 1 FROM public.workflow_definitions
             WHERE tenant_id = %s AND workflow_id = %s;
            """,
            (tenant_id, WEALTH_INTAKE_WORKFLOW_ID),
        )
        if not cur.fetchone():
            cur.execute(
                """
                INSERT INTO public.workflow_definitions (
                    tenant_id, workflow_id, name, industry_module, target_party_type, jurisdiction_code
                ) VALUES (
                    %s, %s, 'Individual Wealth Onboarding', 'WEALTH_MANAGEMENT', 'INDIVIDUAL', 'GBR'
                );
                """,
                (tenant_id, WEALTH_INTAKE_WORKFLOW_ID),
            )

        # Check workflow version
        cur.execute(
            """
            SELECT 1 FROM public.workflow_versions
             WHERE tenant_id = %s AND workflow_id = %s AND version_number = %s;
            """,
            (tenant_id, WEALTH_INTAKE_WORKFLOW_ID, WEALTH_INTAKE_WORKFLOW_VERSION),
        )
        if not cur.fetchone():
            required_checks = json.dumps([
                {"check_type": "BIOMETRIC_IDENTITY", "required": True},
                {"check_type": "SANCTIONS_SCREENING", "required": True},
            ])
            required_docs = json.dumps([
                {"doc_category": "PROOF_OF_IDENTITY", "required": True},
                {"doc_category": "PROOF_OF_ADDRESS", "required": True},
            ])
            approval_policy = json.dumps({
                "approver_roles": ["ComplianceOfficer"],
                "override_approver_roles": ["ComplianceOfficer"],
                "is_intake_only": True,
                "require_document_review": True,
                "kyc_participant_roles": ["PRIMARY_HOLDER", "JOINT_MEMBER", "REPRESENTATIVE"],
                "required_signer_roles": ["PRIMARY_HOLDER", "JOINT_MEMBER", "REPRESENTATIVE"],
                "signature_document_categories": ["PROOF_OF_IDENTITY", "PROOF_OF_ADDRESS"],
            })
            cur.execute(
                """
                INSERT INTO public.workflow_versions (
                    tenant_id, workflow_id, version_number,
                    form_schema, required_checks, required_documents, approval_policy
                ) VALUES (
                    %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb
                );
                """,
                (
                    tenant_id,
                    WEALTH_INTAKE_WORKFLOW_ID,
                    WEALTH_INTAKE_WORKFLOW_VERSION,
                    json.dumps(WEALTH_INTAKE_FORM_SCHEMA),
                    required_checks,
                    required_docs,
                    approval_policy,
                ),
            )


def validate_intake_responses(
    responses: List[Dict[str, Any]],
    schema: Optional[Dict[str, Any]] = None,
    is_draft: bool = True,
) -> Tuple[bool, List[str]]:
    """Validate intake form responses against schema.

    If is_draft=True, incomplete responses are permitted, but any provided values
    must adhere to their data types, constraints, and format requirements.
    If is_draft=False, all required fields must be populated and valid.
    """
    form_schema = schema or WEALTH_INTAKE_FORM_SCHEMA
    errors: List[str] = []

    # Map schema definitions: (step_key, field_key) -> field_def
    field_defs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for step in form_schema.get("steps", []):
        s_key = step["step_key"]
        for f in step.get("fields", []):
            field_defs[(s_key, f["field_key"])] = f

    # Map provided responses: (step_key, field_key) -> field_value
    provided: Dict[Tuple[str, str], Any] = {}
    for item in responses:
        s_key = item.get("step_key")
        f_key = item.get("field_key")
        val = item.get("field_value")
        if not s_key or not f_key:
            errors.append("Each response item must have step_key and field_key")
            continue
        if (s_key, f_key) not in field_defs:
            errors.append(f"Unknown field '{s_key}.{f_key}' not in schema")
            continue
        provided[(s_key, f_key)] = val

    # Validate each provided value
    for (s_key, f_key), val in provided.items():
        f_def = field_defs[(s_key, f_key)]
        f_type = f_def.get("type")
        f_label = f_def.get("label", f_key)

        # Allow None or empty string in draft mode
        if val is None or (isinstance(val, str) and not val.strip()):
            if not is_draft and f_def.get("required"):
                errors.append(f"Field '{f_label}' is required")
            continue

        if f_type == "string":
            if not isinstance(val, str):
                errors.append(f"Field '{f_label}' must be a string")
            else:
                min_len = f_def.get("min_length")
                max_len = f_def.get("max_length")
                if min_len is not None and len(val.strip()) < min_len:
                    errors.append(f"Field '{f_label}' must be at least {min_len} characters")
                if max_len is not None and len(val.strip()) > max_len:
                    errors.append(f"Field '{f_label}' cannot exceed {max_len} characters")
                options = f_def.get("options")
                if options and val not in options:
                    errors.append(f"Field '{f_label}' must be one of: {', '.join(options)}")

        elif f_type == "email":
            if not isinstance(val, str) or not EMAIL_REGEX.match(val.strip()):
                errors.append(f"Field '{f_label}' must be a valid email address")

        elif f_type == "number":
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                errors.append(f"Field '{f_label}' must be a number")
            else:
                min_val = f_def.get("min")
                max_val = f_def.get("max")
                if min_val is not None and val < min_val:
                    errors.append(f"Field '{f_label}' cannot be less than {min_val}")
                if max_val is not None and val > max_val:
                    errors.append(f"Field '{f_label}' cannot be greater than {max_val}")

        elif f_type == "integer":
            if not isinstance(val, int) or isinstance(val, bool):
                errors.append(f"Field '{f_label}' must be an integer")
            else:
                min_val = f_def.get("min")
                max_val = f_def.get("max")
                if min_val is not None and val < min_val:
                    errors.append(f"Field '{f_label}' cannot be less than {min_val}")
                if max_val is not None and val > max_val:
                    errors.append(f"Field '{f_label}' cannot be greater than {max_val}")

        elif f_type == "boolean":
            if not isinstance(val, bool):
                errors.append(f"Field '{f_label}' must be a boolean (true or false)")

        elif f_type == "date":
            if not isinstance(val, str):
                errors.append(f"Field '{f_label}' must be a date string (YYYY-MM-DD)")
            else:
                try:
                    parsed_date = date.fromisoformat(val)
                    if f_key == "date_of_birth":
                        today = date.today()
                        age = today.year - parsed_date.year - ((today.month, today.day) < (parsed_date.month, parsed_date.day))
                        if age < 18:
                            errors.append(f"Client must be at least 18 years of age")
                except ValueError:
                    errors.append(f"Field '{f_label}' must be in YYYY-MM-DD format")

    # If submitting (not draft), ensure all required fields are present
    if not is_draft:
        for (s_key, f_key), f_def in field_defs.items():
            if f_def.get("required") and (s_key, f_key) not in provided:
                errors.append(f"Field '{f_def.get('label', f_key)}' is required")

    return (len(errors) == 0, errors)


def get_case_intake(conn: psycopg.Connection, case_id: str) -> Dict[str, Any]:
    """Retrieve form schema, saved responses, and current case state/revision."""
    authorize_case_access(conn, case_id, action="VIEW")
    with conn.cursor() as cur:
        # Case state and workflow
        cur.execute(
            """
            SELECT c.case_id, c.case_state, c.case_revision, c.is_assisted,
                   c.assigned_operator_id, c.workflow_id, c.workflow_version,
                   c.is_intake_only, c.party_id, c.engagement_id,
                   t.trade_name, t.branding_config
              FROM public.onboarding_cases c
              JOIN public.tenants t ON t.tenant_id = c.tenant_id
             WHERE c.case_id = %s;
            """,
            (case_id,),
        )
        case_row = cur.fetchone()
        if not case_row:
            raise ValueError(f"Case {case_id} not found")

        (
            cid, state, revision, is_assisted, operator_id,
            wf_id, wf_ver, is_intake_only, party_id, eng_id,
            trade_name, branding
        ) = case_row

        # Workflow schema
        cur.execute(
            """
            SELECT form_schema FROM public.workflow_versions
             WHERE workflow_id = %s AND version_number = %s;
            """,
            (wf_id, wf_ver),
        )
        wv_row = cur.fetchone()
        form_schema = wv_row[0] if wv_row else WEALTH_INTAKE_FORM_SCHEMA

        # Responses
        cur.execute(
            """
            SELECT step_key, field_key, field_value, updated_at
              FROM public.onboarding_responses
             WHERE case_id = %s
             ORDER BY step_key, field_key;
            """,
            (case_id,),
        )
        resp_rows = cur.fetchall()
        responses: List[Dict[str, Any]] = [
            {
                "step_key": r[0],
                "field_key": r[1],
                "field_value": r[2],
                "updated_at": r[3].isoformat() if r[3] else None,
            }
            for r in resp_rows
        ]

        # Calculate progress completion percentage
        total_required = 0
        filled_required = 0
        resp_map = {(r["step_key"], r["field_key"]): r["field_value"] for r in responses}
        for step in form_schema.get("steps", []):
            s_key = step["step_key"]
            for f in step.get("fields", []):
                if f.get("required"):
                    total_required += 1
                    val = resp_map.get((s_key, f["field_key"]))
                    if val is not None and (not isinstance(val, str) or val.strip()):
                        filled_required += 1

        completion_pct = int((filled_required / total_required * 100)) if total_required > 0 else 0

        return {
            "case_id": cid,
            "state": state,
            "revision": revision,
            "is_assisted": is_assisted,
            "assigned_operator_id": operator_id,
            "is_intake_only": is_intake_only,
            "party_id": party_id,
            "engagement_id": eng_id,
            "tenant_trade_name": trade_name,
            "branding_config": branding or {},
            "schema": form_schema,
            "responses": responses,
            "progress": {
                "total_required": total_required,
                "filled_required": filled_required,
                "completion_percentage": completion_pct,
            },
        }


def save_intake_draft(
    conn: psycopg.Connection,
    case_id: str,
    expected_revision: int,
    responses: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Validate responses against the case's pinned workflow schema and save intake draft."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT wv.form_schema
              FROM public.onboarding_cases c
              LEFT JOIN public.workflow_versions wv
                ON wv.tenant_id = c.tenant_id
               AND wv.workflow_id = c.workflow_id
               AND wv.version_number = c.workflow_version
             WHERE c.case_id = %s;
            """,
            (case_id,),
        )
        wv_row = cur.fetchone()
        pinned_schema = wv_row[0] if (wv_row and wv_row[0]) else WEALTH_INTAKE_FORM_SCHEMA

    is_valid, errors = validate_intake_responses(
        responses,
        schema=pinned_schema,
        is_draft=True,
    )
    if not is_valid:
        raise ValueError(f"VALIDATION_ERROR: {'; '.join(errors)}")

    payload_json = json.dumps(responses)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT public.cmd_save_intake_responses(%s, %s, %s::jsonb);",
            (case_id, expected_revision, payload_json),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("cmd_save_intake_responses returned no result")
        return dict(row[0])


def ensure_full_onboarding_workflow(conn, tenant_id):
    """Publish a separate opt-in workflow; never repin or weaken existing intake cases."""
    ensure_wealth_workflow_published(conn, tenant_id)
    conn.execute("""INSERT INTO workflow_definitions(tenant_id,workflow_id,name,industry_module,target_party_type,jurisdiction_code)
        VALUES(%s,'wf_wealth_full','Individual Wealth Full Onboarding','WEALTH_MANAGEMENT','INDIVIDUAL','GBR') ON CONFLICT DO NOTHING""", (tenant_id,))
    conn.execute("""INSERT INTO workflow_versions(tenant_id,workflow_id,version_number,form_schema,required_checks,required_documents,approval_policy)
        SELECT tenant_id,'wf_wealth_full',1,
         jsonb_set(jsonb_set(jsonb_set(form_schema,'{is_intake_only}','false'),'{workflow_id}','"wf_wealth_full"'),'{version}','1'),
         required_checks,required_documents,jsonb_set(approval_policy,'{is_intake_only}','false')
        FROM workflow_versions WHERE tenant_id=%s AND workflow_id=%s AND version_number=%s
        ON CONFLICT DO NOTHING""", (tenant_id,WEALTH_INTAKE_WORKFLOW_ID,WEALTH_INTAKE_WORKFLOW_VERSION))
