import type { Account, Intake } from './types.ts';

export const MAX_JOURNEY_DOCUMENTS = 5;
export function isPortalClient(account: Account | null) {
  const tenant = account?.session.active_tenant_id;
  return !!tenant && !!account?.portal_grants.some(g => g.tenant_id === tenant) &&
    !account.staff_memberships.some(m => m.tenant_id === tenant);
}
export function remainingQuestions(intake: Intake, skipped: string[] = []) {
  const answered = new Map(intake.responses.map(r => [`${r.step_key}.${r.field_key}`, r.field_value]));
  return intake.schema.steps.flatMap(step => step.fields.map(field => ({step, field, key: `${step.step_key}.${field.field_key}`})))
    .filter(({key}) => !skipped.includes(key) && (answered.get(key) === undefined || answered.get(key) === null || answered.get(key) === ''));
}
/** Only explicit, reviewed fields are sent: omitted fields are never cleared or inferred. */
export function reviewedResponses(schema: Intake['schema'], answers: Record<string, string>) {
  const fields = new Map<string, {step: Intake['schema']['steps'][number]; field: Intake['schema']['steps'][number]['fields'][number]}>( schema.steps.flatMap(step => step.fields.map(field => [`${step.step_key}.${field.field_key}`, {step, field}] as const)));
  return Object.entries(answers).map(([key, raw]) => {
    const item = fields.get(key);
    if (!item) throw new Error('This answer is not in the current workflow. Reload your intake.');
    const {step, field} = item;
    if (!raw.trim()) throw new Error(`Enter an answer for ${field.label}, or skip it for now.`);
    let value: string | number | boolean = raw;
    if (field.type === 'number' || field.type === 'integer') {
      value = Number(raw);
      if (!Number.isFinite(value) || (field.type === 'integer' && !Number.isInteger(value))) throw new Error(`Enter a valid ${field.label}.`);
    }
    if (field.type === 'boolean') {
      if (!['true', 'false'].includes(raw)) throw new Error(`Choose Yes or No for ${field.label}.`);
      value = raw === 'true';
    }
    return {step_key: step.step_key, field_key: field.field_key, field_value: value};
  });
}
