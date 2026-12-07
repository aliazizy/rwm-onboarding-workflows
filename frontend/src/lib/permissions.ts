import type {
  Account,
  CaseDetail,
  Participant,
  Document,
  Documents,
  Submission,
} from './types.ts';

export const editable = (state: string): boolean =>
  ['Draft', 'InProgress', 'ChangesRequested'].includes(state);

export function canEdit(detail: CaseDetail): boolean {
  return editable(detail.case_state) && detail.allowed_actions.includes('EDIT_INTAKE');
}

export function canSubmit(detail: CaseDetail): boolean {
  return (
    ['InProgress', 'ChangesRequested'].includes(detail.case_state) &&
    detail.allowed_actions.includes('SUBMIT')
  );
}

export function canReviewQueue(account: Account | null): boolean {
  return !!account?.staff_memberships.some(
    (m) =>
      m.tenant_id === account.session.active_tenant_id &&
      m.roles.some((r) => ['AdviserOperator', 'CaseManager'].includes(r)),
  );
}

export function canCreateCase(account: Account | null): boolean {
  return !!account?.staff_memberships.some(
    (m) =>
      m.tenant_id === account.session.active_tenant_id &&
      m.roles.some((r) => ['CaseManager', 'TenantAdmin'].includes(r)),
  );
}

export function isStaff(account: Account | null): boolean {
  return !!account?.staff_memberships.some(
    (m) => m.tenant_id === account.session.active_tenant_id,
  );
}

export function canReviewDocument(documents: Documents, doc: Document): boolean {
  return documents.can_review && !doc.is_superseded && doc.review === null;
}

export function canAcknowledge(
  account: Account | null,
  detail: CaseDetail,
  submission: Submission,
  p: Participant,
  d: Document,
): boolean {
  return (
    !!account &&
    canEdit(detail) &&
    p.requires_signature &&
    !d.is_superseded &&
    submission.signature_categories.includes(d.category) &&
    account.portal_grants.some(
      (g) =>
        g.tenant_id === account.session.active_tenant_id &&
        g.engagement_id === detail.engagement_id &&
        g.scope_permissions.some((s) =>
          ['EDIT_ONBOARDING', 'SUBMIT_ONBOARDING'].includes(s),
        ),
    ) &&
    !!p.email &&
    p.email.toLowerCase() === account.user.email.toLowerCase() &&
    !submission.signatures.some(
      (s) =>
        s.participant_id === p.participant_id &&
        s.document_id === d.document_id &&
        s.document_sha256 === d.sha256,
    )
  );
}

export function draftValue(
  type: string,
  value: string | boolean,
): string | number | boolean | null {
  if (type === 'boolean') return Boolean(value);
  if (value === '') return null;
  if (type === 'number' || type === 'integer') return Number(value);
  return String(value);
}

export function invitationState(inv: {
  status: string;
  is_expired: boolean;
}): 'active' | 'inactive' {
  return inv.status === 'Issued' && !inv.is_expired ? 'active' : 'inactive';
}
