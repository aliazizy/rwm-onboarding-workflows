export type StaffRole =
  | 'AdviserOperator'
  | 'CaseManager'
  | 'ComplianceOfficer'
  | 'Auditor'
  | 'TenantAdmin';

export interface Tenant {
  tenant_id: string;
  legal_name: string;
  trade_name: string;
  jurisdiction_code: string;
}

export interface Membership {
  tenant_id: string;
  membership_id: string;
  roles: StaffRole[];
  team_scope: string;
}

export interface Grant {
  tenant_id: string;
  engagement_id: string;
  scope_permissions: string[];
  party_display_name?: string;
}

export interface Account {
  user: {
    user_id: string;
    email: string;
  };
  session: {
    csrf_token: string;
    active_tenant_id: string | null;
    expires_at: string;
  };
  tenants: Tenant[];
  staff_memberships: Membership[];
  portal_grants: Grant[];
}

export interface CaseSummary {
  case_id: string;
  engagement_id?: string;
  party_display_name: string;
  engagement_name: string;
  case_state: string;
  case_revision: number;
  assigned_operator_id?: string | null;
  adviser_id?: string | null;
  is_assisted?: boolean;
  is_intake_only?: boolean;
  workflow_version?: number;
}

export interface CaseDetail extends CaseSummary {
  engagement_id: string;
  is_assisted: boolean;
  workflow_version: number;
  allowed_actions: string[];
  authorization: {
    actor_type: 'STAFF' | 'CLIENT';
    staff_roles?: StaffRole[];
    portal_scopes?: string[];
  };
}

export interface Engagement {
  engagement_id: string;
  engagement_name: string;
  party_id?: string;
  party_display_name: string;
  party_type?: string;
  status: string;
  industry_module: string;
  access_actor_type?: string;
}

export interface Field {
  field_key: string;
  label: string;
  type: 'string' | 'email' | 'date' | 'number' | 'integer' | 'boolean';
  required?: boolean;
  options?: string[];
  min?: number;
  max?: number;
  min_length?: number;
  max_length?: number;
  help_text?: string;
}

export interface Intake {
  case_id: string;
  state: string;
  revision: number;
  is_assisted: boolean;
  tenant_trade_name: string;
  schema: {
    title: string;
    description: string;
    steps: {
      step_key: string;
      title: string;
      description?: string;
      fields: Field[];
    }[];
  };
  responses: {
    step_key: string;
    field_key: string;
    field_value: string | number | boolean | null;
  }[];
  progress: {
    completion_percentage: number;
    filled_required: number;
    total_required: number;
  };
}

export interface Review {
  review_id: string;
  document_id: string;
  document_sha256: string;
  decision: 'Accepted' | 'ChangesRequested';
  reason: string;
  reviewer_name: string;
  reviewed_at: string;
  replacement_document_id: string | null;
}

export interface Document {
  document_id: string;
  document_family_id: string;
  predecessor_document_id: string | null;
  category: string;
  file_name: string;
  file_bytes: number;
  mime_type: string;
  sha256: string;
  created_at: string;
  is_superseded: boolean;
  review: Review | null;
  review_status: 'Accepted' | 'ChangesRequested' | 'AwaitingReview';
  correction_request_id: string | null;
}

export interface Documents {
  case_id: string;
  revision: number;
  state: string;
  editable: boolean;
  can_review: boolean;
  requirements: {
    category: string;
    required: boolean;
    uploaded: boolean;
    review_status: string;
  }[];
  documents: Document[];
  missing_categories: string[];
  outstanding_categories: string[];
}

export interface Participant {
  participant_id: string;
  role: string;
  first_name: string;
  last_name: string;
  email: string | null;
  requires_kyc: boolean;
  requires_signature: boolean;
}

export interface Signature {
  signature_id: string;
  participant_id: string;
  document_id: string;
  document_sha256: string;
  type: string;
  signed_at: string;
}

export interface Submission {
  case_id: string;
  state: string;
  revision: number;
  editable: boolean;
  ready: boolean;
  missing: string[];
  blockers: {
    code: string;
    message: string;
    href: string;
  }[];
  participants: Participant[];
  signatures: Signature[];
  signature_categories: string[];
}

export interface Invitation {
  invitation_id: string;
  case_id: string;
  tenant_id: string;
  recipient_email: string;
  status: string;
  is_expired: boolean;
  expires_at: string;
  trade_name?: string;
  tenant_trade_name?: string;
  tenant_legal_name?: string;
  branding_config?: Record<string, unknown>;
}

export interface QueueDocument extends Document {
  case_id: string;
  client_name: string;
  revision: number;
}
