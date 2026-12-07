"use client";
import { use, useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { IntakeAssistant } from '@/components/IntakeAssistant';
import { isPortalClient } from '@/lib/journey';
import { useProtected } from '@/context/AuthContext';
import { useApi } from '@/lib/useApi';
import { ApiError, describeError, put } from '@/lib/api';
import { canEdit } from '@/lib/permissions';
import { intakeResponses } from '@/lib/onboarding';
import { Topbar } from '@/components/Topbar';
import { CaseHeader } from '@/components/CaseHeader';
import { ConflictBanner } from '@/components/ConflictBanner';
import { Loading, Failure } from '@/components/State';
import type { CaseDetail, Intake } from '@/lib/types';

export default function IntakePage({
  params,
}: {
  params: Promise<{ caseId: string }>;
}) {
  const { caseId } = use(params);
  const router = useRouter();
  const { account, loading: authLoading, error: authError, refresh } = useProtected(true);
  const encodedId = encodeURIComponent(caseId);
  const { data, error, loading, reload } = useApi<[CaseDetail, Intake]>(
    [`/api/cases/${encodedId}`, `/api/cases/${encodedId}/intake`],
    !!account?.session.active_tenant_id,
  );

  const [values, setValues] = useState<Record<string, string | boolean>>({});
  const [revision, setRevision] = useState<number>(1);
  const [pct, setPct] = useState<number>(0);
  const [saving, setSaving] = useState(false);
  const [statusMsg, setStatusMsg] = useState('');
  const [saveError, setSaveError] = useState('');
  const [conflict, setConflict] = useState(false);

  useEffect(() => {
    if (!data) return;
    const [, intake] = data;
    setRevision(intake.revision);
    setPct(intake.progress.completion_percentage);
    setConflict(false);
    setSaveError('');
    const nextValues: Record<string, string | boolean> = {};
    for (const step of intake.schema.steps || []) {
      for (const field of step.fields || []) {
        const key = `${step.step_key}.${field.field_key}`;
        const found = intake.responses.find(
          (r) => r.step_key === step.step_key && r.field_key === field.field_key,
        );
        if (field.type === 'boolean') {
          nextValues[key] =
            found?.field_value === true ||
            String(found?.field_value).toLowerCase() === 'true';
        } else {
          nextValues[key] =
            found?.field_value === null || found?.field_value === undefined
              ? ''
              : String(found.field_value);
        }
      }
    }
    setValues(nextValues);
  }, [data]);

  useEffect(() => {
    const saved = (event: Event) => {
      const update = (event as CustomEvent<{caseId: string; revision: number; responses: Intake['responses']}>).detail;
      if (update.caseId !== caseId) return;
      setRevision(update.revision);
      setValues(prev => ({...prev, ...Object.fromEntries(update.responses.map(r => [`${r.step_key}.${r.field_key}`, typeof r.field_value === 'boolean' ? r.field_value : String(r.field_value ?? '')]))}));
      setStatusMsg('Reviewed answers saved by your onboarding companion. Other unsaved form edits are preserved.');
      setConflict(false);
    };
    window.addEventListener('brades:intake-saved', saved);
    return () => window.removeEventListener('brades:intake-saved', saved);
  }, [caseId]);

  if (authLoading || loading) {
    return (
      <main className="shell">
        <Topbar />
        <Loading />
      </main>
    );
  }

  if (authError || error) {
    return (
      <main className="shell">
        <Topbar />
        <Failure error={authError || error} retry={() => (authError ? void refresh() : reload())} />
      </main>
    );
  }

  if (!data) return null;
  const [casePayload, intake] = data;
  const detail = casePayload;
  const isEditable = canEdit(detail);

  return (
    <main className="shell" data-screen="intake-form" data-case-id={caseId}>
      <Topbar />
      <CaseHeader detail={detail} revision={revision} current="intake" />

      <section className="card">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            marginBottom: 8,
          }}
        >
          <span>Intake Progress</span>
          <strong id="progress-pct">{pct}% Completed</strong>
        </div>
        <progress value={pct} max={100} />
      </section>

      {conflict && <ConflictBanner onReload={reload} />}
      {saveError && (
        <div className="error" role="alert">
          {saveError}
        </div>
      )}
      {statusMsg && (
        <div className="notice" role="status" aria-live="polite">
          {statusMsg}
        </div>
      )}

      {isEditable && isPortalClient(account) && <section className="card stack"><h2>A little help along the way</h2><p>Your onboarding companion can read documents with you and guide you through each question.</p><button type="button" onClick={() => window.dispatchEvent(new CustomEvent('brades:assistant-open', {detail: {onboarding: true}}))}>Continue with RWM intelligence</button></section>}

      {isEditable && !isPortalClient(account) && <IntakeAssistant key={`${account?.session.active_tenant_id}:${caseId}:${revision}`} caseId={caseId} revision={revision} schema={intake.schema} values={values} onApply={answers => {setValues(prev => ({...prev, ...answers}));setStatusMsg('AI suggestions applied to your form. Review and save your answers.');}} />}

      <form
        id="intake-form"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!isEditable) return;
          const shouldContinue = (e.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'continue';
          const formData = new FormData(e.currentTarget);
          setSaving(true);
          setSaveError('');
          setStatusMsg('');
          const responses = intakeResponses(intake.schema, formData);
          try {
            const updated = await put<{
              revision: number;
              progress?: { completion_percentage: number };
            }>(`/api/cases/${encodedId}/intake`, {
              expected_revision: revision,
              responses,
            });
            setRevision(updated.revision);
            if (updated.progress) {
              setPct(updated.progress.completion_percentage);
            }
            setStatusMsg('Draft Saved ✓');
            if (shouldContinue) router.push(`/documents/${encodedId}`);
            reload();
          } catch (err) {
            if (err instanceof ApiError && err.status === 409) {
              setConflict(true);
            } else {
              setSaveError(describeError(err));
            }
          } finally {
            setSaving(false);
          }
        }}
      >
        <fieldset disabled={!isEditable || saving}>
          {(intake.schema.steps || []).map((step, sIdx) => (
            <section
              key={step.step_key}
              id={`step-${step.step_key}`}
              className="card stack"
            >
              <div>
                <h2>
                  Step {sIdx + 1}: {step.title || step.step_key}
                </h2>
                {step.description && <p className="muted">{step.description}</p>}
              </div>
              <div className="formGrid">
                {(step.fields || []).map((field) => {
                  const key = `${step.step_key}.${field.field_key}`;
                  const id = `${step.step_key}_${field.field_key}`;
                  const currentVal = values[key];

                  return (
                    <div key={field.field_key}>
                      <label htmlFor={id}>
                        <span>
                          {field.label || field.field_key}{' '}
                          {field.required && (
                            <span style={{ color: 'var(--danger)' }}>*</span>
                          )}
                        </span>
                        {field.options ? (
                          <select
                            id={id}
                            name={key}
                            data-step={step.step_key}
                            data-field={field.field_key}
                            value={String(currentVal ?? '')}
                            onChange={(e) =>
                              setValues((prev) => ({
                                ...prev,
                                [key]: e.target.value,
                              }))
                            }
                          >
                            <option value="">-- Select --</option>
                            {field.options.map((opt) => (
                              <option key={opt} value={opt}>
                                {opt}
                              </option>
                            ))}
                          </select>
                        ) : field.type === 'boolean' ? (
                          <span
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              gap: 10,
                            }}
                          >
                            <input
                              id={id}
                              name={key}
                              type="checkbox"
                              data-step={step.step_key}
                              data-field={field.field_key}
                              checked={Boolean(currentVal)}
                              onChange={(e) =>
                                setValues((prev) => ({
                                  ...prev,
                                  [key]: e.target.checked,
                                }))
                              }
                            />
                            <span>Yes, I prefer sustainable / ESG investments</span>
                          </span>
                        ) : (
                          <input
                            id={id}
                            name={key}
                            type={
                              field.type === 'number' || field.type === 'integer'
                                ? 'number'
                                : field.type === 'email'
                                  ? 'email'
                                  : field.type === 'date'
                                    ? 'date'
                                    : 'text'
                            }
                            data-step={step.step_key}
                            data-field={field.field_key}
                            value={String(currentVal ?? '')}
                            onChange={(e) =>
                              setValues((prev) => ({
                                ...prev,
                                [key]: e.target.value,
                              }))
                            }
                          />
                        )}
                      </label>
                      {field.help_text && (
                        <small className="muted small">{field.help_text}</small>
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
          <div className="actions" style={{ justifyContent: 'flex-end' }}>
            <button type="submit" id="save-draft-btn" disabled={!isEditable || saving}>
              {saving ? 'Saving…' : 'Save Draft'}
            </button>
            <button type="submit" value="continue" disabled={!isEditable || saving}>Save and continue</button>
          </div>
        </fieldset>
      </form>
    </main>
  );
}
