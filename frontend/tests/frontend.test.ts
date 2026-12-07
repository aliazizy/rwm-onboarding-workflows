import test from 'node:test';
import assert from 'node:assert/strict';
import {
  api,
  ApiError,
  classifyError,
  describeError,
  getDocumentDownloadUrl,
  MAX_DOCUMENT_BYTES,
  parseErrorPayload,
  redirectFor,
  uploadCaseDocument,
} from '../src/lib/api.ts';
import { csrfToken, parseCookie, setCsrfToken } from '../src/lib/csrf.ts';
import {
  canAcknowledge,
  canCreateCase,
  canEdit,
  canReviewDocument,
  canReviewQueue,
  canSubmit,
  draftValue,
  editable,
  invitationState,
} from '../src/lib/permissions.ts';
import { buildUpstreamUrl, resolveBackendOrigin } from '../src/lib/proxy.ts';
import type {
  Account,
  CaseDetail,
  Document,
  Documents,
  Participant,
  Submission,
} from '../src/lib/types.ts';

test('CSRF cookie parsing and session fallback', () => {
  setCsrfToken('fallback-csrf-123');
  assert.equal(parseCookie('foo=bar; brades_csrf=cookie-token-456; baz=1', 'brades_csrf'), 'cookie-token-456');
  assert.equal(parseCookie('foo=bar', 'brades_csrf'), '');
  assert.equal(csrfToken(), 'fallback-csrf-123');
});

test('Error normalization and classification distinguishes tenant access, CSRF, case permission, conflict, validation, and rate limit', () => {
  const unauth = parseErrorPayload(401, { detail: { code: 'NOT_AUTHENTICATED', message: 'Sign in required' } }, null);
  assert.equal(classifyError(unauth), 'unauthenticated');
  assert.equal(redirectFor(unauth), '/login');

  const noTenant = parseErrorPayload(403, { detail: { code: 'TENANT_NOT_SELECTED', message: 'Choose a tenant' } }, null);
  assert.equal(classifyError(noTenant), 'tenant_access');
  assert.equal(redirectFor(noTenant), '/select-tenant');

  const revokedTenant = parseErrorPayload(403, { detail: { code: 'TENANT_ACCESS_DENIED', message: 'Access revoked' } }, null);
  assert.equal(classifyError(revokedTenant), 'tenant_access');
  assert.equal(redirectFor(revokedTenant), '/select-tenant');

  const csrfErr = parseErrorPayload(403, { detail: { code: 'CSRF_VALIDATION_FAILED', message: 'CSRF invalid' } }, null);
  assert.equal(classifyError(csrfErr), 'csrf');
  assert.equal(redirectFor(csrfErr), null);

  const casePerm = parseErrorPayload(403, { detail: { code: 'NOT_AUTHORIZED', message: 'No case access' } }, null);
  assert.equal(classifyError(casePerm), 'case_permission');
  assert.equal(redirectFor(casePerm), null);

  const conflict = parseErrorPayload(409, { detail: { code: 'REVISION_CONFLICT', message: 'Stale revision' } }, null);
  assert.equal(classifyError(conflict), 'conflict');

  const missingReqs = parseErrorPayload(
    422,
    { detail: { code: 'MISSING_REQUIREMENTS', missing: ['identity_document', 'annual_income'] } },
    null,
  );
  assert.equal(classifyError(missingReqs), 'validation');
  assert.match(missingReqs.message, /identity_document, annual_income/);

  const pydanticErr = parseErrorPayload(
    422,
    { detail: [{ loc: ['body', 'email'], msg: 'value is not a valid email' }] },
    null,
  );
  assert.equal(pydanticErr.message, 'email: value is not a valid email');

  const throttled = parseErrorPayload(429, { detail: 'Too many login attempts.' }, '45');
  assert.equal(classifyError(throttled), 'rate_limited');
  assert.equal(throttled.retryAfter, 45);
  assert.equal(describeError(throttled), 'Too many login attempts. Retry after 45 seconds.');
});

test('Cleared intake fields serialize to null while booleans remain boolean', () => {
  assert.equal(draftValue('string', ''), null);
  assert.equal(draftValue('email', ''), null);
  assert.equal(draftValue('date', ''), null);
  assert.equal(draftValue('number', ''), null);
  assert.equal(draftValue('integer', ''), null);
  assert.equal(draftValue('number', '125000'), 125000);
  assert.equal(draftValue('boolean', false), false);
  assert.equal(draftValue('boolean', true), true);
});

test('Upload boundaries reject empty and > 5 MiB files and send raw binary with query params', async () => {
  const emptyFile = new File([], 'empty.pdf', { type: 'application/pdf' });
  await assert.rejects(
    () =>
      uploadCaseDocument({
        caseId: 'case-1',
        expectedRevision: 2,
        category: 'identity',
        file: emptyFile,
      }),
    (err: unknown) => err instanceof ApiError && err.status === 422,
  );

  const tooBig = new File([new Uint8Array(MAX_DOCUMENT_BYTES + 1)], 'huge.pdf', {
    type: 'application/pdf',
  });
  await assert.rejects(
    () =>
      uploadCaseDocument({
        caseId: 'case-1',
        expectedRevision: 2,
        category: 'identity',
        file: tooBig,
      }),
    (err: unknown) => err instanceof ApiError && err.status === 413,
  );

  const origFetch = globalThis.fetch;
  let capturedUrl = '';
  let capturedInit: RequestInit | undefined;
  setCsrfToken('csrf-upload-99');
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    capturedUrl = String(input);
    capturedInit = init;
    return new Response(JSON.stringify({ document_id: 'doc-new', revision: 3 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  try {
    const validFile = new File([new Uint8Array([1, 2, 3, 4])], 'passport.pdf', {
      type: 'application/pdf',
    });
    const res = await uploadCaseDocument<{ document_id: string; revision: number }>({
      caseId: 'case-1',
      expectedRevision: 2,
      category: 'identity',
      file: validFile,
      predecessorId: 'doc-old',
    });
    assert.equal(res.document_id, 'doc-new');
    assert.equal(
      capturedUrl,
      '/api/cases/case-1/documents?expected_revision=2&category=identity&file_name=passport.pdf&predecessor_id=doc-old',
    );
    const headers = new Headers(capturedInit?.headers);
    assert.equal(headers.get('X-CSRF-Token'), 'csrf-upload-99');
    assert.equal(headers.get('Content-Type'), 'application/pdf');
    assert.equal(capturedInit?.body, validFile);
  } finally {
    globalThis.fetch = origFetch;
  }

  assert.equal(
    getDocumentDownloadUrl('case/1', 'doc/2'),
    '/api/cases/case%2F1/documents/doc%2F2/download',
  );
});

test('5-dimension permission matrix enforces allowed_actions, case_state, can_review, and acknowledgement version invalidation', () => {
  const detail: CaseDetail = {
    case_id: 'case-1',
    engagement_id: 'eng-1',
    party_display_name: 'Alice Client',
    engagement_name: 'Wealth Advisory',
    case_state: 'InProgress',
    case_revision: 3,
    is_assisted: false,
    workflow_version: 1,
    allowed_actions: ['VIEW', 'EDIT_INTAKE', 'SUBMIT'],
    authorization: { actor_type: 'CLIENT' },
  };

  assert.equal(editable('Draft'), true);
  assert.equal(editable('InProgress'), true);
  assert.equal(editable('ChangesRequested'), true);
  assert.equal(editable('Submitted'), false);
  assert.equal(canEdit(detail), true);
  assert.equal(canSubmit(detail), true);

  // Draft cases can be edited but not submitted until InProgress
  assert.equal(canSubmit({ ...detail, case_state: 'Draft' }), false);
  // View-only actors cannot edit or submit
  assert.equal(canEdit({ ...detail, allowed_actions: ['VIEW'] }), false);

  const clientAccount: Account = {
    user: { user_id: 'u-client', email: 'alice@example.com' },
    session: { csrf_token: 'csrf', active_tenant_id: 'ten-1', expires_at: '2026-12-31T00:00:00Z' },
    tenants: [{ tenant_id: 'ten-1', legal_name: 'Brades', trade_name: 'Brades', jurisdiction_code: 'GB' }],
    staff_memberships: [],
    portal_grants: [
      {
        tenant_id: 'ten-1',
        engagement_id: 'eng-1',
        scope_permissions: ['VIEW_ONBOARDING', 'EDIT_ONBOARDING', 'SUBMIT_ONBOARDING'],
      },
    ],
  };

  const staffAccount: Account = {
    ...clientAccount,
    user: { user_id: 'u-staff', email: 'adviser@example.com' },
    staff_memberships: [
      { tenant_id: 'ten-1', membership_id: 'mem-1', roles: ['AdviserOperator'], team_scope: 'ALL' },
    ],
    portal_grants: [],
  };

  assert.equal(canReviewQueue(clientAccount), false);
  assert.equal(canReviewQueue(staffAccount), true);
  assert.equal(canCreateCase(staffAccount), false);
  assert.equal(
    canCreateCase({
      ...staffAccount,
      staff_memberships: [
        { tenant_id: 'ten-1', membership_id: 'mem-1', roles: ['CaseManager'], team_scope: 'ALL' },
      ],
    }),
    true,
  );

  const docV1: Document = {
    document_id: 'doc-1',
    document_family_id: 'fam-1',
    predecessor_document_id: null,
    category: 'advisory_agreement',
    file_name: 'agreement-v1.pdf',
    file_bytes: 1024,
    mime_type: 'application/pdf',
    sha256: 'sha-v1',
    created_at: '2026-10-21T10:00:00Z',
    is_superseded: false,
    review: null,
    review_status: 'AwaitingReview',
    correction_request_id: null,
  };

  const docsPayload: Documents = {
    case_id: 'case-1',
    revision: 3,
    state: 'InProgress',
    editable: true,
    can_review: true,
    requirements: [],
    documents: [docV1],
    missing_categories: [],
    outstanding_categories: [],
  };

  assert.equal(canReviewDocument(docsPayload, docV1), true);
  assert.equal(canReviewDocument({ ...docsPayload, can_review: false }, docV1), false);
  assert.equal(canReviewDocument(docsPayload, { ...docV1, is_superseded: true }), false);

  const participant: Participant = {
    participant_id: 'part-1',
    role: 'PRIMARY',
    first_name: 'Alice',
    last_name: 'Client',
    email: 'Alice@Example.com',
    requires_kyc: true,
    requires_signature: true,
  };

  const submission: Submission = {
    case_id: 'case-1',
    state: 'InProgress',
    revision: 3,
    editable: true,
    ready: false,
    missing: [],
    blockers: [],
    participants: [participant],
    signatures: [],
    signature_categories: ['advisory_agreement'],
  };

  // Eligible client matching participant email can acknowledge current document
  assert.equal(canAcknowledge(clientAccount, detail, submission, participant, docV1), true);
  // Staff cannot acknowledge on behalf of client
  assert.equal(canAcknowledge(staffAccount, detail, submission, participant, docV1), false);

  // Once signed with matching sha256, cannot re-acknowledge same version
  const signedSubmission: Submission = {
    ...submission,
    signatures: [
      {
        signature_id: 'sig-1',
        participant_id: 'part-1',
        document_id: 'doc-1',
        document_sha256: 'sha-v1',
        type: 'LOCAL_ACKNOWLEDGEMENT',
        signed_at: '2026-10-21T11:00:00Z',
      },
    ],
  };
  assert.equal(canAcknowledge(clientAccount, detail, signedSubmission, participant, docV1), false);

  // Replacement document with new document_id and sha256 invalidates previous signature and requires new acknowledgement
  const docV2: Document = {
    ...docV1,
    document_id: 'doc-2',
    predecessor_document_id: 'doc-1',
    sha256: 'sha-v2',
  };
  assert.equal(canAcknowledge(clientAccount, detail, signedSubmission, participant, docV2), true);

  assert.equal(invitationState({ status: 'Issued', is_expired: false }), 'active');
  assert.equal(invitationState({ status: 'Issued', is_expired: true }), 'inactive');
  assert.equal(invitationState({ status: 'Accepted', is_expired: false }), 'inactive');
});

test('api() rejects cross-origin paths explicitly', async () => {
  await assert.rejects(
    () => api('https://evil.example.com/api/auth/me'),
    /same-origin \/api\/ path/,
  );
});

test('Proxy URL resolution defaults to 127.0.0.1:8001 and blocks path traversal', () => {
  assert.equal(resolveBackendOrigin({}), 'http://127.0.0.1:8001');
  assert.equal(
    resolveBackendOrigin({ BRADES_BACKEND_URL: 'https://api.brades.internal' }),
    'https://api.brades.internal',
  );
  assert.throws(
    () => resolveBackendOrigin({ BRADES_BACKEND_URL: 'http://user:pass@127.0.0.1:8001' }),
    /without credentials/,
  );
  assert.throws(
    () => resolveBackendOrigin({ BRADES_BACKEND_URL: 'http://127.0.0.1:8001/subpath' }),
    /without credentials or a path/,
  );

  assert.equal(
    buildUpstreamUrl('http://127.0.0.1:8001', ['cases', 'case-1', 'documents'], '?expected_revision=2'),
    'http://127.0.0.1:8001/api/cases/case-1/documents?expected_revision=2',
  );
  assert.throws(
    () => buildUpstreamUrl('http://127.0.0.1:8001', ['..', 'admin'], ''),
    /Invalid API proxy path/,
  );
  assert.throws(
    () => buildUpstreamUrl('http://127.0.0.1:8001', ['cases', 'bad\\segment'], ''),
    /Invalid API proxy path/,
  );
});


import { createOnboardingCase, issueCaseInvitation } from '../src/lib/onboarding.ts';
import { LatestRequest } from '../src/lib/latestRequest.ts';

test('case creation and invitation helpers match unwrapped FastAPI contracts', async () => {
  const original = globalThis.fetch;
  const calls: { path: string; body: unknown }[] = [];
  globalThis.fetch = async (input, options) => {
    const path = String(input);
    calls.push({ path, body: JSON.parse(String(options?.body)) });
    return Response.json(path === '/api/cases'
      ? { case_id: 'cas-regression', case_state: 'Draft' }
      : { invitation_id: 'inv-regression', invite_url: 'http://localhost:3000/invite/synthetic-token' });
  };
  try {
    const input = { party_name: 'Synthetic Household', first_name: 'Test', last_name: 'Client', email: 'client@example.test' };
    const created = await createOnboardingCase(input);
    assert.equal(created.case_id, 'cas-regression');
    assert.deepEqual(calls[0], { path: '/api/cases', body: input });
    const invitation = await issueCaseInvitation(created.case_id, input.email);
    assert.equal(invitation.invite_url, 'http://localhost:3000/invite/synthetic-token');
    assert.deepEqual(calls[1], { path: '/api/cases/cas-regression/invitations', body: { recipient_email: input.email } });
  } finally { globalThis.fetch = original; }
});

test('late authentication response cannot overwrite a newer tenant refresh', async () => {
  const requests = new LatestRequest();
  const old = requests.begin();
  let release!: (value: string) => void;
  let account = 'tenant-A';
  const delayed = new Promise<string>(resolve => { release = resolve; }).then(value => {
    if (old.isCurrent()) account = value;
  });
  const current = requests.begin();
  assert.equal(old.signal.aborted, true);
  if (current.isCurrent()) account = 'tenant-B';
  release('tenant-A');
  await delayed;
  assert.equal(account, 'tenant-B');
});

test('logout invalidates pending refresh even when transport ignores abort', async () => {
  const requests = new LatestRequest();
  const request = requests.begin();
  let release!: () => void;
  let signedIn = true;
  const delayed = new Promise<void>(resolve => { release = resolve; }).then(() => {
    if (request.isCurrent()) signedIn = true;
  });
  requests.invalidate();
  signedIn = false;
  release();
  await delayed;
  assert.equal(request.signal.aborted, true);
  assert.equal(signedIn, false);
});

import { intakeResponses } from '../src/lib/onboarding.ts';
import type { Intake } from '../src/lib/types.ts';

test('native intake serialization preserves dates, zero, false and cleared answers', () => {
  const schema: Intake['schema'] = { title: 'Test', description: '', steps: [{ step_key: 'identity', title: 'Identity', fields: [
    { field_key: 'dob', label: 'Date', type: 'date' },
    { field_key: 'amount', label: 'Amount', type: 'number' },
    { field_key: 'esg', label: 'ESG', type: 'boolean' },
    { field_key: 'name', label: 'Name', type: 'string' },
  ] }] };
  const form = new FormData();
  form.set('identity.dob', '1985-01-02');
  form.set('identity.amount', '0');
  form.set('identity.name', '');
  assert.deepEqual(intakeResponses(schema, form).map(item => item.field_value), ['1985-01-02', 0, false, null]);
  form.set('identity.esg', 'on');
  assert.equal(intakeResponses(schema, form)[2].field_value, true);
});

import { availableRoles, dashboardStats, roleProfiles } from '../src/lib/dashboard.ts';

test('dashboard role views only expose memberships and grants in the active tenant', () => {
  const account = {
    session: { active_tenant_id: 'tenant-a' },
    staff_memberships: [
      { tenant_id: 'tenant-a', roles: ['AdviserOperator', 'TenantAdmin'] },
      { tenant_id: 'tenant-b', roles: ['ComplianceOfficer', 'Auditor'] },
    ], portal_grants: [{ tenant_id: 'tenant-b' }],
  } as Account;
  assert.deepEqual(availableRoles(account), ['AdviserOperator', 'TenantAdmin']);
  account.portal_grants.push({ tenant_id: 'tenant-a' } as Account['portal_grants'][number]);
  assert.deepEqual(availableRoles(account), ['AdviserOperator', 'TenantAdmin', 'Client']);
  account.session.active_tenant_id = 'tenant-b';
  assert.deepEqual(availableRoles(account), ['ComplianceOfficer', 'Auditor', 'Client']);
  assert.equal(Object.keys(roleProfiles).length, 6);
  assert.equal(availableRoles(null).length, 0);
});

test('dashboard pipeline metrics derive from actual case states', () => {
  const cases = ['Draft', 'InProgress', 'ChangesRequested', 'Submitted', 'UnderReview', 'Approved', 'Rejected'].map(case_state => ({ case_state })) as import('../src/lib/types.ts').CaseSummary[];
  assert.deepEqual(dashboardStats(cases), { total: 7, active: 3, submitted: 2, corrections: 1, approved: 1 });
  assert.deepEqual(dashboardStats([]), { total: 0, active: 0, submitted: 0, corrections: 0, approved: 0 });
});

import { canReviewAction, type ReviewDetail } from '../src/lib/review.ts';
test('formal review controls require server permissions, correct state and activation readiness', () => {
  const review = { state:'Submitted', reviewer_id:'reviewer', compliance_id:'compliance', snapshot_hash:'hash', is_intake_only:false, approval_missing:[], allowed_actions:['ASSIGN_REVIEW','BEGIN_REVIEW','REQUEST_CHANGES','APPROVE','SUBMIT'] } as unknown as ReviewDetail;
  assert.equal(canReviewAction(review,'BEGIN_REVIEW'),true);
  assert.equal(canReviewAction({...review,reviewer_id:null},'BEGIN_REVIEW'),false);
  assert.equal(canReviewAction(review,'APPROVE'),false);
  const under={...review,state:'UnderReview'};
  assert.equal(canReviewAction(under,'REQUEST_CHANGES'),true);
  assert.equal(canReviewAction(under,'APPROVE'),true);
  assert.equal(canReviewAction({...under,is_intake_only:true},'APPROVE'),false);
  assert.equal(canReviewAction({...under,approval_missing:['CHECK_MISSING']},'APPROVE'),false);
  assert.equal(canReviewAction({...under,snapshot_hash:null},'APPROVE'),false);
  assert.equal(canReviewAction({...under,allowed_actions:['VIEW']},'APPROVE'),false);
  assert.equal(canReviewAction({...review,state:'ChangesRequested'},'SUBMIT'),true);
  assert.equal(canReviewAction({...review,state:'Approved'},'ASSIGN_REVIEW'),false);
});
