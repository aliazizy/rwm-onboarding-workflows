"use client";
import { use, useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/context/AuthContext';
import { api, ApiError, describeError, post } from '@/lib/api';
import { invitationState } from '@/lib/permissions';
import { Loading } from '@/components/State';
import type { Invitation } from '@/lib/types';

export default function InvitePage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);
  const { account, loading: authLoading, refresh, signOut } = useAuth();
  const router = useRouter();
  const [invitation, setInvitation] = useState<Invitation | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    setLoading(true);
    api<Invitation | { invitation: Invitation }>(
      `/api/invitations/resolve/${encodeURIComponent(token)}`,
    )
      .then((res) => {
        if (!live) return;
        const inv = 'invitation' in res ? res.invitation : res;
        setInvitation(inv);
      })
      .catch((err) => {
        if (!live) return;
        if (err instanceof ApiError && err.status === 404) {
          setNotFound(true);
        } else {
          setError(describeError(err));
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [token]);

  if (loading || authLoading) {
    return (
      <main className="publicShell" style={{ maxWidth: 520, paddingTop: '10vh' }}>
        <Loading />
      </main>
    );
  }

  if (notFound || !invitation) {
    return (
      <main className="publicShell" style={{ maxWidth: 520, paddingTop: '10vh' }}>
        <div className="card">
          <h1>Invalid Invitation</h1>
          <p className="muted">
            {error || 'This invitation link is not recognized or has expired.'}
          </p>
        </div>
      </main>
    );
  }

  if (invitationState(invitation) === 'inactive') {
    const statusLabel = invitation.is_expired
      ? 'expired'
      : invitation.status.toLowerCase();
    return (
      <main className="publicShell" style={{ maxWidth: 520, paddingTop: '10vh' }}>
        <div className="card">
          <h1>Invitation Inactive</h1>
          <p className="muted">
            This invitation has already been {statusLabel}.
          </p>
        </div>
      </main>
    );
  }

  const tradeName =
    invitation.tenant_trade_name ||
    invitation.trade_name ||
    invitation.tenant_legal_name ||
    'RWM';
  const signedInEmail = account?.user.email || '';
  const isMatchingAccount =
    !!account &&
    signedInEmail.toLowerCase() === invitation.recipient_email.toLowerCase();

  return (
    <main
      className="publicShell"
      data-screen="invitation-landing"
      style={{ maxWidth: 540, paddingTop: '8vh' }}
    >
      <div className="card stack">
        <div className="brand">
          <span className="brandDot" />
          {tradeName}
        </div>
        <h1>Client Onboarding Invitation</h1>
        <p className="muted">
          You have been invited to securely complete your onboarding with{' '}
          <strong>{tradeName}</strong>.
        </p>

        <div className="notice" role="status">
          <p style={{ margin: 0 }}>
            Invited Email: <strong>{invitation.recipient_email}</strong>
          </p>
          <p className="small muted" style={{ margin: '4px 0 0' }}>
            Expires: {invitation.expires_at}
          </p>
        </div>

        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}

        {account ? (
          isMatchingAccount ? (
            <button
              id="accept-invite-btn"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setError('');
                try {
                  const res = await post<{ case_id: string }>(
                    '/api/invitations/accept',
                    { token },
                  );
                  await refresh();
                  router.push(
                    `/intake/${encodeURIComponent(res.case_id || invitation.case_id)}`,
                  );
                } catch (err) {
                  setError(describeError(err));
                } finally {
                  setBusy(false);
                }
              }}
            >
              {busy ? 'Accepting…' : 'Accept Invitation & Begin Onboarding'}
            </button>
          ) : (
            <div className="warning" role="alert">
              <p>
                You are currently signed in as <strong>{signedInEmail}</strong>.
                <br />
                This invitation is for <strong>{invitation.recipient_email}</strong>.
                <br />
                Please sign out first to accept this invitation.
              </p>
              <button
                className="secondary"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await signOut();
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Sign Out
              </button>
            </div>
          )
        ) : (
          <form
            className="stack"
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              setError('');
              try {
                const res = await post<{ case_id: string }>(
                  '/api/invitations/register-and-accept',
                  { token, password },
                );
                await refresh();
                router.push(
                  `/intake/${encodeURIComponent(res.case_id || invitation.case_id)}`,
                );
              } catch (err) {
                setError(describeError(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            <label htmlFor="password">
              Create or enter your password (min 8 characters)
              <input
                id="password"
                name="password"
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••••••"
              />
            </label>
            <button type="submit" id="register-accept-btn" disabled={busy}>
              {busy ? 'Submitting…' : 'Register & Accept Invitation'}
            </button>
          </form>
        )}
      </div>
    </main>
  );
}
