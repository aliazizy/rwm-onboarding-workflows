"use client";
import Link from "next/link";
import { useState } from "react";
import { useProtected } from "@/context/AuthContext";
import { useApi } from "@/lib/useApi";
import { canCreateCase, canReviewQueue } from "@/lib/permissions";
import {
  availableRoles,
  dashboardStats,
  roleProfiles,
  type DashboardRole,
} from "@/lib/dashboard";
import { Topbar } from "@/components/Topbar";
import { Icon } from "@/components/Icon";
import { Loading, Failure, Status } from "@/components/State";
import {
  CreateCaseModal,
  type CreatedCaseResult,
} from "@/components/CreateCaseModal";
import type { CaseSummary, Engagement, Intake, Submission } from "@/lib/types";

function JourneyFocus({
  item,
  client,
}: {
  item: CaseSummary;
  client: boolean;
}) {
  const id = encodeURIComponent(item.case_id);
  const { data, error, loading, reload } = useApi<[Intake, Submission]>([
    `/api/cases/${id}/intake`,
    `/api/cases/${id}/submission-requirements`,
  ]);
  const pct = data?.[0].progress.completion_percentage || 0;
  const checklist = data?.[1];
  const stages = [
    { label: "Invitation", done: item.case_state !== "Draft" },
    { label: "Your details", done: pct === 100 },
    {
      label: "Evidence & checks",
      done:
        !!checklist?.ready ||
        ["Submitted", "UnderReview", "Approved"].includes(item.case_state),
    },
    {
      label: "Submission",
      done: ["Submitted", "UnderReview", "Approved"].includes(item.case_state),
    },
  ];
  return (
    <>
      <section className="journeyHero">
        <div className="heroCopy">
          <span className="heroEyebrow">
            <span className="liveDot" />{" "}
            {client ? "YOUR NEXT CHAPTER" : "A RELATIONSHIP IN FOCUS"}
          </span>
          <h2>
            {client ? (
              <>
                A thoughtful start.
                <br />
                <em>A clearer tomorrow.</em>
              </>
            ) : (
              <>
                Every detail matters.
                <br />
                <em>Every relationship, too.</em>
              </>
            )}
          </h2>
          <p>
            {client
              ? "Your onboarding, at your pace. We’ll keep every next step clear, secure and all in one place."
              : `A closer look at ${item.party_display_name}. Bring their next step into focus.`}
          </p>
          <Link
            className="button goldButton"
            href={`/${item.case_state === "ChangesRequested" || checklist?.editable === false ? "review" : "intake"}/${id}`}
          >
            {checklist?.editable === false
              ? client
                ? "View your submission"
                : "View case submission"
              : client
                ? "Continue your journey"
                : "Open client journey"}
            <Icon name="arrow" width="17" height="17" />
          </Link>
        </div>
        <div className="mobileHeroProgress">
          <div>
            <span>Intake completion</span>
            <strong>{loading ? "—" : `${pct}%`}</strong>
          </div>
          <progress value={pct} max={100} aria-label="Intake completion" />
        </div>
        <div className="progressOrbit">
          <svg viewBox="0 0 160 160" aria-hidden="true">
            <circle cx="80" cy="80" r="66" className="orbitTrack" />
            <circle
              cx="80"
              cy="80"
              r="66"
              className="orbitProgress"
              strokeDasharray={`${pct * 4.147} 415`}
            />
          </svg>
          <div>
            <strong>{loading ? "—" : `${pct}%`}</strong>
            <span>intake complete</span>
          </div>
          <span className="orbitCaption">
            <Icon name="shield" width="14" height="14" /> Your progress is saved
          </span>
        </div>
        <div className="heroDecoration" aria-hidden="true" />
      </section>
      <section className="journeySteps" aria-label="Onboarding stages">
        {stages.map((s, i) => (
          <div key={s.label} className={s.done ? "done" : ""}>
            <span className="stepNumber">
              {s.done ? (
                <Icon name="check" width="14" height="14" />
              ) : (
                `0${i + 1}`
              )}
            </span>
            <span>
              {s.label}
              <small>
                {loading ? "Checking…" : s.done ? "Complete" : "To complete"}
              </small>
            </span>
          </div>
        ))}
      </section>
      <section className="card nextSteps">
        <div className="sectionHeading">
          <div>
            <span className="eyebrow">A CLEAR PATH FORWARD</span>
            <h2>{client ? "Your next steps" : "What needs attention"}</h2>
          </div>
          <Icon name="arrow" />
        </div>
        {error ? (
          <Failure error={error} retry={reload} />
        ) : loading ? (
          <p className="muted">Checking the latest requirements…</p>
        ) : item.case_state === "ChangesRequested" ? (
          <div className="warning">
            <h3>Your review needs a response.</h3>
            <p>
              Read the client-visible correction request, make the changes and
              resubmit.
            </p>
            <Link className="textLink" href={`/review/${id}`}>
              View correction request
              <Icon name="arrow" width="15" height="15" />
            </Link>
          </div>
        ) : checklist?.editable === false ? (
          <div className="completionNote">
            <span className="softIcon">
              <Icon name="check" />
            </span>
            <div>
              <h3>
                {item.case_state === "Rejected"
                  ? "This journey is closed."
                  : item.case_state === "Approved"
                    ? "Your onboarding is approved."
                    : client
                      ? "Submitted. You’re in good hands."
                      : "Submitted for review."}
              </h3>
              <p>
                {client
                  ? "Your intake and evidence are now read-only. Contact your advisory team for any further guidance."
                  : "This client’s intake and evidence are now read-only. The case is available for the next authorised review stage."}
              </p>
            </div>
          </div>
        ) : checklist?.blockers.length ? (
          <div className="nextStepList">
            {checklist.blockers.slice(0, 3).map((b, i) => (
              <Link key={`${b.code}-${i}`} href={b.href}>
                <span className="nextStepIndex">
                  {String(i + 1).padStart(2, "0")}
                </span>
                <span>
                  {b.message}
                  <small>Open the relevant section to continue</small>
                </span>
                <Icon name="chevron" width="17" height="17" />
              </Link>
            ))}
            {checklist.blockers.length > 3 && (
              <Link className="textLink" href={`/submission/${id}`}>
                View all {checklist.blockers.length} requirements{" "}
                <Icon name="arrow" width="15" height="15" />
              </Link>
            )}
          </div>
        ) : (
          <div className="completionNote">
            <span className="softIcon">
              <Icon name="check" />
            </span>
            <div>
              <h3>Everything is in place.</h3>
              <p>Review the final checklist and submit when you’re ready.</p>
              <Link href={`/submission/${id}`} className="textLink">
                Review and submit <Icon name="arrow" width="15" height="15" />
              </Link>
            </div>
          </div>
        )}
      </section>
    </>
  );
}

export default function WorkspacePage() {
  const {
    account,
    loading: authLoading,
    error: authError,
    refresh,
  } = useProtected(true);
  const activeTenantId = account?.session.active_tenant_id;
  const { data, error, loading, reload } = useApi<
    [{ engagements: Engagement[] }, { cases: CaseSummary[] }]
  >(["/api/engagements", "/api/cases"], !!activeTenantId);
  const [modalOpen, setModalOpen] = useState(false);
  const [createdBanner, setCreatedBanner] = useState<CreatedCaseResult | null>(
    null,
  );
  const [roleChoice, setRoleChoice] = useState<{
    tenant: string;
    role: DashboardRole;
  } | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [focusId, setFocusId] = useState("");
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
  if (!account || !data) return null;
  const [engagementPayload, casePayload] = data;
  const cases = casePayload.cases;
  const engagements = engagementPayload.engagements;
  const tenant = account.tenants.find((t) => t.tenant_id === activeTenantId);
  const roles = availableRoles(account);
  const role =
    roleChoice &&
    roleChoice.tenant === activeTenantId &&
    roles.includes(roleChoice.role)
      ? roleChoice.role
      : roles[0] || "Client";
  const profile = roleProfiles[role];
  const client = role === "Client";
  const stats = dashboardStats(cases);
  const focus =
    cases.find((c) => c.case_id === focusId) ||
    cases.find((c) =>
      ["InProgress", "ChangesRequested", "Draft"].includes(c.case_state),
    ) ||
    cases[0];
  const firstName = account.user.email.split("@")[0].split(/[._-]/)[0];
  const filtered = cases.filter(
    (c) =>
      (filter === "all" ||
        (filter === "active"
          ? ["Draft", "InProgress", "ChangesRequested"].includes(c.case_state)
          : ["Submitted", "UnderReview", "Approved"].includes(c.case_state))) &&
      `${c.party_display_name} ${c.engagement_name} ${c.case_id}`
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  return (
    <main
      className="shell dashboard"
      data-screen="workspace"
      data-role={role}
      data-tenant-id={activeTenantId || ""}
    >
      <Topbar role={role} />
      <div className="dashboardGreeting">
        <div>
          <p className="eyebrow">
            {profile.focus} <span className="eyebrowSeparator">/</span>{" "}
            {tenant?.trade_name || "RWM"}
          </p>
          <h1>
            A little more perspective,{" "}
            <span className="greetingName">{firstName}.</span>
          </h1>
          <p>{profile.description}</p>
        </div>
        <div className="greetingActions">
          {roles.length > 1 && (
            <label className="roleSelect">
              <span>Workspace view</span>
              <select
                aria-label="Dashboard role"
                value={role}
                onChange={(e) =>
                  setRoleChoice({
                    tenant: activeTenantId!,
                    role: e.target.value as DashboardRole,
                  })
                }
              >
                {roles.map((r) => (
                  <option key={r} value={r}>
                    {roleProfiles[r].label}
                  </option>
                ))}
              </select>
            </label>
          )}
          {canCreateCase(account) && (
            <button
              className="compactButton"
              onClick={() => setModalOpen(true)}
            >
              <Icon name="plus" width="17" height="17" />
              New onboarding case
            </button>
          )}
        </div>
      </div>
      {createdBanner && (
        <div className="notice" role="status">
          <strong>Onboarding case {createdBanner.case_id} created.</strong>
          {createdBanner.invitation_link && (
            <p>
              Client invitation:{" "}
              <a href={createdBanner.invitation_link}>
                {createdBanner.invitation_link}
              </a>
            </p>
          )}
        </div>
      )}
      <section className="metricGrid" aria-label="Workspace at a glance">
        {[
          {
            label: client ? "Your relationships" : "Client cases",
            value: client ? engagements.length : stats.total,
            note: client
              ? "Connected to your workspace"
              : "Within your authorised scope",
            icon: "people",
          },
          {
            label: "In progress",
            value: stats.active,
            note: "Onboarding journeys underway",
            icon: "clock",
          },
          {
            label: "With the advisory team",
            value: stats.submitted,
            note: "Submitted or under review",
            icon: "shield",
          },
          {
            label: "Approved journeys",
            value: stats.approved,
            note: "Completed case decisions",
            icon: "check",
          },
        ].map((m) => (
          <article key={m.label} className="metric">
            <div>
              <span>{m.label}</span>
              <Icon name={m.icon} />
            </div>
            <strong>{m.value.toString().padStart(2, "0")}</strong>
            <small>{m.note}</small>
          </article>
        ))}
      </section>
      <div className="dashboardColumns">
        <div className="dashboardMain">
          {focus ? (
            <>
              <div className="focusSelector">
                <span className="eyebrow">
                  {client ? "YOUR JOURNEY AT A GLANCE" : "CLIENT SPOTLIGHT"}
                </span>
                {cases.length > 1 && (
                  <select
                    aria-label="Focused case"
                    value={focus.case_id}
                    onChange={(e) => setFocusId(e.target.value)}
                  >
                    {cases.map((c) => (
                      <option key={c.case_id} value={c.case_id}>
                        {c.party_display_name}
                      </option>
                    ))}
                  </select>
                )}
              </div>
              <JourneyFocus
                key={`${activeTenantId}:${focus.case_id}`}
                item={focus}
                client={client}
              />
            </>
          ) : (
            <section className="journeyHero emptyHero">
              <div className="heroCopy">
                <span className="heroEyebrow">WELCOME TO RWM</span>
                <h2>{profile.title}</h2>
                <p>
                  {client
                    ? "Your adviser will connect your onboarding journey to this workspace. Everything will appear here when it’s ready."
                    : "Your authorised cases will appear here. Start a new onboarding case or choose another workspace."}
                </p>
              </div>
              <Icon name="leaf" width="100" height="100" />
            </section>
          )}
        </div>
        <aside className="dashboardRail">
          <section className="card pipelineCard">
            <div className="sectionHeading">
              <div>
                <span className="eyebrow">
                  {client ? "YOUR RELATIONSHIPS" : "LIVE WORKSPACE"}
                </span>
                <h2>{client ? "Connected & secure" : "Pipeline overview"}</h2>
              </div>
              <Icon name={client ? "shield" : "chart"} />
            </div>
            {client ? (
              <>
                <p className="muted">
                  A private space for the details that matter.
                </p>
                <div className="relationshipList">
                  {engagements.slice(0, 3).map((e) => (
                    <div key={e.engagement_id}>
                      <span className="softIcon">
                        <Icon name="leaf" width="17" height="17" />
                      </span>
                      <div>
                        <strong>{e.party_display_name}</strong>
                        <small>
                          {e.industry_module.replaceAll("_", " ").toLowerCase()}
                        </small>
                        <Status value={e.status} />
                      </div>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <div className="pipelineBars">
                {[
                  { label: "In progress", count: stats.active },
                  { label: "With advisers", count: stats.submitted },
                  { label: "Approved", count: stats.approved },
                ].map((p) => (
                  <div key={p.label}>
                    <div>
                      <span>{p.label}</span>
                      <strong>{p.count}</strong>
                    </div>
                    <progress
                      value={p.count}
                      max={Math.max(stats.total, 1)}
                      aria-label={p.label}
                    />
                  </div>
                ))}
              </div>
            )}
            {canReviewQueue(account) && (
              <Link className="textLink" href="/document-reviews">
                Open evidence review
                <Icon name="arrow" width="15" height="15" />
              </Link>
            )}
          </section>
          <div className="quietNote">
            <Icon name="lock" width="16" height="16" />
            <p>
              Designed around trust.
              <br />
              <span>
                Your access follows your assigned role and relationships.
              </span>
            </p>
          </div>
        </aside>
      </div>
      <section id="cases" className="casesSection">
        <div className="sectionHeading">
          <div>
            <span className="eyebrow">EVERY DETAIL, IN ONE PLACE</span>
            <h2>
              {client ? "Your onboarding journeys" : "Your client journeys"}
              <span className="countChip">{cases.length}</span>
            </h2>
          </div>
          <div className="caseFilters">
            <label className="searchBox">
              <Icon name="search" width="17" height="17" />
              <span className="srOnly">Search cases</span>
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search journeys…"
              />
            </label>
            <select
              aria-label="Filter cases"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="all">All journeys</option>
              <option value="active">In progress</option>
              <option value="submitted">Submitted & approved</option>
            </select>
          </div>
        </div>
        <div className="caseGrid">
          {filtered.length ? (
            filtered.map((c) => (
              <article
                key={c.case_id}
                className="caseCard"
                data-case-id={c.case_id}
              >
                <div className="caseCardTop">
                  <span className="caseAvatar">
                    {c.party_display_name
                      .split(" ")
                      .slice(0, 2)
                      .map((n) => n[0])
                      .join("")}
                  </span>
                  <Status value={c.case_state} />
                </div>
                <h3>{c.party_display_name}</h3>
                <p>{c.engagement_name}</p>
                <div className="caseMeta">
                  <span>Revision {c.case_revision}</span>
                  <span>
                    {c.is_assisted ? "Adviser assisted" : "Digital onboarding"}
                  </span>
                </div>
                <div className="caseLinks">
                  <Link href={`/intake/${encodeURIComponent(c.case_id)}`}>
                    <Icon name="people" width="15" height="15" />
                    Intake
                  </Link>
                  <Link href={`/documents/${encodeURIComponent(c.case_id)}`}>
                    <Icon name="file" width="15" height="15" />
                    Documents
                  </Link>
                  <Link href={`/goals?case=${encodeURIComponent(c.case_id)}`}><Icon name="target" width="15" height="15"/>Planning</Link>
                  <Link
                    href={`/review/${encodeURIComponent(c.case_id)}`}
                    aria-label={`Review ${c.party_display_name}`}
                  >
                    <Icon name="arrow" width="18" height="18" />
                  </Link>
                </div>
              </article>
            ))
          ) : (
            <div className="card emptyState">
              <Icon name="search" />
              <h3>
                {query || filter !== "all"
                  ? "No journeys match your search"
                  : "Your journeys will appear here"}
              </h3>
              <p className="muted">
                {query || filter !== "all"
                  ? "Try a different name or filter."
                  : "Choose another workspace or speak to your advisory team."}
              </p>
            </div>
          )}
        </div>
      </section>
      <footer className="workspaceFooter">
        <span>
          <Icon name="shield" width="14" height="14" /> RWM · A more
          considered financial experience
        </span>
        <span>Live records. Clear next steps.</span>
      </footer>
      <CreateCaseModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        onCreated={(result) => {
          setModalOpen(false);
          setCreatedBanner(result);
          reload();
        }}
      />
    </main>
  );
}
