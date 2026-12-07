"use client";
import Link from 'next/link';
import {useEffect, useRef, useState} from 'react';
import {api, post, describeError} from '@/lib/api';
import type {Activity} from '@/lib/activities';

interface Recipient {user_id: string; name: string; staff: boolean}
interface Draft {title: string; source_quote: string; recipient_user_id: string; due_date: string; selected: boolean}

export function ProposeTime({item, onChanged}: {item: Activity; onChanged: () => void}) {
  const [start,setStart]=useState(''); const [end,setEnd]=useState('');
  return <form className="activityForm" onSubmit={e => {e.preventDefault();}}>
    <p>Choose a new time. The other participant must accept it before the meeting is confirmed.</p>
    <label>Proposed start<input required type="datetime-local" value={start} onChange={e=>setStart(e.target.value)} /></label>
    <label>Proposed end<input required type="datetime-local" value={end} onChange={e=>setEnd(e.target.value)} /></label>
    <SafeMutation label="Send time proposal" path={'/api/activities/'+encodeURIComponent(item.activity_id)+'/propose-time'} body={{expected_revision:item.revision,starts_at:start ? new Date(start).toISOString():null,ends_at:end ? new Date(end).toISOString():null}} disabled={!start || !end} onChanged={onChanged} />
  </form>;
}

function SafeMutation({label,path,body,disabled,onChanged}: {label:string;path:string;body:unknown;disabled?:boolean;onChanged:()=>void}) {
  const [busy,setBusy]=useState(false);const [error,setError]=useState('');const request=useRef<AbortController|null>(null);
  useEffect(()=>()=>request.current?.abort(),[]);
  return <div><button type="button" disabled={busy||disabled} onClick={async()=>{const c=new AbortController();request.current=c;setBusy(true);setError('');try{await post(path,body,{signal:c.signal});if(!c.signal.aborted)onChanged();}catch(e){if(!c.signal.aborted)setError(describeError(e));}finally{if(!c.signal.aborted)setBusy(false);}}}>{busy?'Saving…':label}</button>{error&&<p role="alert" className="error">{error}</p>}</div>;
}

export function TaskEditor({item,onChanged}: {item:Activity;onChanged:()=>void}) {
  const [people,setPeople]=useState<Recipient[]>([]);const [user,setUser]=useState(item.recipient_user_id);const [due,setDue]=useState(item.due_date||'');
  useEffect(()=>{const c=new AbortController();api<{items:Recipient[]}>('/api/activities/recipients/'+encodeURIComponent(item.case_id),{signal:c.signal}).then(r=>{if(!c.signal.aborted)setPeople(r.items);}).catch(()=>{});return()=>c.abort();},[item.case_id]);
  return <div className="activityForm"><label>Task owner<select value={user} onChange={e=>setUser(e.target.value)}>{people.map(p=><option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select></label><label>Task deadline<input required type="date" value={due} onChange={e=>setDue(e.target.value)}/></label>
    <SafeMutation label="Save task changes" disabled={!due||!user||(user===item.recipient_user_id&&due===item.due_date)} path={'/api/activities/'+encodeURIComponent(item.activity_id)+'/task'} body={{expected_revision:item.revision,recipient_user_id:user,due_date:due}} onChanged={onChanged}/></div>;
}

export function MeetingNotes({item,onChanged}: {item:Activity;onChanged:()=>void}) {
  const [transcript,setTranscript]=useState(item.meeting_data?.transcript||'');const [summary,setSummary]=useState(item.meeting_data?.summary||'');
  const [people,setPeople]=useState<Recipient[]>([]);const [tasks,setTasks]=useState<Draft[]>([]);const [notice,setNotice]=useState('');const [busy,setBusy]=useState(false);const [consent,setConsent]=useState(false);const request=useRef<AbortController|null>(null);
  const [editRevision,setEditRevision]=useState(item.revision);
  const latestRevision=useRef(item.revision);latestRevision.current=item.revision;
  const saved=useRef({transcript:item.meeting_data?.transcript||'',summary:item.meeting_data?.summary||''});
  const base='/api/activities/'+encodeURIComponent(item.activity_id);
  useEffect(()=>{
    const incoming={transcript:item.meeting_data?.transcript||'',summary:item.meeting_data?.summary||''};
    if(incoming.transcript!==saved.current.transcript)setTasks([]);
    const edited=transcript!==saved.current.transcript||summary!==saved.current.summary;
    if(edited&&(transcript!==incoming.transcript||summary!==incoming.summary)) {
      setNotice('The meeting changed while you were editing. Your draft is preserved. Reload after copying your changes before saving.');return;
    }
    setTranscript(incoming.transcript);setSummary(incoming.summary);saved.current=incoming;setEditRevision(item.revision);setNotice('');
    // Keep the revision paired with the draft; polling cannot silently overwrite it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[item.revision,item.meeting_data?.transcript,item.meeting_data?.summary]);
  useEffect(()=>{const c=new AbortController();api<{items:Recipient[]}>('/api/activities/recipients/'+encodeURIComponent(item.case_id),{signal:c.signal}).then(r=>{if(!c.signal.aborted)setPeople(r.items);}).catch(()=>{});return()=>{c.abort();request.current?.abort();};},[item.case_id]);
  if(!item.can_manage_session) return <section aria-label="Meeting notes"><h3>Meeting notes</h3>{item.meeting_data?.transcript ? <><p className="meetingText">{item.meeting_data.summary}</p><details><summary>Read meeting transcript</summary><p className="meetingText">{item.meeting_data.transcript}</p></details><p>Saved by your adviser. Read-only.</p></>:<p>Your adviser has not published meeting notes yet.</p>}</section>;
  const dirty=transcript!==(item.meeting_data?.transcript||'')||summary!==(item.meeting_data?.summary||'');
  const selected=tasks.filter(t=>t.selected);
  return <section aria-label="Meeting notes"><h3>Transcript and follow-up tasks</h3>{typeof item.meeting_data?.workflow_id==='string'&&<Link href={'/appointments?activity='+item.activity_id+'&workflow='+item.meeting_data.workflow_id+'#'+item.activity_id}>Resume appointment assistant workflow</Link>}<p>Saved transcript and summary are visible to the other meeting participant. Only the assigned adviser can update this session.</p>
    <label>Meeting transcript<textarea disabled={busy} rows={8} maxLength={60000} value={transcript} onChange={e=>{setTranscript(e.target.value);setTasks([]);}} /></label>
    <label>Meeting summary<textarea disabled={busy} rows={4} maxLength={8000} value={summary} onChange={e=>setSummary(e.target.value)} /></label>
    <SafeMutation label="Save meeting notes" disabled={!transcript.trim()||!dirty} path={base+'/notes'} body={{expected_revision:editRevision,transcript,summary}} onChanged={onChanged}/>
    <button type="button" className="secondary" disabled={busy} onClick={()=>{const latest={transcript:item.meeting_data?.transcript||'',summary:item.meeting_data?.summary||''};setTranscript(latest.transcript);setSummary(latest.summary);saved.current=latest;setEditRevision(item.revision);setTasks([]);setNotice('');}}>Discard draft and reload saved notes</button>
    <label className="consentLine"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} />If transcript AI is enabled, I authorise sending this saved transcript to the configured provider for analysis.</label>
    <button type="button" className="secondary" disabled={busy||dirty||!item.meeting_data?.transcript} onClick={async()=>{const c=new AbortController();request.current=c;setBusy(true);setNotice('');try{const r=await post<{summary:string;tasks:{title:string;source_quote:string}[];notice:string;mode:string;source_revision:number}>(base+'/analyse',{expected_revision:item.revision,consent},{signal:c.signal});if(!c.signal.aborted){if(r.source_revision!==latestRevision.current){setTasks([]);setNotice('The meeting changed during analysis. Generate suggestions again from the latest saved transcript.');return;}setSummary(r.summary);setTasks(r.tasks.map(t=>({...t,recipient_user_id:'',due_date:'',selected:true})));setNotice(r.notice);}}catch(e){if(!c.signal.aborted)setNotice(describeError(e));}finally{if(!c.signal.aborted)setBusy(false);}}}>Generate summary and suggested tasks</button>
    {notice&&<p role="status">{notice}</p>}
    {tasks.map((task,index)=><fieldset key={index} className="card"><legend>Follow-up {index+1}</legend><label><input type="checkbox" checked={task.selected} onChange={e=>setTasks(ts=>ts.map((t,i)=>i===index?{...t,selected:e.target.checked}:t))}/> Include task</label>
      <label>Task title<input maxLength={180} value={task.title} onChange={e=>setTasks(ts=>ts.map((t,i)=>i===index?{...t,title:e.target.value}:t))}/></label><blockquote>{task.source_quote}</blockquote>
      <label>Assign follow-up<select value={task.recipient_user_id} onChange={e=>setTasks(ts=>ts.map((t,i)=>i===index?{...t,recipient_user_id:e.target.value}:t))}><option value="">Choose user</option>{people.map(p=><option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select></label>
      <label>Follow-up due date<input type="date" value={task.due_date} onChange={e=>setTasks(ts=>ts.map((t,i)=>i===index?{...t,due_date:e.target.value}:t))}/></label>
    </fieldset>)}
    {!!tasks.length&&<SafeMutation label="Confirm and create selected tasks" disabled={dirty||!selected.length||selected.some(t=>!t.title.trim()||!t.recipient_user_id||!t.due_date)} path={base+'/followups'} body={{expected_revision:item.revision,tasks:selected.map(({title,recipient_user_id,due_date})=>({title,recipient_user_id,due_date}))}} onChanged={()=>{setTasks([]);onChanged();}}/>}
    {!!tasks.length&&<p>Review and save the generated summary separately. Tasks are created only after confirmation.</p>}
  </section>;
}

export function MeetingLink({id}: {id:string}) {return <Link href={'/appointments?activity='+encodeURIComponent(id)+'#'+encodeURIComponent(id)}>Open linked meeting</Link>;}
