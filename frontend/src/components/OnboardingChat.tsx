"use client";
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { api, put, describeError } from '@/lib/api';
import { canEdit } from '@/lib/permissions';
import { MAX_JOURNEY_DOCUMENTS, remainingQuestions, reviewedResponses } from '@/lib/journey';
import type { CaseDetail, CaseSummary, Intake } from '@/lib/types';
import { IntakeAssistant } from './IntakeAssistant';

export function OnboardingChat({initialCaseId, onCase, onClose}: {
  initialCaseId?: string; onCase: (id: string) => void; onClose: () => void;
}) {
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [caseId, setCaseId] = useState(initialCaseId || '');
  const [intake, setIntake] = useState<Intake | null>(null);
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [phase, setPhase] = useState<'documents' | 'review' | 'another' | 'questions'>('documents');
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [skipped, setSkipped] = useState<string[]>([]);
  const [answer, setAnswer] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [turns, setTurns] = useState<{role: 'user' | 'assistant'; text: string}[]>([]);
  const [turn, setTurn] = useState(0);
  const [reload, setReload] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const count = counts[caseId] || 0;
  useEffect(() => {if (initialCaseId) setCaseId(initialCaseId);}, [initialCaseId]);
  useEffect(() => {
    const abort = new AbortController();
    api<{cases: CaseSummary[]}>('/api/cases', {signal: abort.signal}).then(data => {
      if (abort.signal.aborted) return;
      setCases(data.cases);
      if (!initialCaseId && data.cases.length === 1) setCaseId(data.cases[0].case_id);
    }).catch(e => {if (!abort.signal.aborted) setError(describeError(e));});
    return () => abort.abort();
  }, [initialCaseId]);
  useEffect(() => {
    controller.current?.abort();
    const abort = new AbortController(); controller.current = abort;
    setIntake(null);setDetail(null);setTurns([]);setError('');setNotice('');setAnswer('');setSkipped([]);setPhase((counts[caseId] || 0) >= MAX_JOURNEY_DOCUMENTS ? 'another' : 'documents');setBusy(false);
    if (caseId) {
      onCase(caseId);
      Promise.all([api<CaseDetail>(`/api/cases/${encodeURIComponent(caseId)}`, {signal: abort.signal}), api<Intake>(`/api/cases/${encodeURIComponent(caseId)}/intake`, {signal: abort.signal})])
        .then(([d, i]) => {if (!abort.signal.aborted) {setDetail(d);setIntake(i);}})
        .catch(e => {if (!abort.signal.aborted) setError(describeError(e));});
    }
    return () => abort.abort();
  }, [caseId, reload, onCase]);
  const missing = intake ? remainingQuestions(intake, skipped) : [];
  const question = missing[0];
  async function save(answers: Record<string, string>) {
    if (!intake || !detail || !canEdit(detail) || busy) throw new Error('This intake cannot be edited right now.');
    const abort = controller.current;
    if (!abort || abort.signal.aborted) throw new Error('Reopen your journey to continue.');
    setBusy(true);setError('');
    try {
      const responses = reviewedResponses(intake.schema, answers);
      const saved = await put<{revision: number}>(`/api/cases/${encodeURIComponent(caseId)}/intake`, {expected_revision: intake.revision, responses}, {signal: abort.signal});
      if (abort.signal.aborted) throw new Error('The journey changed. Reopen it to check your saved progress.');
      // Patch only the reviewed answers into any open form, preserving other local edits.
      window.dispatchEvent(new CustomEvent('brades:intake-saved', {detail: {caseId, revision: saved.revision, responses}}));
      const updated = await api<Intake>(`/api/cases/${encodeURIComponent(caseId)}/intake`, {signal: abort.signal});
      if (abort.signal.aborted) return;
      const labels = new Map(intake.schema.steps.flatMap(step => step.fields.map(field => [`${step.step_key}.${field.field_key}`, field.label])));
      setTurns(prev => [...prev, {role: 'user', text: 'I confirmed: ' + Object.entries(answers).map(([key, value]) => `${labels.get(key) || key}: ${value === 'true' ? 'Yes' : value === 'false' ? 'No' : value}`).join('; ')}, {role: 'assistant', text: `Your reviewed answers are saved. Intake is ${updated.progress.completion_percentage}% complete.`}]);
      setIntake(updated);setAnswer('');setNotice(`Saved. Your intake is ${updated.progress.completion_percentage}% complete.`);
    } catch (e) {
      if (!abort.signal.aborted) setError(describeError(e));
      throw e;
    } finally { if (!abort.signal.aborted) setBusy(false); }
  }
  return <section className="journeyChat stack" aria-label="Guided onboarding">
    <div className="chatMessage assistant"><span className="chatLabel">RWM</span><p>I’ll guide you through your intake, supporting documents and final checklist. You stay in control: I’ll show extracted answers for you to review and edit before saving. Your adviser handles evidence review and any required approvals.</p></div>
    {cases.length > 1 && <label>Choose your onboarding journey<select value={caseId} disabled={busy} onChange={e => setCaseId(e.target.value)}><option value="">Select a journey</option>{cases.map(c => <option key={c.case_id} value={c.case_id}>{c.party_display_name} · {c.engagement_name} · {c.case_id.slice(-6)}</option>)}</select></label>}
    {!caseId && !cases.length && !error && <p>Your authorised journeys will appear here. If you haven’t received an invitation, contact your adviser.</p>}
    {error && <div role="alert" className="error">{error}<button type="button" onClick={() => setReload(n => n + 1)}>Reload latest intake</button></div>}
    {caseId && !intake && !error && <p role="status">Opening your latest intake…</p>}
    {intake && detail && <>
      <p className="notice">{intake.schema.steps.map(s => s.title).join(' → ')} · {intake.progress.completion_percentage}% complete</p>
      {turns.map((turn, index) => <div className={`chatMessage ${turn.role}`} key={index}><span className="chatLabel">{turn.role === 'user' ? 'You' : 'RWM'}</span><p>{turn.text}</p></div>)}
      {notice && <p role="status">{notice}</p>}
      {!canEdit(detail) ? <p>This journey is currently read-only. You can view its documents and checklist below.</p> : <>
        {(phase === 'documents' || phase === 'review') && <>
          <div className="chatMessage assistant"><p>{count ? 'Let’s look at your next document.' : 'First, upload a document such as a statement or identity document. I’ll look for details that match your intake.'} You can process up to five documents during this chat. Extraction files are temporary and do not replace uploads to your document vault.</p></div>
          <IntakeAssistant key={`${caseId}:${turn}`} caseId={caseId} revision={intake.revision} schema={intake.schema} values={Object.fromEntries(intake.responses.map(r => [`${r.step_key}.${r.field_key}`, String(r.field_value ?? '')]))} singleDocument onExtract={() => {setTurns(prev => [...prev, {role: 'user', text: 'Please read this document.'}, {role: 'assistant', text: 'I’ve finished reading it. Review the suggestions below. You choose which answers to save.'}]);setPhase('review');setCounts(prev => ({...prev, [caseId]: (prev[caseId] || 0) + 1}));}} onApply={async answers => {await save(answers);setPhase('another');}} />
          <button type="button" className="secondary" disabled={busy} onClick={() => setPhase('questions')}>Continue to remaining questions</button><button type="button" className="secondary" disabled={busy} onClick={() => setPhase('another')}>Skip this document / next document</button>
        </>}
        {phase === 'another' && <div className="chatMessage assistant stack"><p>{count >= MAX_JOURNEY_DOCUMENTS ? 'We’ve reached five documents for this chat. Let’s complete the remaining questions.' : 'Do you have another document? We can use it to fill more of your intake.'} {count}/5 documents processed.</p><div className="actions">{count < MAX_JOURNEY_DOCUMENTS && <button disabled={busy} onClick={() => {setTurn(n => n + 1);setPhase('documents');}}>Upload another document</button>}<button className="secondary" disabled={busy} onClick={() => {setPhase('questions');setAnswer('');}}>Continue with remaining questions</button></div></div>}
        {phase === 'questions' && (question ? <form className="stack" onSubmit={async e => {e.preventDefault();try {await save({[question.key]: answer});} catch(e) {setError(describeError(e));}}}>
          <div className="chatMessage assistant"><span className="chatLabel">RWM · {question.step.title}</span><p>{question.field.label}{question.field.required ? ' (required)' : ' (optional)'}</p>{question.field.help_text && <p>{question.field.help_text}</p>}</div>
          <label>Your answer{question.field.options || question.field.type === 'boolean' ? <select value={answer} required disabled={busy} onChange={e => setAnswer(e.target.value)}><option value="">Choose an answer</option>{question.field.type === 'boolean' ? <><option value="true">Yes</option><option value="false">No</option></> : question.field.options?.map(o => <option key={o} value={o}>{o}</option>)}</select> : <input required disabled={busy} type={['number','integer'].includes(question.field.type) ? 'number' : question.field.type === 'date' ? 'date' : question.field.type === 'email' ? 'email' : 'text'} step={question.field.type === 'integer' ? 1 : 'any'} value={answer} onChange={e => setAnswer(e.target.value)}/>}</label>
          <div className="actions"><button disabled={busy}>{busy ? 'Saving…' : 'Confirm answer and save'}</button><button type="button" className="secondary" disabled={busy} onClick={() => {setSkipped(prev => [...prev,question.key]);setAnswer('');}}>Skip for now</button></div>
        </form> : <div className="chatMessage assistant"><p>{remainingQuestions(intake).length ? 'Your progress is saved. Some questions were skipped; you can return to them before submission.' : 'Your intake answers are saved. Next, upload your supporting evidence, then review participants, acknowledgements and the submission checklist.'} You can ask me about these steps below.</p>{skipped.length > 0 && <button onClick={() => setSkipped([])}>Return to skipped questions</button>}</div>)}
      </>}
      <div className="chatActions">{[['intake','Review full form'],['documents','Continue to documents'],['submission','Review submission checklist']].map(([route,label]) => <Link key={route} href={`/${route}/${encodeURIComponent(caseId)}`} onClick={onClose}>{label}</Link>)}</div>
    </>}
  </section>;
}
