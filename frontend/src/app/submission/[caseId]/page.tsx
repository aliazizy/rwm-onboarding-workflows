"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useState } from "react";
import { useProtected } from "@/context/AuthContext";
import { useApi } from "@/lib/useApi";
import {
  ApiError,
  describeError,
  getDocumentDownloadUrl,
  post,
} from "@/lib/api";
import { canAcknowledge, canEdit, canSubmit, isStaff } from "@/lib/permissions";
import { Topbar } from "@/components/Topbar";
import { CaseHeader } from "@/components/CaseHeader";
import { ConflictBanner } from "@/components/ConflictBanner";
import { Loading, Failure } from "@/components/State";
import type {
  CaseDetail,
  Document,
  Documents,
  Participant,
  Submission,
} from "@/lib/types";

function AcknowledgementCard({
  caseId,
  revision,
  participant,
  doc,
  eligible,
  signedAt,
  onSuccess,
  onConflict,
  onMessage,
}: {
  caseId: string;
  revision: number;
  participant: Participant;
  doc: Document;
  eligible: boolean;
  signedAt: string | null;
  onSuccess: () => void;
  onConflict: () => void;
  onMessage: (msg: string) => void;
}) {
  const [typedName, setTypedName] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [busy, setBusy] = useState(false);
  const fullName = `${participant.first_name} ${participant.last_name}`;

  if (signedAt) {
    return (
      <article className="card">
        <p>
          <strong>{fullName}</strong> · {doc.file_name}
        </p>
        <p className="muted">Acknowledged · {signedAt}</p>
      </article>
    );
  }

  if (!eligible) {
    return (
      <article className="card">
        <p>
          <strong>{fullName}</strong> · {doc.file_name}
        </p>
        <p className="muted">
          Waiting for this participant to acknowledge the current document.
        </p>
      </article>
    );
  }

  return (
    <form
      className="card stack acknowledgement"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        onMessage("Saving…");
        try {
          await post(
            `/api/cases/${encodeURIComponent(caseId)}/participants/${encodeURIComponent(participant.participant_id)}/acknowledgements/${encodeURIComponent(doc.document_id)}`,
            {
              expected_revision: revision,
              typed_name: typedName,
              acknowledged,
            },
          );
          onMessage("Local acknowledgement saved.");
          onSuccess();
        } catch (err) {
          if (err instanceof ApiError && err.status === 409) {
            onConflict();
            onMessage("This case changed. Reload and try again.");
          } else {
            onMessage(describeError(err));
          }
        } finally {
          setBusy(false);
        }
      }}
    >
      <p>
        <strong>{fullName}</strong> · {doc.file_name}
      </p>
      <p>
        <a href={getDocumentDownloadUrl(caseId, doc.document_id)}>
          Download exact document
        </a>
      </p>
      <label>
        Full name
        <input
          name="typed_name"
          required
          maxLength={257}
          value={typedName}
          onChange={(e) => setTypedName(e.target.value)}
        />
      </label>
      <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <input
          name="acknowledged"
          type="checkbox"
          required
          checked={acknowledged}
          onChange={(e) => setAcknowledged(e.target.checked)}
        />
        <span>
          I acknowledge this document in the local demo. This is not a legal
          e-signature.
        </span>
      </label>
      <div>
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save local acknowledgement"}
        </button>
      </div>
    </form>
  );
}

export default function SubmissionPage({
  params,
}: {
  params: Promise<{ caseId: string }>;
}) {
  const { caseId } = use(params);
  const {
    account,
    loading: authLoading,
    error: authError,
    refresh,
  } = useProtected(true);
  const router = useRouter();
  const encodedId = encodeURIComponent(caseId);
  const { data, error, loading, reload } = useApi<
    [CaseDetail, Submission, Documents]
  >(
    [
      `/api/cases/${encodedId}`,
      `/api/cases/${encodedId}/submission-requirements`,
      `/api/cases/${encodedId}/documents`,
    ],
    !!account?.session.active_tenant_id,
  );

  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"JOINT_MEMBER" | "REPRESENTATIVE">(
    "JOINT_MEMBER",
  );
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [conflict, setConflict] = useState(false);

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
        <Failure
          error={authError || error}
          retry={() => (authError ? void refresh() : reload())}
        />
      </main>
    );
  }

  if (!account || !data) return null;
  const [casePayload, subData, docsData] = data;
  const detail = casePayload;
  const editableCase = canEdit(detail) && subData.editable;
  const submittable = canSubmit(detail) && subData.editable && subData.ready;
  const staffActor = isStaff(account);

  const activeSignatureDocs = docsData.documents.filter(
    (d) =>
      !d.is_superseded && subData.signature_categories.includes(d.category),
  );
  const signingParticipants = subData.participants.filter(
    (p) => p.requires_signature,
  );

  return (
    <main className="shell" data-case={caseId}>
      <Topbar />
      <CaseHeader
        detail={detail}
        revision={subData.revision}
        current="submission"
      />

      {conflict && (
        <ConflictBanner
          onReload={() => {
            setConflict(false);
            reload();
          }}
        />
      )}

      <section className="card stack">
        <h2>Submission checklist</h2>
        <p>
          <Link href={`/review/${encodedId}`}>
            View formal review status and correction requests
          </Link>
        </p>
        <p>
          State: <strong>{subData.state}</strong> · Revision {subData.revision}
        </p>
        <ul>
          {subData.blockers.length === 0 ? (
            <li>All configured requirements are satisfied.</li>
          ) : (
            subData.blockers.map((item, idx) => (
              <li key={`${item.code}-${idx}`} style={{ margin: "8px 0" }}>
                <Link href={item.href}>{item.message}</Link>
              </li>
            ))
          )}
        </ul>
        <p className="muted">
          Verification results must come from an authorized provider or
          controlled synthetic test setup; clients cannot mark checks passed.
        </p>
        <div>
          <button
            id="submit"
            disabled={!submittable || busy}
            onClick={async () => {
              if (subData.state === "ChangesRequested") {
                router.push(`/review/${encodedId}`);
                return;
              }
              setBusy(true);
              setMessage("Saving…");
              try {
                await post(`/api/cases/${encodedId}/submit`, {
                  expected_revision: subData.revision,
                });
                setMessage("Case submitted for review.");
                reload();
              } catch (err) {
                if (err instanceof ApiError && err.status === 409) {
                  setConflict(true);
                  setMessage("This case changed. Reload and try again.");
                } else {
                  setMessage(describeError(err));
                }
              } finally {
                setBusy(false);
              }
            }}
          >
            {subData.state === "ChangesRequested"
              ? "Respond & resubmit"
              : "Submit case for review"}
          </button>
        </div>
        {message && (
          <p id="message" className="notice" role="status" aria-live="polite">
            {message}
          </p>
        )}
      </section>

      <section className="card tableWrap">
        <h2>Participants</h2>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Role</th>
              <th>Email</th>
              <th>Verification</th>
              <th>Acknowledgement</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {subData.participants.map((p) => {
              const name = `${p.first_name} ${p.last_name}`;
              return (
                <tr key={p.participant_id}>
                  <td>{name}</td>
                  <td>{p.role}</td>
                  <td>{p.email || ""}</td>
                  <td>{p.requires_kyc ? "Required" : "Optional"}</td>
                  <td>{p.requires_signature ? "Required" : "Optional"}</td>
                  <td>
                    {staffActor && editableCase && p.email && (
                      <button
                        type="button"
                        className="secondary invite"
                        disabled={busy}
                        onClick={async () => {
                          setBusy(true);
                          setMessage("Saving…");
                          try {
                            await post(`/api/cases/${encodedId}/invitations`, {
                              recipient_email: p.email,
                            });
                            setMessage(`Invitation issued to ${p.email}.`);
                            reload();
                          } catch (err) {
                            setMessage(describeError(err));
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        Issue invitation
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      {staffActor && editableCase && (
        <section className="card">
          <h2>Add a joint member or representative</h2>
          <form
            id="participant"
            className="stack"
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              setMessage("Saving…");
              try {
                await post(`/api/cases/${encodedId}/participants`, {
                  expected_revision: subData.revision,
                  first_name: firstName.trim(),
                  last_name: lastName.trim(),
                  email: email.trim(),
                  role,
                });
                setFirstName("");
                setLastName("");
                setEmail("");
                setMessage("Participant added.");
                reload();
              } catch (err) {
                if (err instanceof ApiError && err.status === 409) {
                  setConflict(true);
                  setMessage("This case changed. Reload and try again.");
                } else {
                  setMessage(describeError(err));
                }
              } finally {
                setBusy(false);
              }
            }}
          >
            <div className="formGrid">
              <label>
                First name
                <input
                  name="first_name"
                  required
                  maxLength={128}
                  value={firstName}
                  onChange={(e) => setFirstName(e.target.value)}
                />
              </label>
              <label>
                Last name
                <input
                  name="last_name"
                  required
                  maxLength={128}
                  value={lastName}
                  onChange={(e) => setLastName(e.target.value)}
                />
              </label>
            </div>
            <div className="formGrid">
              <label>
                Email
                <input
                  name="email"
                  type="email"
                  required
                  maxLength={255}
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </label>
              <label>
                Role
                <select
                  name="role"
                  value={role}
                  onChange={(e) =>
                    setRole(e.target.value as "JOINT_MEMBER" | "REPRESENTATIVE")
                  }
                >
                  <option value="JOINT_MEMBER">Joint member</option>
                  <option value="REPRESENTATIVE">Representative</option>
                </select>
              </label>
            </div>
            <div>
              <button type="submit" disabled={busy}>
                Add participant
              </button>
            </div>
          </form>
        </section>
      )}

      <section className="card stack">
        <h2>Document acknowledgements</h2>
        <p className="muted">
          Local demonstration only. No external signature provider or legal
          e-signature is connected. Replacing a document requires a new
          acknowledgement.
        </p>
        {signingParticipants.length === 0 ||
        activeSignatureDocs.length === 0 ? (
          <p>
            No acknowledgements are required by this case’s pinned workflow.
          </p>
        ) : (
          signingParticipants.flatMap((p) =>
            activeSignatureDocs.map((d) => {
              const signed = subData.signatures.find(
                (s) =>
                  s.participant_id === p.participant_id &&
                  s.document_id === d.document_id &&
                  s.document_sha256 === d.sha256,
              );
              return (
                <AcknowledgementCard
                  key={`${p.participant_id}-${d.document_id}-${d.sha256}`}
                  caseId={caseId}
                  revision={subData.revision}
                  participant={p}
                  doc={d}
                  eligible={canAcknowledge(account, detail, subData, p, d)}
                  signedAt={signed?.signed_at || null}
                  onSuccess={reload}
                  onConflict={() => setConflict(true)}
                  onMessage={setMessage}
                />
              );
            }),
          )
        )}
      </section>
    </main>
  );
}
