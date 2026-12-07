import { post } from './api.ts';

export interface NewCaseInput {
  party_name: string;
  first_name: string;
  last_name: string;
  email: string;
  onboarding_mode?: "intake" | "full";
}
export interface CreatedCase { case_id: string }
export interface IssuedInvitation { invite_url: string }

export function createOnboardingCase(input: NewCaseInput) {
  return post<CreatedCase>('/api/cases', input);
}
export function issueCaseInvitation(caseId: string, email: string) {
  return post<IssuedInvitation>(`/api/cases/${encodeURIComponent(caseId)}/invitations`, {
    recipient_email: email,
  });
}

import { draftValue } from './permissions.ts';
import type { Intake } from './types.ts';

/** Read native fields on submit, including date widgets and unchecked booleans. */
export function intakeResponses(schema: Intake['schema'], form: FormData) {
  return schema.steps.flatMap(step => step.fields.map(field => {
    const key = `${step.step_key}.${field.field_key}`;
    const raw = field.type === 'boolean' ? form.has(key) : String(form.get(key) ?? '');
    return { step_key: step.step_key, field_key: field.field_key, field_value: draftValue(field.type, raw) };
  }));
}
