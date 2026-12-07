"use client";
import Link from 'next/link';
import {useEffect,useRef,useState} from 'react';
import {api,post,describeError} from '@/lib/api';
import {activityHref} from '@/lib/navigation';
import {activityActions,type Activity} from '@/lib/activities';
import {ProposeTime} from './MeetingTools';

export function AssistantAgenda({userId,onClose}: {userId:string;onClose:()=>void}) {
  const [items,setItems]=useState<Activity[]>([]);const [error,setError]=useState('');const [editing,setEditing]=useState('');const [busy,setBusy]=useState(false);const [version,refresh]=useState(0);const request=useRef<AbortController|null>(null);
  useEffect(()=>{const c=new AbortController();api<{items:Activity[]}>('/api/activities',{signal:c.signal}).then(r=>{if(!c.signal.aborted){if(!Array.isArray(r.items))throw new Error('Unable to load activities');setItems(r.items);setError('');}}).catch(e=>{if(!c.signal.aborted){setItems([]);setError(describeError(e));}});return()=>c.abort();},[version]);
  useEffect(()=>{const change=()=>refresh(v=>v+1);window.addEventListener('brades:activities-changed',change);const t=setInterval(change,15000);return()=>{clearInterval(t);window.removeEventListener('brades:activities-changed',change);request.current?.abort();};},[]);
  const changed=()=>{setEditing('');window.dispatchEvent(new Event('brades:activities-changed'));};
  const requests=items.filter(i=>i.kind==='Appointment'&&i.status==='Requested'&&!!i.starts_at&&new Date(i.starts_at)>new Date()&&(i.meeting_data?.response_user_id||i.recipient_user_id)===userId);
  const notes=items.filter(i=>i.kind==='Notification'&&i.status==='Unread').slice(0,3);
  return <section aria-label="Assistant meeting requests and notifications">{error&&<p role="status">{error}</p>}
    {requests.slice(0,4).map(item=><article key={item.activity_id} className="card"><h4>Meeting request: {item.title}</h4><p>{new Date(item.starts_at!).toLocaleString()} · {item.client_name}</p><div className="actions">{activityActions(item,userId).map(action=><button type="button" className="secondary" key={action} disabled={busy} onClick={async()=>{if(action==='Propose time'){setEditing(item.activity_id);return;}const c=new AbortController();request.current=c;setBusy(true);setError('');try{await post('/api/activities/'+item.activity_id+'/actions',{expected_revision:item.revision,action},{signal:c.signal});if(!c.signal.aborted)changed();}catch(e){if(!c.signal.aborted){setError(describeError(e));refresh(v=>v+1);}}finally{if(!c.signal.aborted)setBusy(false);}}}>{action}</button>)}</div>{editing===item.activity_id&&<ProposeTime key={item.revision} item={item} onChanged={changed}/>}</article>)}
    {notes.map(item=><p key={item.activity_id}><Link href={activityHref(items.find(i=>i.activity_id===item.meeting_data?.activity_id)?.kind||'Notification',item.meeting_data?.activity_id||item.activity_id)} onClick={onClose}>{item.title}</Link></p>)}
    {requests.length>4&&<Link href="/appointments" onClick={onClose}>View all meeting requests</Link>}
  </section>;
}
