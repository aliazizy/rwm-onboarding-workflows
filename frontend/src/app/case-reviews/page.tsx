"use client";
import Link from "next/link";
import { useState } from "react";
import { useProtected } from "@/context/AuthContext";
import { useApi } from "@/lib/useApi";
import { Topbar } from "@/components/Topbar";
import { Loading, Failure, Status } from "@/components/State";
import { Icon } from "@/components/Icon";
import type { CaseSummary } from "@/lib/types";
export default function CaseReviews() {
  const {
    account,
    loading: authLoading,
    error: authError,
  } = useProtected(true);
  const [filter, setFilter] = useState("all");
  const { data, error, loading, reload } = useApi<{ cases: CaseSummary[] }>(
    ["/api/cases"],
    !!account?.session.active_tenant_id,
  );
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
        <Failure error={authError || error} retry={reload} />
      </main>
    );
  const cases = (data?.cases || []).filter(
    (c) =>
      ["Submitted", "UnderReview", "ChangesRequested", "Approved"].includes(
        c.case_state,
      ) &&
      (filter === "all" || c.case_state === filter),
  );
  return (
    <main className="shell">
      <Topbar />
      <div className="pageHeader">
        <div>
          <p className="eyebrow">A CONSIDERED DECISION</p>
          <h1>Case review workspace</h1>
          <p>
            Review assignments, correction cycles and compliance decisions
            within your authorised scope.
          </p>
        </div>
        <label>
          Review status
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="all">All review stages</option>
            {["Submitted", "UnderReview", "ChangesRequested", "Approved"].map(
              (s) => (
                <option key={s} value={s}>
                  {s.replace(/([a-z])([A-Z])/g, "$1 $2")}
                </option>
              ),
            )}
          </select>
        </label>
      </div>
      <section className="caseGrid">
        {cases.length ? (
          cases.map((c) => (
            <article key={c.case_id} className="caseCard">
              <div className="caseCardTop">
                <span className="softIcon">
                  <Icon name="shield" />
                </span>
                <Status value={c.case_state} />
              </div>
              <h2>{c.party_display_name}</h2>
              <p>{c.engagement_name}</p>
              <p className="small muted">Revision {c.case_revision}</p>
              <Link
                className="button secondary"
                href={`/review/${encodeURIComponent(c.case_id)}`}
              >
                Open case review
                <Icon name="arrow" />
              </Link>
            </article>
          ))
        ) : (
          <div className="card emptyState">
            <h2>No cases in this review stage.</h2>
            <p className="muted">
              New submissions will appear here when they are within your access
              scope.
            </p>
          </div>
        )}
      </section>
    </main>
  );
}
