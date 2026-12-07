"use client";
import { useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { describeError, post } from "@/lib/api";
import { BrandMark, Icon } from "@/components/Icon";

export default function LoginPage() {
  const { account, loading, refresh, notice } = useAuth();
  const router = useRouter();
  const params = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!loading && account) {
      router.replace(
        account.session.active_tenant_id ? "/workspace" : "/select-tenant",
      );
    }
  }, [account, loading, router]);

  const queryNotice = params.get("notice") || notice;
  const queryError = params.get("error") || "";

  return (
    <main className="authLayout">
      <section className="authStory">
        <div className="sidebarBrand">
          <BrandMark />
          <span>
            RWM
            <small>PRIVATE WEALTH, CONNECTED</small>
          </span>
        </div>
        <div className="authStoryCopy">
          <p className="eyebrow">A RELATIONSHIP BUILT AROUND YOU</p>
          <h2>
            Your next chapter.
            <br />
            <em>Thoughtfully connected.</em>
          </h2>
          <p>
            A private space for your financial journey. Clearer conversations,
            considered guidance and every detail in its place.
          </p>
        </div>
        <div className="authOrbits" aria-hidden="true" />
        <div className="authStoryFooter">
          <Icon name="shield" width="15" height="15" />
          Private. Secure. Yours.
        </div>
      </section>
      <section className="authFormPanel">
        <div className="authFormInner">
          <div className="brand" style={{ marginBottom: 16 }}>
            <span className="brandDot" />
            YOUR PRIVATE WORKSPACE
          </div>
          <h1>Sign in to your account</h1>
          <p className="muted">
            Welcome back. Your next step is waiting for you.
          </p>

          {queryNotice && (
            <div className="notice" role="status">
              {queryNotice}
            </div>
          )}
          {(error || queryError) && (
            <div className="error" role="alert" id="login-error">
              {error || queryError}
            </div>
          )}

          <form
            className="stack"
            id="login-form"
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              setError("");
              try {
                await post("/api/auth/login", {
                  email: email.trim(),
                  password,
                });
                const updated = await refresh();
                router.replace(
                  updated?.session.active_tenant_id
                    ? "/workspace"
                    : "/select-tenant",
                );
              } catch (err) {
                setError(describeError(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            <label htmlFor="email">
              Email address
              <input
                id="email"
                name="email"
                type="email"
                required
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="name@firm.com"
              />
            </label>
            <label htmlFor="password">
              Password
              <input
                id="password"
                name="password"
                type="password"
                required
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••••••"
              />
            </label>
            <button type="submit" id="sign-in-button" disabled={busy}>
              {busy ? "Signing in…" : "Sign In"}
            </button>
          </form>
          <p className="authFinePrint">
            <Icon name="lock" width="13" height="13" />
            Your information stays within your authorised workspace.
          </p>
        </div>
      </section>
    </main>
  );
}
