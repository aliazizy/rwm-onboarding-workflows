"use client";
import Link from 'next/link';
import {useRouter, useSearchParams} from 'next/navigation';
import {useEffect, useRef, useState} from 'react';
import {useProtected} from '@/context/AuthContext';
import {useApi} from '@/lib/useApi';
import {post, describeError} from '@/lib/api';
import {activityHref, relationshipLinks} from '@/lib/navigation';
import {activityActions, browserTimezone, type Activity} from '@/lib/activities';
import type {CaseSummary} from '@/lib/types';
import {Topbar} from '@/components/Topbar';
import {AppointmentWorkflow} from '@/components/AppointmentWorkflow';
import {MeetingNotes, MeetingLink, ProposeTime, TaskEditor} from '@/components/MeetingTools';
import {Loading, Failure, Status} from '@/components/State';

interface Recipient {user_id: string; name: string; staff: boolean}
export function RelationshipWorkspace({view}: {view?: 'Task'|'Appointment'|'Notification'}) {
  const router=useRouter();
  const heading=relationshipLinks.find(link=>link.kind===view)?.label || 'Tasks, notifications & appointments';
  const {account, loading: authLoading} = useProtected(true);
  const selectedWorkflow = useSearchParams().get('workflow');
  const selectedActivity = useSearchParams().get('activity');
  const mutation = useRef<AbortController | null>(null);
  const scope = `${account?.user.user_id}:${account?.session.active_tenant_id}`;
  const {data, error, loading, reload} = useApi<{items: Activity[]}>(['/api/activities'], !!account, true);
  const {data: cases} = useApi<{cases: CaseSummary[]}>(['/api/cases'], !!account);
  const [caseId, setCaseId] = useState('');
  const {data: recipients} = useApi<{items: Recipient[]}>(['/api/activities/recipients/'+encodeURIComponent(caseId)], !!account && !!caseId);
  const [recipient, setRecipient] = useState('');
  const [kind, setKind] = useState(view === 'Appointment' ? 'Appointment' : 'Task');
  const [title, setTitle] = useState('');
  const [due, setDue] = useState('');
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState('');
  const [history, setHistory] = useState(false);
  const [tab, setTab] = useState<string>(view || 'Task');
  const [, tick] = useState(0);
  const revealedActivity = useRef('');
  useEffect(() => {
    mutation.current?.abort();setCaseId('');setRecipient('');setTitle('');setDue('');setStart('');setEnd('');setNotice('');setBusy(false);
    return () => mutation.current?.abort();
  }, [scope]);
  useEffect(() => {
    mutation.current?.abort();setTab(view || 'Task');setKind(view === 'Appointment' ? 'Appointment' : 'Task');
    setCaseId('');setRecipient('');setTitle('');setDue('');setStart('');setEnd('');setHistory(false);setEditing('');setBusy(false);
  },[view]);
  useEffect(() => {
    const reveal = (id: string, force = false) => {
      const key = `${scope}:${id}`;
      if (!force && revealedActivity.current === key) return;
      const item = data?.items.find(i => i.activity_id === id);
      if (item) {
        if(view && item.kind!==view){router.replace(activityHref(item.kind,item.activity_id));return;}
        revealedActivity.current = key;
        setTab(item.kind);
        if(['Expired','Past','Completed','Cancelled','Declined'].includes(item.display_status))setHistory(true);
        window.setTimeout(() => document.getElementById(id)?.scrollIntoView({block:'center'}), 0);
      }
    };
    const fromUrl = () => reveal(selectedActivity || decodeURIComponent(window.location.hash.slice(1)));
    const fromAssistant = (event: Event) => reveal((event as CustomEvent<{activityId: string}>).detail.activityId, true);
    fromUrl();
    window.addEventListener('hashchange', fromUrl);
    window.addEventListener('brades:activity-open', fromAssistant);
    return () => {window.removeEventListener('hashchange', fromUrl);window.removeEventListener('brades:activity-open', fromAssistant);};
  }, [data, selectedActivity, scope, view, router]);
  useEffect(() => {
    const refresh = () => {reload();tick(n=>n+1);};
    window.addEventListener('focus',refresh);window.addEventListener('brades:activities-changed',refresh);
    const timer=setInterval(refresh,15000);
    return()=>{clearInterval(timer);window.removeEventListener('focus',refresh);window.removeEventListener('brades:activities-changed',refresh);};
  },[reload]);
  const membership = account?.staff_memberships.find(m => m.tenant_id === account.session.active_tenant_id);
  const canCreate = !membership || membership.roles.some(r => ['AdviserOperator','CaseManager','ComplianceOfficer','TenantAdmin'].includes(r));
  const changed = () => {reload(); window.dispatchEvent(new Event('brades:activities-changed'));};
  const run = async (item: Activity, action: string) => {
    if(action === 'Propose time') {setEditing(item.activity_id);return;}
    setBusy(true); setNotice('');
    const controller = new AbortController();mutation.current=controller;
    try {await post('/api/activities/'+encodeURIComponent(item.activity_id)+'/actions', {action, expected_revision: item.revision}, {signal:controller.signal}); if(!controller.signal.aborted) changed();}
    catch(e) {if(!controller.signal.aborted) {setNotice(describeError(e)); reload();}}
    finally {if(!controller.signal.aborted) setBusy(false);}
  };
  if(authLoading) return <Loading />;
  if(!account) return null;
  return <main className="shell">{selectedWorkflow&&<AppointmentWorkflow key={scope+selectedWorkflow} id={selectedWorkflow}/>}<Topbar /><div className="activitiesPage"><header><p className="eyebrow">YOUR RELATIONSHIP WORKSPACE</p><h1>{heading}</h1>
    <p>{view === 'Notification' ? 'Private updates from your authorised relationships.' : `Dates and appointment times use ${browserTimezone()}. Updates stay inside your authorised cases.`}</p></header>
    {view === 'Notification' && <p className="card">Your in-app notifications and relationship updates appear here. Two-way secure conversations are not yet available.</p>}
    <button className="secondary" onClick={changed}>{view ? `Refresh ${heading.toLowerCase()}` : 'Refresh activities'}</button>
    {notice && <p role="alert" className="error">{notice}</p>}
    {canCreate && view !== 'Notification' && <section className="card"><h2>{view === 'Appointment' ? 'Request an appointment' : view === 'Task' ? 'Create a task' : 'Create a task or request an appointment'}</h2><form className="activityForm" onSubmit={async e => {
      e.preventDefault(); setBusy(true); setNotice('');
      const controller = new AbortController(); mutation.current=controller;
      try {
        await post('/api/activities', {case_id: caseId, kind, title, recipient_user_id: recipient,
          due_date: kind === 'Task' ? due : null,
          starts_at: kind === 'Appointment' ? new Date(start).toISOString() : null,
          ends_at: kind === 'Appointment' ? new Date(end).toISOString() : null}, {signal:controller.signal});
        if(!controller.signal.aborted) {setTitle(''); changed(); setTab(kind);}
      } catch(e) {if(!controller.signal.aborted) setNotice(describeError(e));} finally {if(!controller.signal.aborted) setBusy(false);}
    }}>
      <label>Case<select required value={caseId} onChange={e => {setCaseId(e.target.value); setRecipient('');}}><option value="">Select a case</option>{cases?.cases.map(c => <option key={c.case_id} value={c.case_id}>{c.party_display_name} · {c.case_id}</option>)}</select></label>
      {!view && <label>Type<select value={kind} onChange={e => {setKind(e.target.value); setRecipient('');}}><option>Task</option><option>Appointment</option></select></label>}
      <label>Title<input required maxLength={180} value={title} onChange={e => setTitle(e.target.value)} /></label>
      <label>{kind === 'Task' ? 'Assign to' : 'Invite'}<select required value={recipient} onChange={e => setRecipient(e.target.value)}><option value="">Select a user</option>{recipients?.items.filter(u => kind === 'Task' ? (!!membership || u.user_id === account.user.user_id) : (u.user_id !== account.user.user_id && (!!membership || u.staff))).map(u => <option key={u.user_id} value={u.user_id}>{u.name}</option>)}</select></label>
      {kind === 'Task' ? <label>Due date<input type="date" required value={due} onChange={e => setDue(e.target.value)} /></label> : <>
        <label>Starts<input type="datetime-local" required value={start} onChange={e => setStart(e.target.value)} /></label>
        <label>Ends<input type="datetime-local" required value={end} onChange={e => setEnd(e.target.value)} /></label></>}
      <button type="submit" disabled={busy || !caseId}>{kind === 'Task' ? 'Create task' : 'Request appointment'}</button>
    </form></section>}
    {tab === 'Appointment' && <label className="meetingHistoryToggle"><input type="checkbox" checked={history} onChange={e=>setHistory(e.target.checked)} /> Show meeting history</label>}
    {view ? <nav className="activityTabs" aria-label="Relationship sections">{relationshipLinks.map(l=><Link key={l.href} href={l.href} className="secondary" aria-current={view===l.kind?'page':undefined}>{l.label}</Link>)}</nav> : <nav className="activityTabs" aria-label="Activity type">{['Task','Appointment','Notification'].map(t => <button className="secondary" key={t} aria-pressed={tab === t} onClick={() => setTab(t)}>{t}s{t === 'Notification' ? ` (${data?.items.filter(i => i.kind === t && i.status === 'Unread').length || 0} unread)` : ''}</button>)}</nav>}
    {loading ? <Loading /> : error ? <Failure error={error} retry={reload} /> : <section aria-label="Your activities">
      {!data?.items.some(i => i.kind === tab && (tab !== 'Appointment' || history || !['Expired','Past','Completed','Cancelled','Declined'].includes(i.display_status))) && <p className="card">{view === 'Notification' ? 'No messages yet.' : tab === 'Appointment' && !history ? 'No upcoming appointments. Select Show meeting history to view past meetings.' : `No ${tab.toLowerCase()}s yet.`}</p>}
      {data?.items.filter(i => i.kind === tab && (tab !== 'Appointment' || history || !['Expired','Past','Completed','Cancelled','Declined'].includes(i.display_status))).map(item => <article id={item.activity_id} key={item.activity_id} className="card activityCard">
        <h2>{item.title}</h2><Status value={item.display_status} />
        <p>{item.client_name} · {item.due_date ? `Due ${item.due_date}` : item.starts_at ? `${new Date(item.starts_at).toLocaleString()} – ${new Date(item.ends_at!).toLocaleTimeString()}` : 'In-app notification'}</p>
        {item.kind === 'Notification' && item.meeting_data?.activity_id && <Link href={activityHref(data?.items.find(i=>i.activity_id===item.meeting_data?.activity_id)?.kind||'',item.meeting_data.activity_id)}>Open related activity</Link>}
        {item.source_meeting_id && <MeetingLink id={item.source_meeting_id} />}
        {item.kind === 'Task' && <p>Assigned to {item.recipient_name || item.recipient_user_id}{item.status === 'Open' && item.due_date && new Date(item.due_date+'T23:59:59') < new Date() ? ' · Overdue' : ''}</p>}
        {item.kind === 'Appointment' && <p>{item.creator_name || 'Organiser'} ↔ {item.recipient_name || 'Invitee'}{item.status === 'Requested' ? ((item.meeting_data?.response_user_id || item.recipient_user_id) === account.user.user_id ? ' · Awaiting your response' : ' · Awaiting the other participant') : ''}</p>}
        <Link href={'/submission/'+encodeURIComponent(item.case_id)}>Open linked case</Link>
        <div className="actions">{activityActions(item, account.user.user_id).map(action => <button key={action} className="secondary" disabled={busy} onClick={() => void run(item,action)}>{action === 'Read' ? 'Mark as read' : action}</button>)}</div>
        {editing === item.activity_id && item.kind === 'Appointment' && <ProposeTime key={item.revision} item={item} onChanged={()=>{setEditing('');changed();}} />}
        {item.kind === 'Task' && item.status === 'Open' && item.created_by === account.user.user_id && <details><summary>Edit owner or deadline</summary><TaskEditor key={item.revision} item={item} onChanged={changed}/></details>}
        {item.kind === 'Appointment' && item.status === 'Completed' && <MeetingNotes item={item} onChanged={changed} />}
      </article>)}
    </section>}
  </div></main>;
}
