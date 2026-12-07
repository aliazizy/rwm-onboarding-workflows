import test from 'node:test';
import assert from 'node:assert/strict';
import { isPortalClient, remainingQuestions, reviewedResponses } from '../src/lib/journey.ts';
import type { Account, Intake } from '../src/lib/types.ts';
const schema: Intake['schema'] = {title:'Test',description:'',steps:[{step_key:'details',title:'Details',fields:[{field_key:'name',label:'Name',type:'string',required:true},{field_key:'income',label:'Income',type:'number'},{field_key:'years',label:'Years',type:'integer'},{field_key:'esg',label:'ESG preference',type:'boolean'}]}]};
test('review saves only explicitly selected fields, preserving unanswered preferences', () => {
  assert.deepEqual(reviewedResponses(schema, {'details.name':'Taylor'}), [{step_key:'details',field_key:'name',field_value:'Taylor'}]);
  assert.deepEqual(reviewedResponses(schema, {'details.esg':'false'})[0].field_value, false);
  assert.equal(reviewedResponses(schema, {'details.income':'85000'})[0].field_value, 85000);
  for (const answers of ([{'details.income':'NaN'},{'details.years':'1.2'},{'details.esg':'maybe'},{'details.name':' '},{'other.field':'unsafe'}] as Record<string,string>[])) assert.throws(() => reviewedResponses(schema, answers));
});
test('false is an answered preference; skipped questions can be revisited', () => {
  const intake = {schema,responses:[{step_key:'details',field_key:'esg',field_value:false}]} as Intake;
  assert.deepEqual(remainingQuestions(intake,['details.name']).map(x => x.key), ['details.income','details.years']);
  assert.ok(remainingQuestions(intake).some(x => x.key === 'details.name'));
});
test('automatic welcome is limited to current-tenant portal clients', () => {
  const account = {session:{active_tenant_id:'one'},staff_memberships:[],portal_grants:[{tenant_id:'one'}]} as unknown as Account;
  assert.equal(isPortalClient(account),true);
  assert.equal(isPortalClient({...account,staff_memberships:[{tenant_id:'one'} as Account['staff_memberships'][number]]}),false);
  assert.equal(isPortalClient({...account,session:{...account.session,active_tenant_id:'two'}}),false);
  assert.equal(isPortalClient(null),false);
});
