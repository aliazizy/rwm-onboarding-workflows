"use client";
import { use, useEffect, useState } from "react";
import Link from "next/link";
import { useProtected } from "@/context/AuthContext";
import { useApi } from "@/lib/useApi";
import { post, ApiError, describeError } from "@/lib/api";
import { canReviewAction, type ReviewDetail } from "@/lib/review";
import type { CaseDetail, Submission } from "@/lib/types";
import { Topbar } from "@/components/Topbar";
import { CaseHeader } from "@/components/CaseHeader";
import { Loading, Failure, Status, human } from "@/components/State";
import { ConflictBanner } from "@/components/ConflictBanner";
import { Icon } from "@/components/Icon";

export default function ReviewPage({
  params,
}: {
  params: Promise<{ caseId: string }>;
}) {
  const { caseId } = use(params);
  const id = encodeURIComponent(caseId);
  const {
    account,
    loading: authLoading,
    error: authError,
    refresh,
  } = useProtected(true);
  const { data, error, loading, reload } = useApi<
    [CaseDetail, ReviewDetail, Submission]
  >(
    [
      `/api/cases/${id}`,
      `/api/cases/${id}/review`,
      `/api/cases/${id}/submission-requirements`,
    ],
    !!account?.session.active_tenant_id,
  );
  const [reviewer, setReviewer] = useState("");
  const [compliance, setCompliance] = useState("");
  const [reason, setReason] = useState("");
  const [response, setResponse] = useState("");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [commandError, setCommandError] = useState("");
  const [conflict, setConflict] = useState(false);
  useEffect(() => {
    if (data) {
      setReviewer(data[1].reviewer_id || "");
      setCompliance(data[1].compliance_id || "");
    }
  }, [data]);
  if (authLoading || loading)
    return (
      <main className="shell">
        <Topbar />
        <Loading />
      </main>
    );
  if (authError || error)
    return (
      <main className="shell">
        <Topbar />
        <Failure
          error={authError || error}
          retry={() => (authError ? void refresh() : reload())}
        />
      </main>
    );
  if (!data || !account) return null;
  const [detail, review, checklist] = data;
  async function command(path: string, payload: Record<string, unknown> = {}) {
    setBusy(true);
    setCommandError("");
    setMessage("");
    try {
      await post(`/api/cases/${id}/${path}`, {
        expected_revision: review.revision,
        ...payload,
      });
      setMessage("Saved. The case and its history have been updated.");
      setConflict(false);
      setReason("");
      setResponse("");
      setNotes("");
      reload();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setConflict(true);
      else setCommandError(describeError(e));
    } finally {
      setBusy(false);
    }
  }
  const latestCorrection = [...review.history]
    .reverse()
    .find((e) => e.event_type === "ChangesRequested");
  return (
    <main className="shell">
      <Topbar />
      <CaseHeader detail={detail} revision={review.revision} current="review" />
      <div className="reviewSummary">
        <div>
          <p className="eyebrow">FORMAL CASE REVIEW</p>
          <h2>A clear path to a considered decision.</h2>
          <p>
            Follow assignments, client corrections and the final compliance
            decision.
          </p>
        </div>
        <div>
          <Status value={review.state} />
          <Status value={review.engagement_status} />
        </div>
      </div>
      {conflict && (
        <ConflictBanner
          onReload={() => {
            setConflict(false);
            reload();
          }}
        />
      )}
      {commandError && (
        <p className="error" role="alert">
          {commandError}
        </p>
      )}
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      {review.state === "ChangesRequested" && latestCorrection && (
        <section className="warning">
          <h2>Changes requested</h2>
          <p style={{ whiteSpace: "pre-wrap" }}>{latestCorrection.reason}</p>
          <div className="actions">
            <Link href={`/intake/${id}`}>Update your details</Link>
            <Link href={`/documents/${id}`}>Update documents</Link>
          </div>
        </section>
      )}
      <div className="reviewColumns">
        <div>
          <section className="card">
            <h2>Review responsibilities</h2>
            <dl className="reviewFacts">
              <div>
                <dt>Case reviewer</dt>
                <dd>{review.reviewer_name || "Awaiting assignment"}</dd>
              </div>
              <div>
                <dt>Independent compliance officer</dt>
                <dd>{review.compliance_name || "Awaiting assignment"}</dd>
              </div>
              <div>
                <dt>Engagement</dt>
                <dd>{review.engagement_status.replaceAll("_", " ")}</dd>
              </div>
            </dl>
            {canReviewAction(review, "ASSIGN_REVIEW") && (
              <form
                className="stack"
                onSubmit={(e) => {
                  e.preventDefault();
                  void command("review-assignment", {
                    reviewer_id: reviewer,
                    compliance_id: compliance,
                  });
                }}
              >
                <fieldset disabled={busy} className="stack">
                  <label>
                    Assign case reviewer
                    <select
                      required
                      value={reviewer}
                      onChange={(e) => setReviewer(e.target.value)}
                    >
                      <option value="">Choose reviewer</option>
                      {review.staff
                        .filter((s) =>
                          s.roles.some((r) =>
                            ["AdviserOperator", "CaseManager"].includes(r),
                          ),
                        )
                        .map((s) => (
                          <option key={s.membership_id} value={s.membership_id}>
                            {s.name}
                          </option>
                        ))}
                    </select>
                  </label>
                  <label>
                    Assign compliance officer
                    <select
                      required
                      value={compliance}
                      onChange={(e) => setCompliance(e.target.value)}
                    >
                      <option value="">
                        Choose independent compliance officer
                      </option>
                      {review.staff
                        .filter(
                          (s) =>
                            s.roles.includes("ComplianceOfficer") &&
                            s.membership_id !== reviewer,
                        )
                        .map((s) => (
                          <option key={s.membership_id} value={s.membership_id}>
                            {s.name}
                          </option>
                        ))}
                    </select>
                  </label>
                  {review.state === "UnderReview" && (
                    <label className="checkboxLabel">
                      <input type="checkbox" required />I understand
                      reassignment invalidates this review and returns the case
                      to Submitted.
                    </label>
                  )}
                  <button type="submit">Save review assignment</button>
                </fieldset>
              </form>
            )}
            {canReviewAction(review, "BEGIN_REVIEW") && (
              <div className="stack">
                <p>
                  Start review to lock in the current evidence snapshot. Only
                  the assigned reviewer can perform this step.
                </p>
                <button
                  disabled={busy}
                  onClick={() => void command("begin-review")}
                >
                  Begin formal review
                </button>
              </div>
            )}
          </section>
          {canReviewAction(review, "REQUEST_CHANGES") && (
            <section className="card">
              <h2>Request client corrections</h2>
              <p className="muted">
                This reason is visible to the client. The case will reopen for
                edits and must be resubmitted and reviewed again.
              </p>
              <form
                className="stack"
                onSubmit={(e) => {
                  e.preventDefault();
                  void command("corrections", { reason });
                }}
              >
                <label>
                  Client-visible correction reason
                  <textarea
                    required
                    maxLength={2000}
                    rows={4}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                <button disabled={busy || !reason.trim()}>
                  Request corrections
                </button>
              </form>
            </section>
          )}
          {canReviewAction(review, "SUBMIT") && (
            <section className="card">
              <h2>Respond and resubmit</h2>
              <p className="muted">
                Complete the requested changes and explain your response. All
                submission requirements are checked again.
              </p>
              {!checklist.ready && (
                <p className="warning">
                  There are outstanding requirements.{" "}
                  <Link href={`/submission/${id}`}>Open the checklist</Link>{" "}
                  before resubmitting.
                </p>
              )}
              <form
                className="stack"
                onSubmit={(e) => {
                  e.preventDefault();
                  void command("resubmit", { response });
                }}
              >
                <label>
                  Response to correction request
                  <textarea
                    required
                    maxLength={2000}
                    rows={4}
                    value={response}
                    onChange={(e) => setResponse(e.target.value)}
                  />
                </label>
                <button disabled={busy || !checklist.ready || !response.trim()}>
                  Resubmit for review
                </button>
              </form>
            </section>
          )}
          {review.state === "UnderReview" &&
            review.allowed_actions.includes("APPROVE") && (
              <section className="card">
                <h2>Independent compliance sign-off</h2>
                {review.is_intake_only ? (
                  <p className="warning">
                    This case is pinned to an intake-only workflow. It cannot
                    activate an engagement. Create a separate full-onboarding
                    case when activation is required.
                  </p>
                ) : (
                  <>
                    <p className="muted">
                      Approval and activation happen together. The current
                      revision, evidence snapshot, workflow requirements and
                      separation of duties are verified in one transaction.
                    </p>
                    {review.approval_missing.length > 0 && (
                      <div className="warning">
                        <p>Approval is blocked by these requirements:</p>
                        <ul>
                          {review.approval_missing.map((m) => (
                            <li key={m}>{m}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    <form
                      className="stack"
                      onSubmit={(e) => {
                        e.preventDefault();
                        void command("approve", {
                          expected_snapshot_hash: review.snapshot_hash,
                          notes,
                        });
                      }}
                    >
                      <label>
                        Client-visible sign-off notes
                        <textarea
                          required
                          maxLength={2000}
                          rows={4}
                          value={notes}
                          onChange={(e) => setNotes(e.target.value)}
                        />
                      </label>
                      <p className="small muted">
                        Evidence snapshot: <code>{review.snapshot_hash}</code>
                      </p>
                      <label className="checkboxLabel">
                        <input type="checkbox" required />I have reviewed the
                        current evidence and approve activation of this
                        engagement.
                      </label>
                      <button
                        disabled={
                          busy ||
                          !canReviewAction(review, "APPROVE") ||
                          !notes.trim()
                        }
                      >
                        Approve & activate engagement
                      </button>
                    </form>
                  </>
                )}
              </section>
            )}
          {review.state === "Approved" && (
            <section className="notice">
              <h2>Approved and activated</h2>
              <p>
                The independent compliance decision is recorded. This engagement
                is now active.
              </p>
            </section>
          )}
        </div>
        <aside>
          <section className="card">
            <div className="sectionHeading">
              <h2>Review history</h2>
              <Icon name="clock" />
            </div>
            <p className="muted small">
              A shared record of decisions, corrections and responses.
            </p>
            {review.history.length === 0 ? (
              <p>No formal review activity yet.</p>
            ) : (
              <ol className="reviewTimeline">
                {review.history.map((e) => (
                  <li key={e.event_id}>
                    <strong>{human(e.event_type)}</strong>
                    <p style={{ whiteSpace: "pre-wrap" }}>{e.reason}</p>
                    <small>
                      {e.actor_name} · Revision {e.revision}
                      <br />
                      {new Date(e.created_at).toLocaleString("en-GB")}
                    </small>
                  </li>
                ))}
              </ol>
            )}
          </section>
        </aside>
      </div>
    </main>
  );
}
