import type { Account, CaseSummary, StaffRole } from "./types.ts";
export type DashboardRole = StaffRole | "Client";
export const roleProfiles: Record<
  DashboardRole,
  { label: string; title: string; description: string; focus: string }
> = {
  Client: {
    label: "Client",
    title: "Your next chapter starts here.",
    description:
      "A little clarity. A clear next step. Your financial relationship, thoughtfully brought together.",
    focus: "Your onboarding journey",
  },
  AdviserOperator: {
    label: "Adviser",
    title: "More time for meaningful advice.",
    description:
      "Your client relationships, outstanding evidence and next conversations. All in perspective.",
    focus: "Your client pipeline",
  },
  CaseManager: {
    label: "Relationship manager",
    title: "Every relationship, moving forward.",
    description:
      "Keep client journeys connected, support your team and see where a little attention makes a difference.",
    focus: "Relationship overview",
  },
  ComplianceOfficer: {
    label: "Compliance",
    title: "Confidence in every detail.",
    description:
      "A considered view of case readiness, verification requirements and the evidence behind each journey.",
    focus: "Compliance overview",
  },
  TenantAdmin: {
    label: "Administrator",
    title: "A clearer view of your workspace.",
    description:
      "Understand your onboarding operation and the authorised work moving through your organisation.",
    focus: "Workspace overview",
  },
  Auditor: {
    label: "Auditor",
    title: "Clarity. Context. Confidence.",
    description:
      "Review the records available to you, follow case progress and inspect the evidence without changing it.",
    focus: "Oversight dashboard",
  },
};
export function availableRoles(account: Account | null): DashboardRole[] {
  if (!account) return [];
  const tenant = account.session.active_tenant_id;
  const roles = new Set<DashboardRole>(
    account.staff_memberships
      .filter((m) => m.tenant_id === tenant)
      .flatMap((m) => m.roles),
  );
  if (account.portal_grants.some((g) => g.tenant_id === tenant))
    roles.add("Client");
  return [...roles].filter((r) => r in roleProfiles);
}
export function dashboardStats(cases: CaseSummary[]) {
  return {
    total: cases.length,
    active: cases.filter((c) =>
      ["Draft", "InProgress", "ChangesRequested"].includes(c.case_state),
    ).length,
    submitted: cases.filter((c) =>
      ["Submitted", "UnderReview"].includes(c.case_state),
    ).length,
    corrections: cases.filter((c) => c.case_state === "ChangesRequested")
      .length,
    approved: cases.filter((c) => c.case_state === "Approved").length,
  };
}
export function openAssistant(question?: string) {
  if (typeof window !== "undefined")
    window.dispatchEvent(
      new CustomEvent("brades:assistant-open", { detail: { question } }),
    );
}
