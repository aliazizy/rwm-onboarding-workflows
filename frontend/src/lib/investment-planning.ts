export const assetClasses = ['equities','bonds','cash','alternatives'] as const;
export type Allocation = Record<typeof assetClasses[number], number>;
export interface InvestmentPlan {
  title:string;goal:string;horizon_years:number;risk_profile:string;investment_amount:number;
  monthly_contribution:number;liquidity_reserve:number;allocation:Allocation;rationale:string;
}
export interface Proposal {proposal_id:string;revision:number;status:'Draft'|'Shared'|'Withdrawn';source_case_revision:number;plan:InvestmentPlan;shared_at:string|null}
export interface PlanningDetail {case_id:string;case_revision:number;case_state:string;intake_progress:number;can_edit:boolean;facts:Record<string,unknown>;missing_fields:string[];proposals:Proposal[]}
/** Illustrative asset mixes only; these are not suitability decisions or return forecasts. */
export const illustrationTemplates = [
  {name:'Capital preservation illustration',allocation:{equities:20,bonds:60,cash:20,alternatives:0}},
  {name:'Balanced illustration',allocation:{equities:50,bonds:35,cash:10,alternatives:5}},
  {name:'Long-term growth illustration',allocation:{equities:75,bonds:15,cash:5,alternatives:5}},
];
export function allocationTotal(allocation:Allocation) {return Math.round(assetClasses.reduce((sum,key)=>sum+Number(allocation[key]||0),0)*100)/100;}
export function emptyInvestmentPlan(facts:Record<string,unknown>={}):InvestmentPlan {
 return {title:'Onboarding investment illustration',goal:typeof facts.investment_objective==='string'?facts.investment_objective:'',
  horizon_years:typeof facts.investment_horizon_years==='number'?facts.investment_horizon_years:0,
  risk_profile:typeof facts.risk_tolerance==='string'?facts.risk_tolerance:'',investment_amount:0,monthly_contribution:0,liquidity_reserve:0,
  allocation:{equities:0,bonds:0,cash:0,alternatives:0},rationale:''};
}
