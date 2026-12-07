"use client";
import Link from 'next/link';
import {useSearchParams} from 'next/navigation';
import {useEffect,useRef,useState} from 'react';
import {useAuth,useProtected} from '@/context/AuthContext';
import {useApi} from '@/lib/useApi';
import {post,describeError} from '@/lib/api';
import type {CaseSummary} from '@/lib/types';
import {assetClasses,allocationTotal,emptyInvestmentPlan,illustrationTemplates,type InvestmentPlan,type PlanningDetail,type Proposal} from '@/lib/investment-planning';
import {Topbar} from './Topbar';
import {Loading,Failure,Status} from './State';
import {Icon} from './Icon';

const money=(value:number)=>new Intl.NumberFormat('en-GB',{style:'currency',currency:'GBP',maximumFractionDigits:0}).format(value);
export function InvestmentPlanningPage(){
 const {account,loading}=useProtected(true);
 if(loading)return <Loading/>;if(!account)return null;
 return <main className="shell"><Topbar/><div className="activitiesPage"><header><p className="eyebrow">PLAN WHILE YOU ONBOARD</p><h1>Goals & Planning</h1><p>Bring client goals and an illustrative investment strategy into the onboarding conversation.</p></header><InvestmentPlanning key={account.user.user_id+account.session.active_tenant_id}/></div></main>;
}

export function InvestmentPlanning({embedded=false,initialCaseId}: {embedded?:boolean;initialCaseId?:string}) {
 const {account}=useAuth();const fromUrl=useSearchParams().get('case');
 const [caseId,setCaseId]=useState(initialCaseId||fromUrl||'');
 const {data:cases,error:caseError,loading:casesLoading,reload:reloadCases}=useApi<{cases:CaseSummary[]}>(['/api/cases'],!!account);
 const {data,error,loading,reload}=useApi<PlanningDetail>(['/api/planning/'+encodeURIComponent(caseId)],!!account&&!!caseId,true);
 const selected=cases?.cases.find(c=>c.case_id===caseId);
 return <section className={embedded?'investmentPlanning embeddedPlanning':'investmentPlanning'} aria-label="Investment planning workspace">
  {embedded&&<><h3>Let’s start tailored investment planning</h3><p>I’ll help you select a client, confirm their goals and prepare an illustration. Saving and sharing require your confirmation.</p></>}
  <label>Planning client<select value={caseId} onChange={e=>setCaseId(e.target.value)}><option value="">Choose an onboarding client</option>{cases?.cases.map(c=><option key={c.case_id} value={c.case_id}>{c.party_display_name} · {c.case_state}</option>)}</select></label>
  {casesLoading&&<Loading/>}{caseError&&<Failure error={caseError} retry={reloadCases}/>}
  {!caseId&&<div className="card"><Icon name="target"/><h3>Strategy starts with the conversation</h3><p>Select an existing onboarding client. You can begin before intake is complete and clearly identify what remains unknown.</p></div>}
  {caseId&&<button className="secondary" onClick={reload}>Refresh planning record</button>}
  {caseId&&(loading?<Loading/>:error?<Failure error={error} retry={reload}/>:data?.case_id===caseId&&<ProposalWorkspace key={account?.user.user_id+':'+account?.session.active_tenant_id+':'+caseId} detail={data} name={selected?.party_display_name||'Client'} embedded={embedded} reload={reload}/>)}
 </section>;
}

function ProposalWorkspace({detail,name,embedded,reload}: {detail:PlanningDetail;name:string;embedded:boolean;reload:()=>void}) {
 const [plan,setPlan]=useState<InvestmentPlan>(()=>emptyInvestmentPlan(detail.facts));
 const [editing,setEditing]=useState<Proposal|null>(null);const [started,setStarted]=useState(false);const [step,setStep]=useState(0);
 const [reviewed,setReviewed]=useState(false);const [busy,setBusy]=useState(false);const [notice,setNotice]=useState('');
 const request=useRef<AbortController|null>(null);
 useEffect(()=>()=>request.current?.abort(),[]);
 const base='/api/planning/'+encodeURIComponent(detail.case_id);
 const total=allocationTotal(plan.allocation);
 const set=<K extends keyof InvestmentPlan>(key:K,value:InvestmentPlan[K])=>{setPlan(p=>({...p,[key]:value}));setReviewed(false);};
 const mutate=async(path:string,body:unknown,success:string)=>{
  const c=new AbortController();request.current=c;setBusy(true);setNotice('');
  try{await post(path,body,{signal:c.signal});if(!c.signal.aborted){setNotice(success);setStarted(false);setEditing(null);setReviewed(false);reload();window.dispatchEvent(new Event('brades:activities-changed'));}}
  catch(e){if(!c.signal.aborted)setNotice(describeError(e));}finally{if(!c.signal.aborted)setBusy(false);}
 };
 const canContinue=step===0?!!plan.goal.trim()&&plan.horizon_years>=1&&!!plan.risk_profile:step===1?plan.investment_amount>=1:total===100&&!!plan.rationale.trim();
 return <div className="proposalWorkspace">
  <section className="card planningContext"><div><p className="eyebrow">{name}</p><h2>Planning alongside onboarding</h2><Status value={detail.case_state}/></div><div><strong>{detail.intake_progress}%</strong><p>Intake complete</p></div><Link href={'/intake/'+encodeURIComponent(detail.case_id)}>Review intake</Link></section>
  <div className="planningNotice"><strong>Illustrative discussion only</strong><p>These asset mixes are provisional, not approved investment advice. Onboarding, suitability and compliance decisions remain separate. No trades or engagement activation occur here.</p></div>
  <details className="card"><summary>Client-reported investment preferences</summary><dl className="planningFacts">{Object.entries(detail.facts).map(([key,value])=><div key={key}><dt>{key.replaceAll('_',' ')}</dt><dd>{typeof value==='boolean'?(value?'Yes':'No'):String(value??'Not provided')}</dd></div>)}</dl><p>{detail.missing_fields.length?`Still to confirm: ${detail.missing_fields.map(k=>k.replaceAll('_',' ')).join(', ')}.`:'The configured investment-preference fields have been answered.'} These are reported preferences, not an adviser-assessed risk profile or completed suitability assessment.</p></details>
  {notice&&<p role="status" className="card">{notice}</p>}
  {detail.can_edit&&!started&&<button onClick={()=>{setPlan(emptyInvestmentPlan(detail.facts));setEditing(null);setStep(0);setStarted(true);setNotice('');setReviewed(false);}}>Start tailored investment plan</button>}
  {detail.can_edit&&started&&<form className="card proposalEditor" aria-label="Investment proposal editor" onSubmit={e=>{e.preventDefault();if(step<3){setStep(step+1);return;}void mutate(base,{proposal_id:editing?.proposal_id||null,expected_revision:editing?.revision||0,expected_case_revision:detail.case_revision,plan},'Illustrative draft saved. Review it before sharing with the client.');}}>
    <p className="eyebrow">{embedded?'ASSISTED PLANNING':'ADVISER PLANNING'} · STEP {step+1} OF 4</p>
    <h3>{['What does the client want to achieve?','What resources and flexibility should we consider?','Shape the illustrative asset mix','Review and save the proposal'][step]}</h3>
    {step===0&&<><label>Proposal title<input required maxLength={180} value={plan.title} onChange={e=>set('title',e.target.value)}/></label><label>Client goal<textarea required maxLength={2000} value={plan.goal} onChange={e=>set('goal',e.target.value)} placeholder="For example, build a retirement fund while keeping emergency cash available"/></label><label>Planning horizon (years)<input required type="number" min={1} max={100} value={plan.horizon_years||''} onChange={e=>set('horizon_years',Number(e.target.value))}/></label><label>Risk profile for discussion<select required value={plan.risk_profile} onChange={e=>set('risk_profile',e.target.value)}><option value="">Confirm a provisional profile</option>{['Conservative','Moderate','Growth','Aggressive'].map(r=><option key={r}>{r}</option>)}</select></label></>}
    {step===1&&<>{([['investment_amount','Illustrative investment amount (GBP)',1,1000000000],['monthly_contribution','Monthly contribution (GBP)',0,1000000],['liquidity_reserve','Cash reserve outside this portfolio (GBP)',0,1000000000]] as const).map(([key,label,min,max])=><label key={key}>{label}<input required type="number" step="0.01" min={min} max={max} value={plan[key]} onChange={e=>set(key,Number(e.target.value))}/></label>)}<p>Confirm these figures with the client. Net worth is not assumed to be investable cash.</p></>}
    {step===2&&<><p>Choose an example as a starting point, then adjust it. Examples are not selected automatically from the client’s reported risk preference.</p><div className="actions">{illustrationTemplates.map(t=><button type="button" className="secondary" key={t.name} onClick={()=>set('allocation',{...t.allocation})}>{t.name}</button>)}</div><div className="allocationInputs">{assetClasses.map(key=><label key={key}>{key[0].toUpperCase()+key.slice(1)} (%)<input required type="number" step="0.01" min={0} max={100} value={plan.allocation[key]} onChange={e=>set('allocation',{...plan.allocation,[key]:Number(e.target.value)})}/></label>)}</div><p role="status">Total allocation: {total}% {total===100?'':'— must equal 100%.'}</p><label>Adviser rationale and assumptions<textarea required maxLength={4000} value={plan.rationale} onChange={e=>set('rationale',e.target.value)} placeholder="Explain why this illustration supports the stated goal, its risks, and what still needs to be confirmed."/></label></>}
    {step===3&&<ProposalCard proposal={{proposal_id:'preview',revision:0,status:'Draft',source_case_revision:detail.case_revision,shared_at:null,plan}}/>}
    <div className="actions">{step>0&&<button type="button" className="secondary" disabled={busy} onClick={()=>setStep(step-1)}>Back</button>}<button type="submit" disabled={busy||!plan.title.trim()||(step<3&&!canContinue)}>{busy?'Saving…':step===3?'Confirm and save draft':'Continue planning'}</button><button type="button" className="secondary" disabled={busy} onClick={()=>setStarted(false)}>Cancel editing</button></div>
  </form>}
  <section aria-label="Investment proposals"><h2>{detail.can_edit?'Saved proposals':'Your adviser’s proposals'}</h2>{!detail.proposals.length&&<p className="card">{detail.can_edit?'No proposals yet. Start with the client’s goals during onboarding.':'Your adviser has not shared an investment illustration yet.'}</p>}
   {detail.proposals.map(proposal=><article className="card" key={proposal.proposal_id}><ProposalCard proposal={proposal}/>
    {detail.can_edit&&proposal.status==='Draft'&&<><div className="actions"><button className="secondary" disabled={busy} onClick={()=>{setPlan({...proposal.plan,allocation:{...proposal.plan.allocation}});setEditing(proposal);setStarted(true);setStep(0);setReviewed(false);}}>Edit draft</button></div>
      {proposal.source_case_revision!==detail.case_revision&&<p role="alert">Intake has changed since this draft. Review and save it again before sharing.</p>}
      <label className="consentLine"><input type="checkbox" checked={reviewed&&editing?.proposal_id===proposal.proposal_id&&!started} onChange={e=>{setEditing(proposal);setReviewed(e.target.checked);}} disabled={busy||started}/>I have reviewed this illustration and its assumptions, and want to share it for discussion.</label>
      <button disabled={busy||started||!reviewed||editing?.proposal_id!==proposal.proposal_id||proposal.source_case_revision!==detail.case_revision} onClick={()=>void mutate(base+'/'+proposal.proposal_id+'/actions',{expected_revision:proposal.revision,action:'Share',reviewed:true},'Illustration shared. The client has an in-app notification.')}>Share illustration with client</button></>}
    {detail.can_edit&&proposal.status==='Shared'&&<button className="secondary" disabled={busy} onClick={()=>void mutate(base+'/'+proposal.proposal_id+'/actions',{expected_revision:proposal.revision,action:'Withdraw',reviewed:false},'Illustration withdrawn; its published record is preserved.')}>Withdraw illustration</button>}
   </article>)}
  </section>
 </div>;
}

function ProposalCard({proposal}: {proposal:Proposal}) {
 const plan=proposal.plan;
 return <section aria-label="Proposal details"><div className="proposalCardHeading"><h3>{plan.title}</h3><Status value={proposal.status}/></div><p className="eyebrow">ILLUSTRATIVE · GBP · REVISION {proposal.revision||'PREVIEW'}</p><p>{plan.goal}</p><div className="proposalMetrics"><div><strong>{money(Number(plan.investment_amount))}</strong><span>Initial illustration</span></div><div><strong>{plan.horizon_years} years</strong><span>Planning horizon</span></div><div><strong>{plan.risk_profile}</strong><span>Provisional profile</span></div></div>
  <div className="allocationBar" aria-label="Illustrative allocation">{assetClasses.map(key=><span key={key} className={'asset-'+key} style={{flexBasis:Number(plan.allocation[key])+'%'}} title={`${key}: ${plan.allocation[key]}%`}/>)}</div><ul className="allocationLegend">{assetClasses.map(key=><li key={key}><span className={'assetDot asset-'+key}/>{key}: {plan.allocation[key]}%</li>)}</ul>
  <p>Monthly contribution: {money(Number(plan.monthly_contribution))} · Separate cash reserve: {money(Number(plan.liquidity_reserve))}</p><h4>Rationale and assumptions</h4><p className="meetingText">{plan.rationale}</p><p>Capital is at risk. No return forecast or guarantee is provided. {proposal.status==='Withdrawn'?'This illustration has been withdrawn and must not be relied on.':'This is a discussion illustration, not approval to invest.'}</p>
 </section>;
}
