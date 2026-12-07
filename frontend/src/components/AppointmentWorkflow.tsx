"use client";
import {useEffect,useRef,useState} from 'react';
import Link from 'next/link';
import {api,describeError} from '@/lib/api';
import {workflowCommand,type Workflow} from '@/lib/appointment-workflow';

/** Database checkpoints survive tabs, sessions and server process restarts. */
export function AppointmentWorkflow({id}:{id:string}){
 const [w,setW]=useState<Workflow|null>(null);const [error,setError]=useState('');const [busy,setBusy]=useState(false);
 const [consent,setConsent]=useState(false);const [people,setPeople]=useState<{user_id:string;name:string}[]>([]);
 const [tasks,setTasks]=useState<{title:string;source_quote:string;recipient_user_id:string;due_date:string;selected:boolean}[]>([]);
 const pending=useRef<AbortController|null>(null);const confirmKey=useRef('');
 useEffect(()=>{const c=new AbortController();pending.current=c;setW(null);setTasks([]);setError('');
 api<Workflow>('/api/appointment-workflows/'+encodeURIComponent(id),{signal:c.signal}).then(async value=>{
 if(c.signal.aborted)return;setW(value);
 const recipients=await api<{items:typeof people}>('/api/activities/recipients/'+encodeURIComponent(value.case_id),{signal:c.signal});
 if(!c.signal.aborted)setPeople(recipients.items);
 }).catch(e=>{if(!c.signal.aborted)setError(describeError(e));});return()=>pending.current?.abort();},[id]);
 useEffect(()=>{confirmKey.current='';setTasks((w?.payload.draft?.tasks||[]).map(t=>({...t,recipient_user_id:'',due_date:'',selected:true})));},[w?.revision,w?.payload.draft]);
 const run=async(action:string,data:unknown={},key?:string)=>{if(!w)return;const c=new AbortController();pending.current=c;setBusy(true);setError('');
 try{const value=await workflowCommand(id,action,w.revision,key||crypto.randomUUID(),data,undefined,c.signal);if(!c.signal.aborted){setW(value);window.dispatchEvent(new Event('brades:activities-changed'));}}
 catch(e){if(!c.signal.aborted)setError(describeError(e));}finally{if(!c.signal.aborted)setBusy(false);}};
 const reload=async()=>{const c=new AbortController();pending.current?.abort();pending.current=c;setBusy(true);setError('');try{const value=await api<Workflow>('/api/appointment-workflows/'+encodeURIComponent(id),{signal:c.signal});if(!c.signal.aborted)setW(value);}catch(e){if(!c.signal.aborted)setError(describeError(e));}finally{if(!c.signal.aborted)setBusy(false);}};
 const selected=tasks.filter(t=>t.selected);
 return <section className="card" aria-label="Durable appointment workflow"><h2>Appointment assistant workflow</h2>
 {error&&<p role="alert">{error}</p>}{w&&<><p role="status">{w.state} · revision {w.revision}</p>
 <p>Your progress is saved. Human confirmations are required before appointment requests and follow-up tasks are created.</p>
 {['Preparing','Ready'].includes(w.state)&&<div className="card"><h3>Review saved appointment request</h3><p>{String(w.payload.request.title||'Appointment')}</p><p>Recipient: {String(w.payload.request.recipient_user_id||'')}</p><p>{String(w.payload.request.starts_at||'')} – {String(w.payload.request.ends_at||'')}</p><p>Calendar availability has not been checked. Approval expires at {new Date(w.approval_expires_at).toLocaleString()}.</p><button disabled={busy} onClick={()=>run('Prepare')}>{w.state==='Preparing'?'Prepare participant and agenda details':'Refresh preparation and approval window'}</button>{w.state==='Ready'&&<button disabled={busy||new Date(w.approval_expires_at)<=new Date()} onClick={()=>run('ConfirmRequest',{},'confirm-request')}>Confirm and send saved appointment request</button>}</div>}
 {w.activity_id&&<Link href={'/appointments?activity='+w.activity_id+'&workflow='+id+'#'+w.activity_id}>Open meeting, responses and transcript</Link>}
 {['WaitingClient','Confirmed','Completed','DraftFollowups'].includes(w.state)&&<button disabled={busy} onClick={()=>run('Sync')}>Refresh meeting response and transcript</button>}
 {w.state==='Completed'&&<><label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>Allow the configured AI provider to analyse the saved transcript, if enabled.</label><button disabled={busy} onClick={()=>run('DraftFollowups',{consent})}>Prepare draft follow-ups</button></>}
 {w.state==='DraftFollowups'&&<><p>{w.payload.draft?.notice}</p><p>{w.payload.draft?.summary}</p>
 {tasks.map((t,i)=><fieldset key={i}><legend>Draft task {i+1}</legend><label><input type="checkbox" checked={t.selected} disabled={busy} onChange={e=>setTasks(ts=>ts.map((x,j)=>j===i?{...x,selected:e.target.checked}:x))}/>Include</label>
 <label>Title<input value={t.title} disabled={busy} maxLength={180} onChange={e=>setTasks(ts=>ts.map((x,j)=>j===i?{...x,title:e.target.value}:x))}/></label><blockquote>{t.source_quote}</blockquote>
 <label>Assignment<select value={t.recipient_user_id} disabled={busy} onChange={e=>setTasks(ts=>ts.map((x,j)=>j===i?{...x,recipient_user_id:e.target.value}:x))}><option value="">Choose owner</option>{people.map(p=><option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select></label>
 <label>Deadline<input type="date" value={t.due_date} disabled={busy} onChange={e=>setTasks(ts=>ts.map((x,j)=>j===i?{...x,due_date:e.target.value}:x))}/></label></fieldset>)}
 <button disabled={busy||!selected.length||selected.some(t=>!t.title.trim()||!t.recipient_user_id||!t.due_date)} onClick={()=>{if(!confirmKey.current)confirmKey.current=crypto.randomUUID();void run('ConfirmTasks',{tasks:selected.map(({title,recipient_user_id,due_date})=>({title,recipient_user_id,due_date}))},confirmKey.current);}}>Confirm and create selected tasks</button></>}
 {w.state==='Done'&&<p>Confirmed follow-ups are saved and linked to the meeting. Replaying this confirmation does not create another set.</p>}
 <details><summary>Workflow audit history</summary>{w.events?.map((e,i)=><p key={i}>{e.action} · {new Date(e.created_at).toLocaleString()}</p>)}<button disabled={busy} onClick={()=>void reload()}>Reload saved workflow</button></details>
 </>}</section>;
}
