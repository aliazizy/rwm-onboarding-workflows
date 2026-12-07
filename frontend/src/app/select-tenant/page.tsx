"use client";
import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { useProtected } from "@/context/AuthContext";
import { Topbar } from "@/components/Topbar";
import { Loading, Failure } from "@/components/State";
import { describeError } from "@/lib/api";
import { roleProfiles } from "@/lib/dashboard";

export default function SelectTenantPage() {
  const {
    account,
    loading,
    error: authError,
    notice,
    selectTenant,
    refresh,
  } = useProtected(false);
  const params = useSearchParams();
  const [busyTenant, setBusyTenant] = useState<string | null>(null);
  const [error, setError] = useState("");

  if (loading) {
    return (
      <main className="shell">
        <Loading />
      </main>
    );
  }

  if (authError) {
    return (
      <main className="shell">
        <Failure error={authError} retry={() => void refresh()} />
      </main>
    );
  }

  if (!account) return null;

  const bannerError = error || params.get("error") || "";

  return (
    <main className="shell" data-screen="tenant-selection">
      <Topbar />
      <h1>Choose your workspace</h1>
      <p className="muted">
        A private space for every relationship. Signed in as{" "}
        <strong>{account.user.email}</strong>
      </p>

      {notice && (
        <div className="notice" role="status">
          {notice}
        </div>
      )}
      {bannerError && (
        <div className="error" role="alert">
          {bannerError}
        </div>
      )}

      {account.tenants.length === 0 ? (
        <div className="notice" id="no-tenants-banner" role="status">
          No active tenant memberships or client portal grants are currently
          assigned to your account.
        </div>
      ) : (
        <div className="formGrid" id="tenant-list">
          {account.tenants.map((t) => {
            const isCurrent = t.tenant_id === account.session.active_tenant_id;
            const membership = account.staff_memberships.find(
              (m) => m.tenant_id === t.tenant_id,
            );
            const grants = account.portal_grants.filter(
              (g) => g.tenant_id === t.tenant_id,
            );

            return (
              <article
                key={t.tenant_id}
                className="card stack"
                data-tenant-id={t.tenant_id}
              >
                <div>
                  <h2>{t.trade_name}</h2>
                  <p className="muted small">
                    {t.legal_name} · {t.jurisdiction_code}
                  </p>
                  <div className="actions">
                    {membership?.roles.map((r) => (
                      <span key={r} className="badge">
                        {roleProfiles[r].label}
                      </span>
                    ))}
                    {membership?.team_scope && (
                      <span className="badge">
                        {membership.team_scope === "ALL"
                          ? "Organisation-wide scope"
                          : "Assigned relationship scope"}
                      </span>
                    )}
                    {grants.length > 0 && (
                      <span className="badge success">
                        Client Portal ({grants.length} engagement
                        {grants.length !== 1 ? "s" : ""})
                      </span>
                    )}
                  </div>
                </div>
                <div>
                  <button
                    disabled={busyTenant !== null}
                    onClick={async () => {
                      setBusyTenant(t.tenant_id);
                      setError("");
                      try {
                        await selectTenant(t.tenant_id);
                      } catch (err) {
                        setError(describeError(err));
                      } finally {
                        setBusyTenant(null);
                      }
                    }}
                  >
                    {busyTenant === t.tenant_id
                      ? "Selecting…"
                      : isCurrent
                        ? "Continue in workspace"
                        : "Open workspace"}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </main>
  );
}
