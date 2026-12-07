"use client";
import {useEffect,useRef,useState} from 'react';
import Link from 'next/link';
import {api,post,describeError} from '@/lib/api';
import {useAuth} from '@/context/AuthContext';
import {workflowCommand,type Workflow} from '@/lib/appointment-workflow';
import {browserTimezone} from '@/lib/activities';
import type {CaseSummary} from '@/lib/types';

/** Guided conversation: no invented dates, recipients or autonomous writes. */
export function AppointmentChat({userId,staff,initialCaseId,onClose}: {userId:string;staff:boolean;initialCaseId?:string;onClose:()=>void}) {
  const {account}=useAuth();const isAdviser=!!account?.staff_memberships.some(m=>m.tenant_id===account.session.active_tenant_id&&m.roles.includes('AdviserOperator'));
  const [cases,setCases]=useState<CaseSummary[]>([]);const [caseId,setCaseId]=useState(initialCaseId||'');
  const [people,setPeople]=useState<{user_id:string;name:string;staff:boolean}[]>([]);const [person,setPerson]=useState('');
  const [title,setTitle]=useState('');const [start,setStart]=useState('');const [end,setEnd]=useState('');
  const workflowId=useRef('');const [workflow,setWorkflow]=useState<Workflow|null>(null);
  const [step,setStep]=useState(0);const [busy,setBusy]=useState(false);const [error,setError]=useState('');const [created,setCreated]=useState('');const request=useRef<AbortController|null>(null);
  useEffect(()=>{const c=new AbortController();api<{cases:CaseSummary[]}>('/api/cases',{signal:c.signal}).then(r=>{if(!c.signal.aborted)setCases(r.cases);}).catch(e=>{if(!c.signal.aborted)setError(describeError(e));});return()=>{c.abort();request.current?.abort();};},[]);
  useEffect(()=>{setPerson('');setPeople([]);if(!caseId)return;const c=new AbortController();api<{items:typeof people}>('/api/activities/recipients/'+encodeURIComponent(caseId),{signal:c.signal}).then(r=>{if(!c.signal.aborted)setPeople(r.items.filter(p=>p.user_id!==userId&&(staff||p.staff)));}).catch(e=>{if(!c.signal.aborted)setError(describeError(e));});return()=>c.abort();},[caseId,userId,staff]);
  const chosen=people.find(p=>p.user_id===person);
  const valid=!!start&&!!end&&new Date(start)>new Date()&&new Date(end)>new Date(start)&&new Date(end).getTime()-new Date(start).getTime()<=86400000;
  return <section className="appointmentChat" aria-label="Schedule with your assistant"><h3>Let’s arrange your appointment</h3>
    <p>I’ll collect the details, then ask you to confirm before sending a request. Times use {browserTimezone()}.</p>
    {error&&<p role="alert" className="error">{error}</p>}
    {created?<><p role="status">Your appointment request is saved. The other participant has an in-app notification and can accept, decline or propose another time.</p><Link href={'/appointments?activity='+created+(workflow?'&workflow='+workflow.workflow_id:'')+'#'+created} onClick={onClose}>View appointment request</Link></>:<form onSubmit={async e=>{e.preventDefault();setError('');if(step<2){setStep(step+1);return;}const c=new AbortController();request.current=c;setBusy(true);try{
      if(step===2&&staff&&isAdviser&&chosen&&!chosen.staff){
        if(!workflowId.current)workflowId.current='wf_'+crypto.randomUUID().replaceAll('-','');
        const id=workflowId.current;
        let w=await workflowCommand(id,'Start',1,'start',{title,recipient_user_id:person,starts_at:new Date(start).toISOString(),ends_at:new Date(end).toISOString()},caseId,c.signal);
        w=await workflowCommand(id,'Prepare',w.revision,'prepare',{},undefined,c.signal);
        if(!c.signal.aborted){setWorkflow(w);setStep(3);}return;
      }
      if(step===2){setStep(3);return;}
      const result=workflow?await workflowCommand(workflow.workflow_id,'ConfirmRequest',workflow.revision,'confirm-request',{},undefined,c.signal):await post<{activity_id:string}>('/api/activities',{case_id:caseId,kind:'Appointment',title,recipient_user_id:person,starts_at:new Date(start).toISOString(),ends_at:new Date(end).toISOString()},{signal:c.signal});
      if(!c.signal.aborted){setCreated(result.activity_id||'');window.dispatchEvent(new Event('brades:activities-changed'));}}catch(e){if(!c.signal.aborted)setError(describeError(e));}finally{if(!c.signal.aborted)setBusy(false);}}}>
      {step===0&&<><p>Which client case is this meeting about?</p><label>Appointment case<select required value={caseId} onChange={e=>setCaseId(e.target.value)}><option value="">Choose case</option>{cases.map(c=><option key={c.case_id} value={c.case_id}>{c.party_display_name} · {c.case_id}</option>)}</select></label></>}
      {step===1&&<><p>Who would you like to meet?</p><label>Meeting participant<select required value={person} onChange={e=>setPerson(e.target.value)}><option value="">Choose participant</option>{people.map(p=><option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select></label>{!people.length&&<p>No eligible participants are available for this case.</p>}<label>What would you like to discuss?<input required maxLength={180} value={title} onChange={e=>setTitle(e.target.value)}/></label></>}
      {step===2&&<><p>What date and time would suit you? Please enter an exact start and end time.</p><label>Appointment start<input required type="datetime-local" value={start} onChange={e=>setStart(e.target.value)}/></label><label>Appointment end<input required type="datetime-local" value={end} onChange={e=>setEnd(e.target.value)}/></label>{start&&end&&!valid&&<p>Choose a future meeting lasting no more than 24 hours.</p>}</>}
      {step===3&&<div className="card"><h4>Review appointment request</h4><p>{title}</p><p>With {chosen?.name}</p><p>{new Date(start).toLocaleString()} – {new Date(end).toLocaleString()} ({browserTimezone()})</p>{workflow&&<p>Participant and agenda specialists have prepared this request. {workflow.payload.preparation?.agenda.availability}. This approval expires at {new Date(workflow.approval_expires_at).toLocaleTimeString()}.</p>}<p>This sends a request, not a confirmed booking. Calendar and email delivery are not connected.</p></div>}
      <div className="actions">{step>0&&<button type="button" className="secondary" disabled={busy} onClick={()=>{setWorkflow(null);workflowId.current='';setStep(step-1);}}>Back</button>}<button disabled={busy||(step===0&&!caseId)||(step===1&&(!person||!title.trim()))||(step===2&&!valid)}>{busy?'Sending…':step===3?'Confirm and send appointment request':'Continue'}</button></div>
    </form>}
    <button type="button" className="secondary" onClick={onClose}>Return to workspace</button>
  </section>;
}
