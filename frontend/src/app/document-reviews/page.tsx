"use client";
import Link from "next/link";
import { useProtected } from "@/context/AuthContext";
import { useApi } from "@/lib/useApi";
import { canReviewQueue } from "@/lib/permissions";
import { Topbar } from "@/components/Topbar";
import { Loading, Failure, human } from "@/components/State";
import { Icon } from "@/components/Icon";
import type { QueueDocument } from "@/lib/types";

export default function DocumentReviewsPage() {
  const {
    account,
    loading: authLoading,
    error: authError,
    refresh,
  } = useProtected(true);
  const authorized = canReviewQueue(account);
  const { data, error, loading, reload } = useApi<{
    documents: QueueDocument[];
  }>(
    ["/api/document-reviews"],
    !!account?.session.active_tenant_id && authorized,
  );

  if (authLoading || (authorized && loading)) {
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

  if (!account) return null;

  if (!authorized) {
    return (
      <main className="shell">
        <Topbar />
        <div className="error" role="alert">
          An adviser or case manager role is required to view the document
          review queue.
        </div>
      </main>
    );
  }

  const documents = data?.documents || [];

  return (
    <main className="shell">
      <Topbar />
      <div className="pageHeader">
        <div>
          <h1>Document review queue</h1>
          <p>
            Current documents awaiting a decision for your assigned engagements.
          </p>
        </div>
        <Link className="button secondary" href="/workspace">
          Workspace
        </Link>
      </div>

      <section className="caseGrid" aria-label="Documents awaiting review">
        {documents.length === 0 ? (
          <div className="card emptyState">
            <span className="softIcon">
              <Icon name="shield" />
            </span>
            <h2 style={{ marginTop: 18 }}>All caught up.</h2>
            <p className="muted">
              No documents are awaiting review within your assigned
              relationships.
            </p>
          </div>
        ) : (
          documents.map((d) => (
            <article key={d.document_id} className="caseCard">
              <div className="caseCardTop">
                <span className="softIcon">
                  <Icon name="file" />
                </span>
                <span className="badge">Awaiting review</span>
              </div>
              <p className="eyebrow">{human(d.category)}</p>
              <h2>{d.client_name}</h2>
              <p>{d.file_name}</p>
              <Link
                className="button secondary"
                href={`/documents/${encodeURIComponent(d.case_id)}#doc-${encodeURIComponent(d.document_id)}`}
              >
                Review document
                <Icon name="arrow" width="16" height="16" />
              </Link>
            </article>
          ))
        )}
      </section>
    </main>
  );
}
