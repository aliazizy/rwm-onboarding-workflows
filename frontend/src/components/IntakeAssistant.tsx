"use client";
import { useEffect, useRef, useState } from 'react';
import { api, post, describeError } from '@/lib/api';
import type { Intake } from '@/lib/types';

type Suggestion = {step_key: string; field_key: string; field_value: string | number; source: {name: string; page: number; quote: string}};
const keyOf = (s: Suggestion) => `${s.step_key}.${s.field_key}`;
const encode = (file: File) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(',')[1]);
  reader.onerror = () => reject(new Error('Unable to read the selected file'));
  reader.readAsDataURL(file);
});

export function IntakeAssistant({caseId, revision, schema, values, onApply, singleDocument = false, onExtract}: {
  caseId: string; revision: number; schema: Intake['schema'];
  values: Record<string, string | boolean>;
  onApply: (answers: Record<string, string>) => void | Promise<void>;
  singleDocument?: boolean; onExtract?: () => void;
}) {
  const [capability, setCapability] = useState<{enabled: boolean; provider: string} | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [extracted, setExtracted] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [selected, setSelected] = useState<Record<string, number>>({});
  const controller = useRef<AbortController | null>(null);
  const endpoint = `/api/cases/${encodeURIComponent(caseId)}/intake-assistant`;
  useEffect(() => {
    const abort = new AbortController();
    api<{enabled: boolean; provider: string}>(endpoint, {signal: abort.signal})
      .then(setCapability).catch(e => {if (!abort.signal.aborted) setError(describeError(e));});
    return () => {abort.abort(); controller.current?.abort();};
  }, [endpoint]);
  return <section className="card stack" aria-labelledby="intake-assistant-heading">
    <div><p className="muted small">OPTIONAL DOCUMENT ASSISTANCE</p><h2 id="intake-assistant-heading">Let’s read your document</h2>
    <p>Upload PDFs, JPGs or PNGs (5 MB each). We suggest answers; you decide what is saved.</p>
    <p className="muted small">Up to 10 pages per PDF and 20 pages per batch. Files are processed temporarily, not saved to your document vault. Preferences, declarations and verification remain your responsibility.</p></div>
    {capability && !capability.enabled && <p className="notice">Document assistance is not configured for this workspace. You can fill in and save the form manually.</p>}
    {capability?.enabled && <>
      <label>Choose documents<input type="file" multiple={!singleDocument} accept="application/pdf,image/jpeg,image/png" disabled={busy || (singleDocument && extracted)} onChange={e => {
        const next = [...files, ...Array.from(e.target.files || [])]; e.target.value = '';
        if (next.length > (singleDocument ? 1 : 5) || next.some(f => f.size === 0 || f.size > 5 * 1024 * 1024 || !/\.(pdf|png|jpe?g)$/i.test(f.name))) {
          setError(singleDocument ? 'Choose one PDF, JPG or PNG file, at most 5 MB.' : 'Choose up to five PDF, JPG or PNG files, at most 5 MB each.'); return;
        }
        setFiles(next); setError(''); setSuggestions([]); setSelected({}); setMessage('');
      }}/></label>
      {files.map((f, i) => <div className="actions" key={`${f.name}-${i}`}><span>{f.name} · {(f.size / 1024).toFixed(0)} KB</span><button type="button" className="secondary" disabled={busy || (singleDocument && extracted)} onClick={() => {setFiles(files.filter((_, n) => n !== i));setSuggestions([]);setSelected({});}}>Remove {f.name}</button></div>)}
      <label className="actions"><input type="checkbox" checked={consent} disabled={busy} onChange={e => setConsent(e.target.checked)}/>I agree to send these documents to the configured AI provider ({capability.provider}) to suggest intake answers. I will review the results.</label>
      <div className="actions"><button type="button" disabled={busy || (singleDocument && extracted) || !consent || files.length === 0} onClick={async () => {
        controller.current?.abort(); const abort = new AbortController(); controller.current = abort;
        setBusy(true);setError('');setMessage('');setSuggestions([]);setSelected({});
        try {
          const payload = await Promise.all(files.map(async file => ({name: file.name, content: await encode(file)})));
          if (abort.signal.aborted) return;
          const result = await post<{revision: number; suggestions: Suggestion[]}>(endpoint, {expected_revision: revision, consent: true, files: payload}, {signal: abort.signal});
          if (abort.signal.aborted) return;
          setExtracted(true);onExtract?.();
          setSuggestions(result.suggestions);
          setMessage(result.suggestions.length ? 'Review and select the answers below. Nothing has been saved.' : 'No supported answers were found. Try clearer documents or continue manually.');
        } catch (e) {if (!abort.signal.aborted) setError(describeError(e));}
        finally {if (!abort.signal.aborted) setBusy(false);}
      }}>{busy ? 'Reading documents…' : 'Extract suggested answers'}</button>
      {busy && <button type="button" className="secondary" onClick={() => {controller.current?.abort();setBusy(false);setMessage('Stopped waiting. You can continue manually.');}}>Continue manually</button>}</div>
    </>}
    {error && <p className="error" role="alert">{error}</p>}
    {message && <p className="notice" role="status">{message}</p>}
    {schema.steps.map(step => {
      const rows = suggestions.map((s, i) => ({s, i})).filter(({s}) => s.step_key === step.step_key);
      if (!rows.length) return null;
      return <section className="stack" key={step.step_key}><h3>{step.title}</h3>{rows.map(({s, i}) => {
        const key = keyOf(s); const field = step.fields.find(f => f.field_key === s.field_key)!;
        const conflict = suggestions.filter(x => keyOf(x) === key).length > 1;
        return <div className="card stack" key={i}>
          <label className="actions"><input type="checkbox" checked={selected[key] === i} onChange={e => setSelected(prev => {const next = {...prev}; if(e.target.checked) next[key] = i; else delete next[key]; return next;})}/>Use {field.label}{values[key] !== '' && values[key] !== undefined ? ' — replace the existing answer' : ''}</label>
          {conflict && <p className="notice">Documents disagree. Choose one answer for this field.</p>}
          {values[key] !== '' && values[key] !== undefined && <p className="muted small">Current form answer: {String(values[key])}</p>}
          <label>Edit suggested {field.label}{field.options ? <select value={String(s.field_value)} onChange={e => setSuggestions(prev => prev.map((x, n) => n === i ? {...x, field_value: e.target.value} : x))}>{field.options.map(o => <option key={o}>{o}</option>)}</select> :
          <input type={field.type === 'number' || field.type === 'integer' ? 'number' : field.type === 'date' ? 'date' : field.type === 'email' ? 'email' : 'text'} value={s.field_value} onChange={e => setSuggestions(prev => prev.map((x, n) => n === i ? {...x, field_value: e.target.value} : x))}/>}</label>
          <p className="muted small">Source: {s.source.name}, page {s.source.page}</p><blockquote>{s.source.quote}</blockquote>
        </div>;
      })}</section>;
    })}
    {suggestions.length > 0 && <button type="button" disabled={busy || Object.keys(selected).length === 0} onClick={async () => {
      const answers: Record<string,string> = {};
      for (const [key, i] of Object.entries(selected)) answers[key] = String(suggestions[i].field_value);
      setBusy(true);setError('');
      try {
        await onApply(answers);
        setSelected({});setSuggestions([]);setFiles([]);setConsent(false);
        setMessage(singleDocument ? 'Your reviewed answers are saved.' : 'Selected answers added to the form. Review remaining questions, then save.');
      } catch (e) { if (!singleDocument) setError(describeError(e)); }
      finally { setBusy(false); }
    }}>{singleDocument ? 'Confirm and save selected answers' : 'Apply selected answers to form'}</button>}
  </section>;
}
