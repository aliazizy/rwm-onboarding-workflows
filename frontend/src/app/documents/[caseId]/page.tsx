"use client";
import { use, useRef, useState } from 'react';
import { useProtected } from '@/context/AuthContext';
import { useApi } from '@/lib/useApi';
import {
  ApiError,
  describeError,
  getDocumentDownloadUrl,
  post,
  uploadCaseDocument,
} from '@/lib/api';
import { canEdit, canReviewDocument } from '@/lib/permissions';
import { Topbar } from '@/components/Topbar';
import { CaseHeader } from '@/components/CaseHeader';
import { ConflictBanner } from '@/components/ConflictBanner';
import { Loading, Failure, Status, human } from '@/components/State';
import type { CaseDetail, Document, Documents } from '@/lib/types';

function ReviewForm({
  caseId,
  revision,
  doc,
  onSuccess,
  onConflict,
  onMessage,
}: {
  caseId: string;
  revision: number;
  doc: Document;
  onSuccess: () => void;
  onConflict: () => void;
  onMessage: (msg: string) => void;
}) {
  const [decision, setDecision] = useState<'Accepted' | 'ChangesRequested'>('Accepted');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);

  return (
    <form
      className="stack"
      style={{ minWidth: 230 }}
      onSubmit={async (e) => {
        e.preventDefault();
        const trimmed = reason.trim();
        if (decision === 'ChangesRequested' && !trimmed) {
          onMessage('Enter a reason so the client knows what to replace.');
          return;
        }
        setBusy(true);
        onMessage('Saving decision…');
        try {
          await post(
            `/api/cases/${encodeURIComponent(caseId)}/documents/${encodeURIComponent(doc.document_id)}/review`,
            {
              expected_revision: revision,
              decision,
              reason: trimmed,
            },
          );
          onMessage('Decision saved.');
          onSuccess();
        } catch (err) {
          if (err instanceof ApiError && err.status === 409) {
            onConflict();
            onMessage('This document or case changed. Reload before reviewing.');
          } else {
            onMessage(describeError(err));
          }
        } finally {
          setBusy(false);
        }
      }}
    >
      <label>
        Decision
        <select
          name="decision"
          value={decision}
          onChange={(e) =>
            setDecision(e.target.value as 'Accepted' | 'ChangesRequested')
          }
        >
          <option value="Accepted">Accept evidence</option>
          <option value="ChangesRequested">Request replacement</option>
        </select>
      </label>
      <label>
        Reason (required for a replacement request)
        <textarea
          name="reason"
          maxLength={2000}
          rows={3}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
      <button type="submit" disabled={busy}>
        {busy ? 'Saving…' : 'Save decision'}
      </button>
    </form>
  );
}

export default function DocumentsPage({
  params,
}: {
  params: Promise<{ caseId: string }>;
}) {
  const { caseId } = use(params);
  const { account, loading: authLoading, error: authError, refresh } = useProtected(true);
  const encodedId = encodeURIComponent(caseId);
  const { data, error, loading, reload } = useApi<[CaseDetail, Documents]>(
    [`/api/cases/${encodedId}`, `/api/cases/${encodedId}/documents`],
    !!account?.session.active_tenant_id,
  );

  const [category, setCategory] = useState('');
  const [predecessorId, setPredecessorId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [message, setMessage] = useState('');
  const [conflict, setConflict] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const uploadFormRef = useRef<HTMLFormElement>(null);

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
  const [casePayload, docsData] = data;
  const detail = casePayload;
  const isEditable = canEdit(detail) && docsData.editable;
  const selectedCategory =
    category || docsData.requirements[0]?.category || 'identity';
  const corrections = docsData.documents.filter(
    (d) => !d.is_superseded && d.review_status === 'ChangesRequested' && d.review,
  );

  const labels: Record<string, string> = {
    AwaitingReview: 'Uploaded · awaiting review',
    Accepted: 'Accepted',
    ChangesRequested: 'Replacement requested',
  };

  return (
    <main className="shell" data-case={caseId}>
      <Topbar />
      <CaseHeader detail={detail} revision={docsData.revision} current="documents" />

      {conflict && (
        <ConflictBanner
          onReload={() => {
            setConflict(false);
            reload();
          }}
        />
      )}

      <section className="card">
        <h2>Required evidence</h2>
        <ul>
          {docsData.requirements.map((r) => (
            <li key={r.category} style={{ margin: '8px 0' }}>
              <strong>{human(r.category)}</strong>:{' '}
              <Status value={r.review_status} />
            </li>
          ))}
        </ul>
        <p className="muted">
          Each document version needs an adviser decision. Replacement files return to awaiting
          review.
        </p>
      </section>

      {corrections.length > 0 && (
        <section className="card warning" role="region" aria-label="Changes requested">
          <h2>Changes requested</h2>
          <ul>
            {corrections.map((d) => (
              <li key={d.document_id} style={{ margin: '8px 0' }}>
                <strong>{d.file_name}</strong>: {d.review?.reason}{' '}
                <a href={`#doc-${d.document_id}`}>View document and replace</a>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card">
        <h2>Upload or replace a document</h2>
        <p className="muted">PDF, PNG or JPEG · maximum 5 MiB</p>
        <form
          id="upload"
          ref={uploadFormRef}
          className="stack"
          onSubmit={async (e) => {
            e.preventDefault();
            const file = fileRef.current?.files?.[0];
            if (!file) return;
            setUploading(true);
            setMessage('Uploading…');
            setConflict(false);
            try {
              await uploadCaseDocument({
                caseId,
                expectedRevision: docsData.revision,
                category: selectedCategory,
                file,
                predecessorId,
              });
              setPredecessorId(null);
              if (fileRef.current) fileRef.current.value = '';
              setMessage('Document uploaded.');
              reload();
            } catch (err) {
              if (err instanceof ApiError && err.status === 409) {
                setConflict(true);
                setMessage('This case changed. Reload before uploading.');
              } else {
                setMessage(describeError(err));
              }
            } finally {
              setUploading(false);
            }
          }}
        >
          <fieldset disabled={!isEditable || uploading} className="stack">
            <label htmlFor="category">
              Document category
              <select
                id="category"
                value={selectedCategory}
                onChange={(e) => setCategory(e.target.value)}
              >
                {docsData.requirements.map((r) => (
                  <option key={r.category} value={r.category}>
                    {human(r.category)}
                  </option>
                ))}
              </select>
            </label>
            <label htmlFor="file">
              File
              <input
                id="file"
                ref={fileRef}
                type="file"
                accept="application/pdf,image/png,image/jpeg"
                required
              />
            </label>
            {predecessorId && (
              <p id="replacement" className="notice" role="status">
                Replacing the selected document. Its previous version will remain in history.
              </p>
            )}
            <div className="actions">
              <button type="submit" disabled={!isEditable || uploading}>
                {uploading ? 'Uploading…' : 'Upload document'}
              </button>
              <button
                type="button"
                id="reset"
                className="secondary"
                onClick={() => setPredecessorId(null)}
              >
                Cancel replacement
              </button>
            </div>
          </fieldset>
        </form>
        {message && (
          <p id="message" className="notice" role="status" aria-live="polite">
            {message}
          </p>
        )}
      </section>

      <section className="card tableWrap">
        <h2>Documents and history</h2>
        <table>
          <thead>
            <tr>
              <th>Category</th>
              <th>File</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {docsData.documents.length === 0 ? (
              <tr>
                <td colSpan={4} className="muted">
                  No documents uploaded yet.
                </td>
              </tr>
            ) : (
              docsData.documents.map((d) => {
                const statusLabel = d.is_superseded
                  ? 'Replaced'
                  : labels[d.review_status] || d.review_status;

                return (
                  <tr key={d.document_id} id={`doc-${d.document_id}`}>
                    <td>{human(d.category)}</td>
                    <td>
                      <a href={getDocumentDownloadUrl(caseId, d.document_id)}>
                        {d.file_name}
                      </a>
                    </td>
                    <td>
                      <p>
                        <Status value={d.is_superseded ? 'Replaced' : d.review_status} />{' '}
                        {statusLabel}
                      </p>
                      {d.review && (
                        <>
                          <p className="small muted">
                            {labels[d.review.decision] || d.review.decision} ·{' '}
                            {d.review.reviewer_name} · {d.review.reviewed_at}
                          </p>
                          {d.review.reason && (
                            <p style={{ whiteSpace: 'pre-wrap' }}>
                              {d.review.reason}
                            </p>
                          )}
                          {d.review.decision === 'ChangesRequested' && (
                            <p className="small muted">
                              {d.review.replacement_document_id
                                ? 'Replacement received'
                                : 'Please replace this document using the reason above.'}
                            </p>
                          )}
                        </>
                      )}
                      {d.correction_request_id && (
                        <p className="small muted">
                          Replacement for a correction request · previous decision retained in
                          history.
                        </p>
                      )}
                    </td>
                    <td>
                      <div className="stack">
                        {isEditable && !d.is_superseded && (
                          <button
                            type="button"
                            className="secondary replace"
                            onClick={() => {
                              setPredecessorId(d.document_id);
                              setCategory(d.category);
                              uploadFormRef.current?.scrollIntoView({
                                behavior: 'smooth',
                              });
                            }}
                          >
                            Replace
                          </button>
                        )}
                        {canReviewDocument(docsData, d) && (
                          <ReviewForm
                            caseId={caseId}
                            revision={docsData.revision}
                            doc={d}
                            onSuccess={reload}
                            onConflict={() => setConflict(true)}
                            onMessage={setMessage}
                          />
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </section>
    </main>
  );
}
