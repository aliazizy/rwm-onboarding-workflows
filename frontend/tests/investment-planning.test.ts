import test from 'node:test';
import assert from 'node:assert/strict';
import {allocationTotal,emptyInvestmentPlan} from '../src/lib/investment-planning.ts';
test('reported preferences preserve explicit values but never infer investable assets or choose a portfolio',()=>{
 const draft=emptyInvestmentPlan({risk_tolerance:'Moderate',investment_horizon_years:10,investment_objective:'BalancedGrowth',esg_preference:false,estimated_net_worth:900000});
 assert.equal(draft.horizon_years,10);assert.equal(draft.investment_amount,0);assert.equal(allocationTotal(draft.allocation),0);assert.equal(draft.risk_profile,'Moderate');
 assert.equal(emptyInvestmentPlan({}).horizon_years,0);
});
test('decimal allocation percentages total without binary rounding artefacts',()=>{
 assert.equal(allocationTotal({equities:33.33,bonds:33.33,cash:33.34,alternatives:0}),100);
 assert.equal(allocationTotal({equities:50,bonds:20,cash:5,alternatives:0}),75);
});
