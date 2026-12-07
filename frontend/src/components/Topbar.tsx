"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { canReviewQueue } from "@/lib/permissions";
import {
  availableRoles,
  roleProfiles,
  openAssistant,
  type DashboardRole,
} from "@/lib/dashboard";
import {relationshipLinks, planningLinks} from "@/lib/navigation";
import { describeError } from "@/lib/api";
import { Icon, BrandMark } from "./Icon";
export function Topbar({ role }: { role?: DashboardRole } = {}) {
  const { account, signOut } = useAuth();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const drawer = useRef<HTMLDialogElement>(null);
  const path = usePathname();
  const caseId = /^\/(?:intake|documents|submission|review)\/([^/]+)/.exec(
    path,
  )?.[1];
  const tenant = account?.tenants.find(
    (t) => t.tenant_id === account.session.active_tenant_id,
  );
  const roles = availableRoles(account);
  const label = roles.length
    ? roleProfiles[role && roles.includes(role) ? role : roles[0]].label
    : "Workspace";
  const email = account?.user.email || "";
  const initials =
    email
      .split("@")[0]
      .split(/[._-]/)
      .slice(0, 2)
      .map((x) => x[0]?.toUpperCase())
      .join("") || "B";
  const title =
    (relationshipLinks.find(l=>l.href===path)?.label || planningLinks.find(l=>l.href===path)?.label) || (path === "/activities" ? "Relationship" : path.startsWith("/review/") || path === "/case-reviews"
      ? "Formal case review"
      : path.startsWith("/workspace")
        ? "Overview"
        : path.startsWith("/intake")
          ? "Client intake"
          : path.startsWith("/documents")
            ? "Document vault"
            : path.startsWith("/submission")
              ? "Submission review"
              : path.startsWith("/document-reviews")
                ? "Evidence review"
                : "Workspace selection");
  const links = [
    {
      label: "Overview",
      href: "/workspace",
      icon: "grid",
      active: path === "/workspace",
    },
    {
      label:
        (role || roles[0]) === "Client" ? "My onboarding" : "Client journeys",
      href: caseId ? `/intake/${caseId}` : "/workspace#cases",
      icon: "people",
      active: path.startsWith("/intake"),
    },
    {
      label: "Document vault",
      href: caseId ? `/documents/${caseId}` : "/workspace#cases",
      icon: "file",
      active: path.startsWith("/documents/"),
    },
    ...(canReviewQueue(account)
      ? [
          {
            label: "Review queue",
            href: "/document-reviews",
            icon: "shield",
            active: path === "/document-reviews",
          },
        ]
      : []),
    ...(account?.staff_memberships.some(
      (m) => m.tenant_id === account.session.active_tenant_id,
    )
      ? [
          {
            label: "Case review",
            href: "/case-reviews",
            icon: "shield",
            active: path === "/case-reviews" || path.startsWith("/review/"),
          },
        ]
      : []),
    ...(caseId
      ? [
          {
            label: "Review & submit",
            href: `/submission/${caseId}`,
            icon: "check",
            active: path.startsWith("/submission"),
          },
        ]
      : []),
  ];
  useEffect(() => {
    drawer.current?.close();
  }, [path]);
  async function logout() {
    setBusy(true);
    try {
      await signOut();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }
  const sidebar = (
    <>
      <Link href="/workspace" className="sidebarBrand">
        <BrandMark />
        <span>
          RWM
          <small>PRIVATE WEALTH, CONNECTED</small>
        </span>
      </Link>
      <div className="workspaceTag">
        <span className="liveDot" />
        {label} workspace
      </div>
      <p className="navSectionLabel">YOUR WORKSPACE</p>
      <nav aria-label="Main navigation">
        {links.map((l) => (
          <Link
            key={l.label}
            href={l.href}
            aria-current={l.active ? "page" : undefined}
            onClick={() => drawer.current?.close()}
          >
            <Icon name={l.icon} />
            {l.label}
            {l.active && <span className="navActiveDot" />}
          </Link>
        ))}
      </nav>
      <p className="navSectionLabel relationshipNavLabel">RELATIONSHIP</p>
      <nav aria-label="Relationship navigation">
        {relationshipLinks.map(l=><Link key={l.href} href={l.href} aria-current={path===l.href?'page':undefined} onClick={()=>drawer.current?.close()}><Icon name={l.icon}/>{l.label}{path===l.href&&<span className="navActiveDot"/>}</Link>)}
      </nav>
      <p className="navSectionLabel relationshipNavLabel">PLANNING</p>
      <nav aria-label="Planning navigation">
        {planningLinks.map(l=><Link key={l.href} href={l.href} aria-current={path===l.href?'page':undefined} onClick={()=>drawer.current?.close()}><Icon name={l.icon}/>{l.label}{path===l.href&&<span className="navActiveDot"/>}</Link>)}
      </nav>
      <div className="sidebarBottom">
        <Link href="/select-tenant" onClick={() => drawer.current?.close()}>
          <Icon name="settings" />
          Switch workspace
        </Link>
        <div className="sidebarSecurity">
          <Icon name="lock" width="14" height="14" />
          Private. Secure. Yours.
        </div>
      </div>
    </>
  );
  return (
    <>
      <aside className="desktopSidebar">{sidebar}</aside>
      <dialog
        ref={drawer}
        className="mobileDrawer"
        aria-label="Workspace navigation"
      >
        <button
          className="drawerClose iconButton"
          aria-label="Close navigation"
          onClick={() => drawer.current?.close()}
        >
          <Icon name="close" />
        </button>
        {sidebar}
      </dialog>
      <header className="topbar">
        <div className="headerBreadcrumb">
          <button
            className="iconButton mobileMenu"
            aria-label="Open navigation"
            onClick={() => drawer.current?.showModal()}
          >
            <Icon name="menu" />
          </button>
          <span className="headerWorkspace">
            Workspace
            <Icon name="chevron" width="14" height="14" />
          </span>
          <span>{title}</span>
        </div>
        <div className="headerTools">
          <details className="profileMenu">
            <summary aria-label="Account menu">
              <span className="avatar">{initials}</span>
              <span className="profileText">
                <strong>{label}</strong>
                <small>{tenant?.trade_name || "Select workspace"}</small>
              </span>
              <Icon name="chevron" width="14" height="14" />
            </summary>
            <div className="profileDropdown">
              <p>{email}</p>
              <Link href="/select-tenant">Switch workspace</Link>
              <button
                id="sign-out-button"
                disabled={busy}
                onClick={() => void logout()}
              >
                <Icon name="logout" />
                {busy ? "Signing out…" : "Sign out"}
              </button>
            </div>
          </details>
        </div>
      </header>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <nav className="mobileBottomNav" aria-label="Mobile navigation">
        <Link
          href="/workspace"
          aria-current={path === "/workspace" ? "page" : undefined}
        >
          <Icon name="grid" />
          Overview
        </Link>
        <Link href="/appointments" aria-current={relationshipLinks.some(l=>l.href===path)?'page':undefined}>
          <Icon name="calendar" />
          Relationship
        </Link>
        <button onClick={() => drawer.current?.showModal()}>
          <Icon name="menu" />
          More
        </button>
      </nav>
      {account?.session.active_tenant_id && (
        <button
          type="button"
          className="assistantLauncher"
          aria-label="Open RWM intelligence"
          aria-haspopup="dialog"
          aria-controls="brades-assistant-panel"
          title="RWM intelligence"
          onClick={() => openAssistant()}
        >
          <img src="/rwm-mark.svg" alt="" width="40" height="40" />
        </button>
      )}
    </>
  );
}
