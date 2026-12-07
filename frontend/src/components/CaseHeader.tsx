"use client";
import Link from "next/link";
import { Status } from "./State";
import { Icon } from "./Icon";
import type { CaseDetail } from "@/lib/types";
export function CaseHeader({
  detail,
  revision,
  current,
}: {
  detail: CaseDetail;
  revision: number;
  current: "intake" | "documents" | "submission" | "review";
}) {
  const id = encodeURIComponent(detail.case_id);
  const sections = [
    { key: "intake", label: "Your details", path: "intake" },
    { key: "documents", label: "Documents", path: "documents" },
    { key: "submission", label: "Review and submit", path: "submission" },
    { key: "review", label: "Case review", path: "review" },
  ];
  return (
    <section className="caseHeader">
      <div className="caseKicker">
        <Link href="/workspace">
          <Icon name="chevron" width="12" height="12" />
          Back to overview
        </Link>
        <Status value={detail.case_state} />
      </div>
      <div className="pageHeader">
        <div>
          <p className="eyebrow">{detail.engagement_name}</p>
          <h1>{detail.party_display_name}</h1>
          <p className="caseReference">
            Your onboarding journey <span>·</span> Revision{" "}
            <strong id="case-revision">{revision}</strong>
            <span className="caseId">{detail.case_id}</span>
          </p>
        </div>
      </div>
      <nav className="caseTabs" aria-label="Case sections">
        {sections.map((s, i) => (
          <Link
            key={s.key}
            href={`/${s.path}/${id}`}
            aria-current={current === s.key ? "page" : undefined}
          >
            <span>{String(i + 1).padStart(2, "0")}</span>
            {s.label}
            <Icon name="chevron" width="13" height="13" />
          </Link>
        ))}
      </nav>
      {detail.is_assisted && (
        <div className="notice" role="status">
          <strong>You’re supported along the way.</strong> Adviser assistance is
          recorded, and every edit remains attributed to the person who made it.
        </div>
      )}
    </section>
  );
}
